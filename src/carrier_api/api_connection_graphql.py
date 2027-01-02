"""GraphQL client for Carrier authentication, queries, and config updates."""

from asyncio import Lock
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from logging import Filter, LogRecord, getLogger
import re
from typing import Any, Literal, NoReturn

from aiohttp import ClientError, ClientSession
from gql import Client, GraphQLRequest, gql
from gql.transport.aiohttp import AIOHTTPTransport
from gql.transport.exceptions import (
    TransportError as GraphqlTransportError,
    TransportQueryError,
    TransportServerError,
)
from graphql import GraphQLError

from .api_websocket import ApiWebsocket
from .config import Config
from .const import (
    TOKEN_REFRESH_MARGIN_SECONDS,
    ActivityTypes,
    FanModes,
    HeatSourceTypes,
    SystemModes,
    VentilationSpeeds,
)
from .energy import Energy
from .entry_level import EntryLevelSystem
from .errors import (
    CarrierApiAuthError,
    CarrierApiConnectionError,
    CarrierApiGraphqlError,
    CarrierApiRateLimitError,
    CarrierApiTokenRefreshError,
)
from .profile import Profile
from .status import Status
from .system import System

_LOGGER = getLogger(__name__)
_SECRET_JSON_FIELDS = re.compile(
    r'''("(?:password|refreshToken|refresh_token|access_token|id_token)"\s*:\s*")(?:[^"\\]|\\.)*"'''
)


class _SecretRedactingFilter(Filter):
    """Blank the password and tokens in the GraphQL transport's debug logs.

    The gql transport logs every request and response body at debug level.
    The login request carries the password and the login and refresh responses
    carry the tokens, so without this filter a Home Assistant install with
    global debug logging writes them to its log.
    """

    def filter(self, record: LogRecord) -> bool:
        """Redact secret JSON fields in the record's rendered message.

        Args:
            record: Log record from the GraphQL transport.

        Returns:
            bool: Always True; the record is kept, with secrets blanked.
        """
        if _AUTH_FILTER.get() is not self:
            return True
        message = record.getMessage()
        redacted = _SECRET_JSON_FIELDS.sub(r'\1**REDACTED**"', message)
        if redacted != message:
            record.msg = redacted
            record.args = None
        return True


_AUTH_FILTER: ContextVar[_SecretRedactingFilter | None] = ContextVar(
    "carrier_auth_filter", default=None
)


@contextmanager
def _redact_auth_logs() -> Iterator[None]:
    """Limit redaction to one Carrier login or token refresh.

    gql shares a logger across clients. Give each request its own filter so
    concurrent logins can finish independently and other tasks pass through.
    """
    logger = getLogger("gql.transport.aiohttp")
    auth_filter = _SecretRedactingFilter()
    logger.addFilter(auth_filter)
    try:
        with _AUTH_FILTER.set(auth_filter):
            yield
    finally:
        logger.removeFilter(auth_filter)


GRAPHQL_EXECUTE_TIMEOUT_SECONDS = 60

_CONNECTION_ERRORS = (GraphqlTransportError, ClientError, TimeoutError, OSError)
_AUTH_HTTP_STATUSES = {401, 403}
_RATE_LIMIT_MARKERS = ("rate limit", "too many requests")
GRAPHQL_NO_AUTH_URL = "https://dataservice.infinity.iot.carrier.com/graphql-no-auth"
FETCH_ACCESS_TOKEN_MUTATION = gql(
    """
    mutation fetchAccessToken($input: FetchAccessTokenInput!) {
        fetchAccessToken(input: $input) {
            success
            errorMessage
            data {
                token_type
                expires_in
                access_token
                scope
                refresh_token
            }
        }
    }
"""
)

UPDATE_INFINITY_CONFIG_MUTATION = gql(
    """
    mutation updateInfinityConfig($input: InfinityConfigInput!) {
        updateInfinityConfig(input: $input) {
            etag
        }
    }
    """
)
UPDATE_INFINITY_ZONE_ACTIVITY_MUTATION = gql(
    """
    mutation updateInfinityZoneActivity($input: InfinityZoneActivityInput!) {
        updateInfinityZoneActivity(input: $input) {
            etag
        }
    }
    """
)
UPDATE_INFINITY_ZONE_CONFIG_MUTATION = gql(
    """
    mutation updateInfinityZoneConfig($input: InfinityZoneConfigInput!) {
        updateInfinityZoneConfig(input: $input) {
            etag
        }
    }
    """
)
UPDATE_INFINITY_PROGRAM_DAY_MUTATION = gql(
    """
    mutation updateInfinityProgramDay($input: InfinityProgramDayInput!) {
        updateInfinityProgramDay(input: $input) {
            id
            etag
            zoneId
            period {
                id
                activity
                time
                enabled
            }
        }
    }
    """
)


def _is_auth_transport_error(error: BaseException) -> bool:
    """Return whether a transport error represents Carrier auth rejection.

    Args:
        error: Exception raised by the GraphQL transport.

    Returns:
        ``True`` when the GraphQL endpoint rejected the request with an
        authentication-related HTTP status.
    """
    return isinstance(error, TransportServerError) and error.code in _AUTH_HTTP_STATUSES


def _is_rate_limit_message(error_message: object) -> bool:
    """Return whether a Carrier error message reports a rate limit.

    Carrier's ``fetchAccessToken`` and ``assistedLogin`` mutations report
    upstream identity provider throttling as an unsuccessful result, for example
    ``"API call exceeded rate limit due to too many requests."``. That is a
    transient failure, not a rejected refresh token or password.

    Args:
        error_message: ``errorMessage`` field from a Carrier mutation result.

    Returns:
        ``True`` when the message describes rate limiting.
    """
    if not isinstance(error_message, str):
        return False
    lowered = error_message.lower()
    return any(marker in lowered for marker in _RATE_LIMIT_MARKERS)


class _SharedPoolAIOHTTPTransport(AIOHTTPTransport):
    """``AIOHTTPTransport`` that also closes its session when it doesn't own the connector.

    gql's ``AIOHTTPTransport.close()`` skips ``session.close()`` entirely when
    ``connector_owner`` is False. The request session is then garbage-collected
    unclosed, and aiohttp reports "Unclosed client session" through the event
    loop's exception handler on every request. Closing a session that doesn't
    own its connector only detaches it, so the shared pool stays open.
    """

    async def close(self) -> None:
        """Close the transport, then its request session if gql left it open."""
        session = self.session
        await super().close()
        if session is not None and not session.closed:
            await session.close()


class ApiConnectionGraphql:
    """Async Carrier GraphQL API connection with token and websocket support."""

    expires_at: datetime
    refresh_token: str | None
    token_type: str | None
    access_token: str | None
    api_websocket: ApiWebsocket | None

    def __init__(
        self,
        username: str,
        password: str,
        client_session: ClientSession | None = None,
    ) -> None:
        """Create a Carrier GraphQL API connection.

        Args:
            username: Carrier account username.
            password: Carrier account password.
            client_session: Optional aiohttp session to reuse. The websocket
                connects through it, and GraphQL requests share its connection
                pool (see ``_graphql_transport``). A new session is created
                when omitted. ``cleanup`` only closes a session this
                connection created, never one passed in here.
        """
        self.username = username
        self.password = password
        self.expires_at = datetime.now(UTC)
        self.refresh_token = None
        self.token_type = None
        self.access_token = None
        self.api_websocket = None
        self._auth_lock = Lock()
        self._owns_session = client_session is None
        if client_session is None:
            self.api_session = ClientSession(raise_for_status=False)
        else:
            self.api_session = client_session

    def _graphql_transport(
        self, url: str, headers: dict[str, str] | None = None
    ) -> AIOHTTPTransport:
        """Return a gql transport that shares ``api_session``'s connection pool.

        gql's ``AIOHTTPTransport`` cannot take an existing ``ClientSession``; it
        opens its own for every connect. Handing it ``api_session``'s connector
        with ``connector_owner=False`` makes that per-request session a thin
        wrapper over the shared pool (keep-alive connections, TLS setup and
        connection limits), and keeps gql from closing the connector when the
        request finishes. The transport still closes that request session (see
        ``_SharedPoolAIOHTTPTransport``). Without an open connector, gql falls back
        to its own.

        Args:
            url: GraphQL endpoint URL.
            headers: Optional HTTP headers for the request.

        Returns:
            AIOHTTPTransport: Transport for a single GraphQL client session.
        """
        connector = getattr(self.api_session, "connector", None)
        client_session_args: dict[str, Any] | None = None
        if connector is not None and not connector.closed:
            client_session_args = {"connector": connector, "connector_owner": False}
        return _SharedPoolAIOHTTPTransport(
            url=url,
            headers=headers,
            ssl=True,
            client_session_args=client_session_args,
        )

    async def cleanup(self) -> None:
        """Stop the websocket and close the aiohttp session if this connection owns it.

        A session passed in as ``client_session`` belongs to the caller and is
        left open.

        Raises:
            CarrierApiConnectionError: If closing the owned session fails.
        """
        if self.api_websocket is not None:
            await self.api_websocket.stop()
        if not self._owns_session:
            _LOGGER.debug("Leaving caller-provided aiohttp session open")
            return
        try:
            await self.api_session.close()
        except (ClientError, TimeoutError, OSError) as error:
            raise CarrierApiConnectionError("Carrier API session cleanup failed") from error

    async def login(self) -> None:
        """Authenticate with Carrier and initialize websocket support.

        Raises:
            CarrierApiAuthError: If the assisted login mutation reports an unsuccessful
                authentication result.
            CarrierApiRateLimitError: If Carrier rate limits the login.
        """
        transport = self._graphql_transport(GRAPHQL_NO_AUTH_URL)
        failed_login: dict[str, Any] | None = None
        try:
            async with Client(
                transport=transport,
                fetch_schema_from_transport=False,
            ) as session:
                query = gql(
                    """
                    mutation assistedLogin($input: AssistedLoginInput!) {
                        assistedLogin(input: $input) {
                            success
                            status
                            errorMessage
                            data {
                                token_type
                                expires_in
                                access_token
                                scope
                                refresh_token
                            }
                        }
                    }
                """
                )

                with _redact_auth_logs():
                    result = await session.execute(
                        query,
                        variable_values={
                            "input": {"password": self.password, "username": self.username}
                        },
                        operation_name="assistedLogin",
                    )
                success = result["assistedLogin"]["success"]
                if success:
                    self.expires_at = datetime.now(UTC) + timedelta(
                        seconds=result["assistedLogin"]["data"]["expires_in"]
                    )
                    self.token_type = result["assistedLogin"]["data"]["token_type"]
                    self.access_token = result["assistedLogin"]["data"]["access_token"]
                    self.refresh_token = result["assistedLogin"]["data"]["refresh_token"]
                    _LOGGER.debug(
                        "Carrier login succeeded; access token expires at %s",
                        self.expires_at.isoformat(timespec="seconds"),
                    )
                    if self.api_websocket is None:
                        self.api_websocket = ApiWebsocket(self)
                else:
                    failed_login = result
        except TransportQueryError as error:
            raise CarrierApiGraphqlError("Carrier authentication GraphQL request failed") from error
        except _CONNECTION_ERRORS as error:
            raise CarrierApiConnectionError("Carrier authentication connection failed") from error
        except GraphQLError as error:
            raise CarrierApiGraphqlError("Carrier authentication GraphQL request failed") from error
        if failed_login is not None:
            # Raised outside the try block: CarrierApiRateLimitError is a
            # ClientError, which the connection handler above would rewrap.
            self._raise_login_failure(failed_login)

    @staticmethod
    def _raise_login_failure(result: dict[str, Any]) -> NoReturn:
        """Log and raise the error for an unsuccessful ``assistedLogin`` result.

        Carrier can refuse a correct password, for example while its identity
        provider throttles the account, and reports most refusals only as
        ``"Login Failed."``. The whole result is logged at debug level so the
        ``status`` field shows why. Only the key names of ``data`` are logged,
        in case a failed result ever carries tokens.

        Args:
            result: Decoded ``assistedLogin`` mutation response.

        Raises:
            CarrierApiRateLimitError: If Carrier reports a rate limit.
            CarrierApiAuthError: For any other unsuccessful login.
        """
        login_result = result["assistedLogin"]
        error_message = login_result.get("errorMessage")
        data = login_result.get("data")
        _LOGGER.debug(
            "Carrier assistedLogin failed: status=%r, errorMessage=%r, data keys=%r",
            login_result.get("status"),
            error_message,
            sorted(data) if isinstance(data, dict) else data,
        )
        if _is_rate_limit_message(error_message):
            raise CarrierApiRateLimitError("Carrier login was rate limited", payload=result)
        if isinstance(error_message, str) and error_message:
            message = f"Carrier assistedLogin failed: {error_message}"
        else:
            message = "Carrier assistedLogin failed"
        raise CarrierApiAuthError(message, payload=result)

    async def check_auth_expiration(self) -> None:
        """Ensure the connection has a valid access token before API use.

        The token is refreshed ``TOKEN_REFRESH_MARGIN_SECONDS`` before Carrier's
        stated expiry, so a request in flight does not carry a token that
        expires mid-request. Checks are serialized so concurrent callers never
        send the same refresh token twice. When Carrier rejects the refresh token, the
        connection falls back to one password login. Transient refresh
        failures keep the stored token for the next attempt.

        The rejected refresh token is only replaced once that login succeeds.
        Carrier has refused a valid refresh token and the correct password in
        the same moment, so when the login fails too the next check tries the
        refresh token again before the password.

        Raises:
            CarrierApiAuthError: If the fallback password login is rejected.
            CarrierApiTokenRefreshError: If token refresh fails transiently.
        """
        async with self._auth_lock:
            if self.refresh_token is None:
                await self.login()
            refresh_after = self.expires_at - timedelta(seconds=TOKEN_REFRESH_MARGIN_SECONDS)
            if refresh_after < datetime.now(UTC):
                try:
                    await self.refresh_auth_token()
                except CarrierApiAuthError:
                    _LOGGER.info("Carrier refresh token was rejected; logging in again")
                    # login() replaces the refresh token only when it succeeds.
                    await self.login()

    async def refresh_auth_token(self) -> None:
        """Refresh the access token through Carrier's ``fetchAccessToken`` mutation.

        Carrier accounts may get tokens from Okta or from Microsoft Entra
        External ID. Carrier's GraphQL service forwards the refresh to
        whichever identity provider issued the account's tokens, so the
        library does not need to know which one an account uses.

        Raises:
            CarrierApiAuthError: If Carrier rejects the refresh token.
            CarrierApiRateLimitError: If Carrier rate limits the refresh.
            CarrierApiTokenRefreshError: If the refresh request fails or
                returns a malformed token payload.
        """
        transport = self._graphql_transport(GRAPHQL_NO_AUTH_URL)
        try:
            async with Client(
                transport=transport,
                fetch_schema_from_transport=False,
            ) as session:
                with _redact_auth_logs():
                    result = await session.execute(
                        FETCH_ACCESS_TOKEN_MUTATION,
                        variable_values={
                            "input": {"username": self.username, "refreshToken": self.refresh_token}
                        },
                        operation_name="fetchAccessToken",
                    )
        except TransportQueryError as error:
            raise CarrierApiTokenRefreshError("Carrier token refresh failed") from error
        except _CONNECTION_ERRORS as error:
            if _is_auth_transport_error(error):
                raise CarrierApiAuthError("Carrier token refresh was rejected") from error
            raise CarrierApiTokenRefreshError("Carrier token refresh failed") from error
        except GraphQLError as error:
            raise CarrierApiTokenRefreshError("Carrier token refresh failed") from error

        response = result.get("fetchAccessToken") if isinstance(result, dict) else None
        if not isinstance(response, dict):
            raise CarrierApiTokenRefreshError("Carrier token refresh failed")
        if not response.get("success"):
            error_message = response.get("errorMessage")
            if _is_rate_limit_message(error_message):
                # Throttling says nothing about the refresh token. Keep it and
                # let the caller retry later instead of falling back to a
                # password login inside the same rate-limit window.
                _LOGGER.debug("Carrier token refresh was rate limited: %s", error_message)
                raise CarrierApiRateLimitError(
                    "Carrier token refresh was rate limited", payload=response
                )
            _LOGGER.debug("Carrier token refresh was rejected: %s", error_message)
            raise CarrierApiAuthError("Carrier token refresh was rejected", payload=response)

        data = response.get("data")
        if not isinstance(data, dict):
            raise CarrierApiTokenRefreshError("Carrier token refresh failed")
        previous_refresh_token = self.refresh_token
        try:
            expires_at = datetime.now(UTC) + timedelta(seconds=data["expires_in"])
            token_type = data["token_type"]
            access_token = data["access_token"]
        except (KeyError, TypeError) as error:
            raise CarrierApiTokenRefreshError("Carrier token refresh failed") from error
        self.expires_at = expires_at
        self.token_type = token_type
        self.access_token = access_token
        # Okta keeps the refresh token; Entra rotates it.
        self.refresh_token = data.get("refresh_token") or previous_refresh_token
        _LOGGER.debug(
            "Carrier token refresh succeeded; access token expires at %s, refresh token %s",
            self.expires_at.isoformat(timespec="seconds"),
            "unchanged" if self.refresh_token == previous_refresh_token else "rotated",
        )

    async def authed_query(
        self, operation_name: str, query: GraphQLRequest, variable_values: dict[str, Any]
    ) -> dict[str, Any]:
        """Execute an authenticated Carrier GraphQL operation.

        If Carrier rejects the access token with HTTP 401 or 403, for example
        because it was revoked before its stated expiry, the token is refreshed
        once and the operation is retried.

        Args:
            operation_name: GraphQL operation name to execute.
            query: Parsed GraphQL request.
            variable_values: Variables to send with the operation.

        Returns:
            The decoded GraphQL response data.

        Raises:
            CarrierApiAuthError: If Carrier still rejects the request after the
                token is refreshed, or the fallback login is rejected.
        """
        await self.check_auth_expiration()
        rejected_access_token = self.access_token
        try:
            return await self._execute_authed_query(operation_name, query, variable_values)
        except CarrierApiAuthError:
            _LOGGER.info(
                "Carrier rejected the access token during %s; refreshing and retrying once",
                operation_name,
            )
        await self._expire_access_token(rejected_access_token)
        await self.check_auth_expiration()
        return await self._execute_authed_query(operation_name, query, variable_values)

    async def _expire_access_token(self, rejected_access_token: str | None) -> None:
        """Mark a rejected access token as expired so the next check refreshes it.

        Only the token that was rejected is expired. If a concurrent caller has
        already replaced it, the new token is kept.

        Args:
            rejected_access_token: Access token Carrier rejected.
        """
        async with self._auth_lock:
            if self.access_token == rejected_access_token:
                self.expires_at = datetime.now(UTC) - timedelta(seconds=1)

    async def _execute_authed_query(
        self, operation_name: str, query: GraphQLRequest, variable_values: dict[str, Any]
    ) -> dict[str, Any]:
        """Send one authenticated GraphQL operation with the current access token.

        Args:
            operation_name: GraphQL operation name to execute.
            query: Parsed GraphQL request.
            variable_values: Variables to send with the operation.

        Returns:
            The decoded GraphQL response data.

        Raises:
            CarrierApiAuthError: If Carrier rejects the access token.
            CarrierApiConnectionError: If the request fails in transport.
            CarrierApiGraphqlError: If Carrier returns GraphQL errors.
        """
        transport = self._graphql_transport(
            "https://dataservice.infinity.iot.carrier.com/graphql",
            headers={"Authorization": f"{self.token_type} {self.access_token}"},
        )
        try:
            async with Client(
                transport=transport,
                fetch_schema_from_transport=False,
                execute_timeout=GRAPHQL_EXECUTE_TIMEOUT_SECONDS,
            ) as session:
                result: dict[str, Any] = await session.execute(
                    query, variable_values=variable_values, operation_name=operation_name
                )
                return result
        except TransportQueryError as error:
            raise CarrierApiGraphqlError(
                f"Carrier GraphQL operation failed: {operation_name}"
            ) from error
        except _CONNECTION_ERRORS as error:
            if _is_auth_transport_error(error):
                raise CarrierApiAuthError(
                    f"Carrier authorization failed during GraphQL operation: {operation_name}"
                ) from error
            raise CarrierApiConnectionError(
                f"Carrier connection failed during GraphQL operation: {operation_name}"
            ) from error
        except GraphQLError as error:
            raise CarrierApiGraphqlError(
                f"Carrier GraphQL operation failed: {operation_name}"
            ) from error

    async def get_user_info(self) -> dict[str, Any]:
        """Fetch Carrier account profile, location, and device metadata.

        Returns:
            The decoded ``getUser`` GraphQL response data.
        """
        operation_name = "getUser"
        query = gql(
            """
            query getUser(
                $userName: String!,
                $appVersion: String,
                $brand: String,
                $os: String,
                $osVersion: String
            ) {
                user(
                    userName: $userName
                    appVersion: $appVersion
                    brand: $brand
                    os: $os
                    osVersion: $osVersion
                ) {
                    username
                    identityId
                    first
                    last
                    email
                    emailVerified
                    postal
                    locations {
                        locationId
                        name
                        systems {
                            config {
                                zones {
                                    id
                                    enabled
                                }
                            }
                            profile {
                                serial
                                name
                            }
                            status {
                                isDisconnected
                            }
                        }
                        devices {
                            deviceId
                            type
                            thingName
                            name
                            connectionStatus
                        }
                    }
                }
            }
            """
        )
        variable_values = {"userName": self.username}
        return await self.authed_query(
            operation_name=operation_name, query=query, variable_values=variable_values
        )

    async def get_systems(self) -> dict[str, Any]:
        """Fetch configured Carrier Infinity systems for the current user.

        Returns:
            The decoded ``getInfinitySystems`` GraphQL response data containing
            profile, status, and config payloads.
        """
        operation_name = "getInfinitySystems"
        query = gql(
            """
            query getInfinitySystems($userName: String!) {
              infinitySystems(userName: $userName) {
                profile {
                  serial
                  name
                  firmware
                  model
                  brand
                  indoorModel
                  indoorSerial
                  idutype
                  idusource
                  outdoorModel
                  outdoorSerial
                  odutype
                }
                status {
                  localTime
                  localTimeOffset
                  utcTime
                  wcTime
                  isDisconnected
                  cfgem
                  mode
                  vacatrunning
                  oat
                  odu {
                    type
                    opstat
                    opmode
                    iducfm
                    blwrpm
                    statpress
                    lockactive
                    oducoiltmp
                    linevolt
                    comprpm
                    suctpress
                    sucttemp
                    suctsupheat
                    dischargetmp
                    exvpos
                  }
                  filtrlvl
                  idu {
                    type
                    opstat
                    cfm
                    statpress
                    blwrpm
                    inducerrpm
                    lockoutactive
                  }
                  vent
                  ventlvl
                  humid
                  humlvl
                  uvlvl
                  zones {
                    id
                    rt
                    rh
                    fan
                    htsp
                    clsp
                    hold
                    enabled
                    currentActivity
                    zoneconditioning
                    occupancy
                    damperposition
                  }
                }
                config {
                  etag
                  mode
                  cfgem
                  cfgdead
                  cfgvent
                  cfghumid
                  cfguv
                  cfgfan
                  heatsource
                  vacat
                  vacstart
                  vacend
                  vacmint
                  vacmaxt
                  vacfan
                  fueltype
                  gasunit
                  vacat
                  filtertype
                  filterinterval
                  humidityVacation {
                    rclgovercool
                    ventspdclg
                    ventclg
                    rhtg
                    humidifier
                    humid
                    venthtg
                    rclg
                    ventspdhtg
                  }
                  zones {
                    id
                    name
                    enabled
                    hold
                    holdActivity
                    otmr
                    occEnabled
                    program {
                      id
                      etag
                      day {
                        id
                        etag
                        zoneId
                        period {
                          id
                          zoneId
                          dayId
                          activity
                          time
                          enabled
                        }
                      }
                    }
                    activities {
                      id
                      zoneId
                      type
                      fan
                      htsp
                      clsp
                    }
                  }
                  humidityAway {
                    humid
                    humidifier
                    rhtg
                    rclg
                    rclgovercool
                    venthtg
                    ventspdhtg
                    ventclg
                    ventspdclg
                  }
                  humidityHome {
                    humid
                    humidifier
                    rhtg
                    rclg
                    rclgovercool
                    venthtg
                    ventspdhtg
                    ventclg
                    ventspdclg
                  }
                }
              }
            }
            """
        )
        variable_values = {"userName": self.username}
        return await self.authed_query(
            operation_name=operation_name, query=query, variable_values=variable_values
        )

    async def get_energy(self, system_serial: str) -> dict[str, Any]:
        """Fetch energy configuration and usage for a Carrier system.

        Args:
            system_serial: Serial number of the Carrier system to query.

        Returns:
            The decoded ``getInfinityEnergy`` GraphQL response data.
        """
        operation_name = "getInfinityEnergy"
        query = gql(
            """
            query getInfinityEnergy($serial: String!) {
              infinityEnergy(serial: $serial) {
                energyConfig {
                  cooling {
                    display
                    enabled
                  }
                  eheat {
                    display
                    enabled
                  }
                  fan {
                    display
                    enabled
                  }
                  fangas {
                    display
                    enabled
                  }
                  gas {
                    display
                    enabled
                  }
                  hpheat {
                    display
                    enabled
                  }
                  looppump {
                    display
                    enabled
                  }
                  reheat {
                    display
                    enabled
                  }
                  hspf
                  seer
                }
                energyPeriods {
                  energyPeriodType
                  eHeatKwh
                  coolingKwh
                  fanGasKwh
                  fanKwh
                  hPHeatKwh
                  loopPumpKwh
                  gasKwh
                  reheatKwh
                }
              }
            }
            """
        )
        variable_values = {"serial": system_serial}
        return await self.authed_query(
            operation_name=operation_name, query=query, variable_values=variable_values
        )

    async def load_data(self) -> list[System]:
        """Load all Carrier systems with status, config, and energy models.

        Returns:
            A list of fully constructed system aggregates for the account.
        """
        systems_response = await self.get_systems()
        systems = []
        for system_response in systems_response["infinitySystems"]:
            profile = Profile(raw=system_response["profile"])
            status = Status(raw=system_response["status"])
            config = Config(raw=system_response["config"])
            energy_response = await self.get_energy(profile.serial)
            energy = Energy(raw=energy_response["infinityEnergy"])
            systems.append(System(profile=profile, status=status, config=config, energy=energy))
        return systems

    async def get_entry_level_systems(self) -> dict[str, Any]:
        """Fetch entry-level (Smart Thermostat) systems for the current user.

        These are the non-Infinity Carrier Smart Thermostat devices, exposed by
        a separate query from ``infinitySystems``.

        Returns:
            The decoded ``getEntryLevelSystems`` GraphQL response data.
        """
        operation_name = "getEntryLevelSystems"
        query = gql(
            """
            query getEntryLevelSystems($username: String!) {
              entryLevelSystems(username: $username) {
                serial
                name
                location_id
                model
                firmware
                temp_unit_format
                connection {
                  isConnected
                  deviceId
                }
                zones {
                  index
                  mode
                  rt
                  rh
                  clsp { current min }
                  htsp { current max }
                  fan_mode
                  schedule_enabled
                  hold_end_time
                  hold_countdown
                  stage_status
                  outside_temp
                }
              }
            }
            """
        )
        variable_values = {"username": self.username}
        return await self.authed_query(
            operation_name=operation_name, query=query, variable_values=variable_values
        )

    async def load_entry_level_data(self) -> list[EntryLevelSystem]:
        """Load all entry-level systems for the account.

        Returns:
            A list of entry-level system models for the account.
        """
        response = await self.get_entry_level_systems()
        return [
            EntryLevelSystem(raw=system_response)
            for system_response in (response.get("entryLevelSystems") or [])
        ]

    async def update_entry_level_zone(
        self,
        serial: str,
        index: int = 0,
        mode: str | None = None,
        cool_set_point: float | None = None,
        heat_set_point: float | None = None,
        schedule_enabled: bool | None = None,
        hold_end_time: int | None = None,
        fan_mode: str | None = None,
    ) -> dict[str, Any]:
        """Update an entry-level zone's mode, set points, hold, or fan.

        Only the provided fields are sent. Carrier expects the cool and heat set
        points together, so pass both when changing a set point.

        Args:
            serial: Serial number of the entry-level system to update.
            index: Zone index to update (entry-level systems are single-zone).
            mode: Requested HVAC mode (``cool``/``heat``/``off``/``auto``).
            cool_set_point: Requested cool set point.
            heat_set_point: Requested heat set point.
            schedule_enabled: ``False`` holds the zone, ``True`` resumes the
                programmed schedule.
            hold_end_time: Optional Carrier hold-until value.
            fan_mode: Requested fan mode.

        Returns:
            The decoded mutation response.
        """
        query = gql(
            """
            mutation updateEntryLevelZone($input: EntryLevelZoneInput!) {
              updateEntryLevelZone(input: $input) {
                success
              }
            }
            """
        )
        zone_input: dict[str, Any] = {"serial": serial, "index": index}
        if mode is not None:
            zone_input["mode"] = mode
        if cool_set_point is not None:
            zone_input["clsp"] = {"current": cool_set_point}
        if heat_set_point is not None:
            zone_input["htsp"] = {"current": heat_set_point}
        if schedule_enabled is not None:
            zone_input["schedule_enabled"] = schedule_enabled
        if hold_end_time is not None:
            zone_input["hold_end_time"] = hold_end_time
        if fan_mode is not None:
            zone_input["fan_mode"] = fan_mode
        _LOGGER.debug("updateEntryLevelZone: %s", zone_input)
        return await self.authed_query(
            operation_name="updateEntryLevelZone",
            query=query,
            variable_values={"input": zone_input},
        )

    async def hold_entry_level_zone(
        self,
        serial: str,
        index: int = 0,
        cool_set_point: float | None = None,
        heat_set_point: float | None = None,
        hold_end_time: int | None = None,
    ) -> dict[str, Any]:
        """Hold an entry-level zone off its schedule at the given set points.

        Args:
            serial: Serial number of the entry-level system to update.
            index: Zone index to update.
            cool_set_point: Optional cool set point to apply with the hold.
            heat_set_point: Optional heat set point to apply with the hold.
            hold_end_time: Optional Carrier hold-until value.

        Returns:
            The decoded mutation response.
        """
        return await self.update_entry_level_zone(
            serial,
            index,
            cool_set_point=cool_set_point,
            heat_set_point=heat_set_point,
            schedule_enabled=False,
            hold_end_time=hold_end_time,
        )

    async def resume_entry_level_schedule(self, serial: str, index: int = 0) -> dict[str, Any]:
        """Clear an entry-level zone hold and resume its programmed schedule.

        Args:
            serial: Serial number of the entry-level system to update.
            index: Zone index to update.

        Returns:
            The decoded mutation response.
        """
        return await self.update_entry_level_zone(serial, index, schedule_enabled=True)

    async def _run_infinity_mutation(
        self, operation_name: str, query: GraphQLRequest, variables: dict[str, Any]
    ) -> dict[str, Any]:
        """Run a Carrier Infinity mutation, then ask the websocket to reconcile.

        Args:
            operation_name: GraphQL mutation operation name.
            query: Parsed GraphQL mutation.
            variables: GraphQL variables for the mutation.

        Returns:
            The decoded mutation response.
        """
        _LOGGER.debug("%s: %s", operation_name, variables)
        response = await self.authed_query(
            operation_name=operation_name, query=query, variable_values=variables
        )
        if self.api_websocket is not None:
            # The mutation has already succeeded. Losing the socket now
            # must not turn that success into a failed or repeated write.
            try:
                await self.api_websocket.send_reconcile()
            except (ClientError, OSError) as error:
                _LOGGER.warning(
                    "Websocket reconcile failed after %s succeeded (%s)",
                    operation_name,
                    type(error).__name__,
                )
        else:
            _LOGGER.warning("No API websocket connection")
        return response

    async def _update_infinity_config(self, variables: dict[str, Any]) -> dict[str, Any]:
        """Run the Carrier system-level configuration mutation.

        Args:
            variables: GraphQL variables containing an ``InfinityConfigInput``.

        Returns:
            The decoded mutation response.
        """
        return await self._run_infinity_mutation(
            "updateInfinityConfig", UPDATE_INFINITY_CONFIG_MUTATION, variables
        )

    async def _update_infinity_zone_activity(self, variables: dict[str, Any]) -> dict[str, Any]:
        """Run the Carrier zone activity configuration mutation.

        Args:
            variables: GraphQL variables containing an ``InfinityZoneActivityInput``.

        Returns:
            The decoded mutation response.
        """
        return await self._run_infinity_mutation(
            "updateInfinityZoneActivity", UPDATE_INFINITY_ZONE_ACTIVITY_MUTATION, variables
        )

    async def _update_infinity_zone_config(self, variables: dict[str, Any]) -> dict[str, Any]:
        """Run the Carrier zone configuration mutation.

        Args:
            variables: GraphQL variables containing an ``InfinityZoneConfigInput``.

        Returns:
            The decoded mutation response.
        """
        return await self._run_infinity_mutation(
            "updateInfinityZoneConfig", UPDATE_INFINITY_ZONE_CONFIG_MUTATION, variables
        )

    async def _update_infinity_program_day(self, variables: dict[str, Any]) -> dict[str, Any]:
        """Run the Carrier zone program day mutation.

        Args:
            variables: GraphQL variables containing an ``InfinityProgramDayInput``.

        Returns:
            The decoded mutation response.
        """
        return await self._run_infinity_mutation(
            "updateInfinityProgramDay", UPDATE_INFINITY_PROGRAM_DAY_MUTATION, variables
        )

    async def set_system_vacation(self, system_serial: str, enabled: bool) -> dict[str, Any]:
        """Enable or disable the Carrier system-wide Vacation flag.

        This changes the system-level Vacation state, not a per-zone hold.
        The existing Vacation dates and comfort setpoints are not modified.

        Args:
            system_serial: Serial number of the Carrier Infinity system.
            enabled: Whether system-wide Vacation should be active.

        Returns:
            The decoded updateInfinityConfig mutation response.
        """
        variables = {
            "input": {
                "serial": system_serial,
                "vacat": "on" if enabled else "off",
            }
        }
        return await self._update_infinity_config(variables)

    async def set_config_mode(self, system_serial: str, mode: SystemModes) -> dict[str, Any]:
        """Update a Carrier system's operating mode.

        Args:
            system_serial: Serial number of the system to update.
            mode: Requested system operating mode.

        Returns:
            The decoded mutation response.

        Raises:
            ValueError: If ``mode`` is not a ``SystemModes`` member.
        """
        if mode not in SystemModes:
            raise ValueError(f"{mode} is not a valid system mode")
        variables = {"input": {"serial": system_serial, "mode": mode.value}}
        return await self._update_infinity_config(variables)

    async def set_config_heat_humidity(
        self, system_serial: str, humidity_target: int
    ) -> dict[str, Any]:
        """Update the heating humidifier target for home mode.

        Args:
            system_serial: Serial number of the system to update.
            humidity_target: Target relative humidity percentage. Carrier
                accepts zero or five-percent increments from 5 through 45.

        Returns:
            The decoded mutation response.

        Raises:
            ValueError: If ``humidity_target`` is outside Carrier's accepted
                values.
        """
        if humidity_target not in [0, 5, 10, 15, 20, 25, 30, 35, 40, 45]:
            raise ValueError(f"{humidity_target} is not a valid humidity target")
        variables = {"input": {"serial": system_serial, "humidityHome": {}}}
        if humidity_target == 0:
            variables["input"]["humidityHome"] = {"humidifier": "off"}
        else:
            variables["input"]["humidityHome"] = {"humidifier": "on", "rhtg": humidity_target / 5}
        return await self._update_infinity_config(variables)

    async def set_heat_source(
        self, system_serial: str, heat_source: HeatSourceTypes
    ) -> dict[str, Any]:
        """Update which equipment source should provide heat.

        Args:
            system_serial: Serial number of the system to update.
            heat_source: Requested heat source routing mode.

        Returns:
            The decoded mutation response.

        Raises:
            ValueError: If ``heat_source`` is not a ``HeatSourceTypes`` member.
        """
        if heat_source not in HeatSourceTypes:
            raise ValueError(f"{heat_source} is not a valid heat source")
        variables = {"input": {"serial": system_serial, "heatsource": heat_source.value}}
        return await self._update_infinity_config(variables)

    async def set_humidifier(
        self,
        system_serial: str,
        humidifier_on: bool | None = None,
        over_cooling: bool | None = None,
        cooling_percent: Literal[5, 10, 15, 20, 25, 30, 35, 40, 45] | None = None,
        heating_percent: Literal[5, 10, 15, 20, 25, 30, 35, 40, 45] | None = None,
    ) -> dict[str, Any]:
        """Update home-mode humidifier and dehumidification settings.

        Args:
            system_serial: Serial number of the system to update.
            humidifier_on: When ``False``, disable humidification. ``None``
                leaves the default manual-on mutation payload in place.
            over_cooling: Optional over-cooling setting for dehumidification.
            cooling_percent: Optional cooling humidity target in five-percent
                increments accepted by Carrier.
            heating_percent: Optional heating humidity target in five-percent
                increments accepted by Carrier.

        Returns:
            The decoded mutation response.
        """
        variables: dict[str, Any] = {
            "input": {
                "serial": system_serial,
                "humidityHome": {
                    "humid": "manual",
                    "humidifier": "on",
                },
            }
        }

        if humidifier_on is not None and humidifier_on is False:
            variables["input"]["humidityHome"] = {
                "humid": "off",
                "humidifier": "off",
            }
        if over_cooling is not None:
            variables["input"]["humidityHome"]["rclgovercool"] = "on" if over_cooling else "off"
        if cooling_percent is not None:
            variables["input"]["humidityHome"]["rclg"] = cooling_percent / 5
        if heating_percent is not None:
            variables["input"]["humidityHome"]["rhtg"] = heating_percent / 5
        return await self._update_infinity_config(variables)

    async def set_ventilation(
        self,
        system_serial: str,
        *,
        heating_speed: VentilationSpeeds | None = None,
        cooling_speed: VentilationSpeeds | None = None,
    ) -> dict[str, Any]:
        """Update the home profile's ventilator (ERV/HRV) speed for heating and/or cooling.

        Only the speeds given are sent, so the other speed and the profile's
        humidifier settings stay as they are. The ventilator settings are read
        back as ``Config.home_ventilation``.

        The value applies within the profile's fresh air mode (see
        ``VentilationSpeeds``); this method doesn't change the mode. Seen on
        the thermostat for the heating speed (``LOW``/``MEDIUM``/``HIGH`` in
        auto; ``HIGH``, ``LOW_100`` and ``LOW_50`` in manual) and for the
        cooling speed in manual. A cooling speed written while cooling was in
        auto (in winter) showed up in Carrier's data but never on the
        thermostat, also when the heating speed in the same call did.

        Args:
            system_serial: Serial number of the system to update.
            heating_speed: Ventilator speed while heating, or ``None`` to leave it.
            cooling_speed: Ventilator speed while cooling, or ``None`` to leave it.

        Returns:
            The decoded mutation response.

        Raises:
            ValueError: If neither speed is given.
            TypeError: If a speed is not a ``VentilationSpeeds`` member.
        """
        humidity_home: dict[str, str] = {}
        for field, speed in (("ventspdhtg", heating_speed), ("ventspdclg", cooling_speed)):
            if speed is None:
                continue
            if not isinstance(speed, VentilationSpeeds):
                raise TypeError(f"{speed!r} is not a VentilationSpeeds member")
            humidity_home[field] = speed.value
        if not humidity_home:
            raise ValueError("set_ventilation needs a heating or cooling speed")
        variables = {"input": {"serial": system_serial, "humidityHome": humidity_home}}
        return await self._update_infinity_config(variables)

    async def update_fan(
        self, system_serial: str, zone_id: str, activity_type: ActivityTypes, fan_mode: FanModes
    ) -> dict[str, Any]:
        """Update the fan mode for a zone activity.

        Args:
            system_serial: Serial number of the system to update.
            zone_id: Carrier zone identifier.
            activity_type: Activity whose fan mode should be changed.
            fan_mode: Requested fan mode.

        Returns:
            The decoded mutation response.

        Raises:
            ValueError: If ``fan_mode`` or ``activity_type`` is not a valid enum
                member.
        """
        if fan_mode not in FanModes:
            raise ValueError(f"{fan_mode} is not a valid fan mode")
        if activity_type not in ActivityTypes:
            raise ValueError(f"{activity_type} is not a valid activity type")
        variables = {
            "input": {
                "serial": system_serial,
                "zoneId": zone_id,
                "activityType": activity_type.value,
                "fan": fan_mode.value,
            }
        }
        return await self._update_infinity_zone_activity(variables=variables)

    async def set_config_hold(
        self,
        system_serial: str,
        zone_id: str,
        activity_type: ActivityTypes,
        hold_until: str | None = None,
    ) -> dict[str, Any]:
        """Place a zone on hold for a selected activity.

        Args:
            system_serial: Serial number of the system to update.
            zone_id: Carrier zone identifier.
            activity_type: Activity to hold.
            hold_until: Optional Carrier hold-until time string. ``None`` keeps
                the hold indefinite according to Carrier's API behavior.

        Returns:
            The decoded mutation response.

        Raises:
            ValueError: If ``activity_type`` is not a valid enum member.
        """
        if activity_type not in ActivityTypes:
            raise ValueError(f"{activity_type} is not a valid activity type")
        variables = {
            "input": {
                "serial": system_serial,
                "zoneId": zone_id,
                "hold": "on",
                "holdActivity": activity_type.value,
                "otmr": hold_until,
            }
        }
        return await self._update_infinity_zone_config(variables=variables)

    async def resume_schedule(self, system_serial: str, zone_id: str) -> dict[str, Any]:
        """Clear a zone hold and resume its programmed schedule.

        Args:
            system_serial: Serial number of the system to update.
            zone_id: Carrier zone identifier.

        Returns:
            The decoded mutation response.
        """
        variables = {
            "input": {
                "serial": system_serial,
                "zoneId": zone_id,
                "hold": "off",
                "holdActivity": None,
                "otmr": None,
            }
        }
        return await self._update_infinity_zone_config(variables=variables)

    async def set_config_activity(
        self,
        system_serial: str,
        zone_id: str,
        activity_type: ActivityTypes,
        heat_set_point: str,
        cool_set_point: str,
        fan_mode: FanModes | None = None,
    ) -> dict[str, Any]:
        """Update a zone's activity set points and optional fan mode.

        Args:
            system_serial: Serial number of the system to update.
            zone_id: Carrier zone identifier.
            activity_type: Activity to update.
            heat_set_point: requested heat set point as Carrier expects it.
            cool_set_point: requested cool set point as Carrier expects it.
            fan_mode: Optional fan mode to include in the activity update.

        Returns:
            The decoded mutation response.

        Raises:
            ValueError: If ``fan_mode`` or ``activity_type`` is not a valid enum
                member.
        """
        if activity_type not in ActivityTypes:
            raise ValueError(f"{activity_type} is not a valid activity type")
        variables = {
            "input": {
                "serial": system_serial,
                "zoneId": zone_id,
                "activityType": activity_type.value,
                "htsp": heat_set_point,
                "clsp": cool_set_point,
            }
        }
        if fan_mode is not None:
            if fan_mode not in FanModes:
                raise ValueError(f"{fan_mode} is not a valid fan mode")
            variables["input"]["fan"] = fan_mode.value
        return await self._update_infinity_zone_activity(variables=variables)

    async def set_config_manual_activity(
        self,
        system_serial: str,
        zone_id: str,
        heat_set_point: str,
        cool_set_point: str,
        fan_mode: FanModes | None = None,
    ) -> dict[str, Any]:
        """Update a zone's manual activity set points and optional fan mode.

        Args:
            system_serial: Serial number of the system to update.
            zone_id: Carrier zone identifier.
            heat_set_point: Requested heat set point as Carrier expects it.
            cool_set_point: Requested cool set point as Carrier expects it.
            fan_mode: Optional fan mode to include in the manual activity update.

        Returns:
            The decoded mutation response.

        Raises:
            ValueError: If ``fan_mode`` is supplied and is not a valid enum
                member.
        """
        return await self.set_config_activity(
            system_serial=system_serial,
            zone_id=zone_id,
            activity_type=ActivityTypes.MANUAL,
            heat_set_point=heat_set_point,
            cool_set_point=cool_set_point,
            fan_mode=fan_mode,
        )

    async def set_program_day(
        self,
        system_serial: str,
        zone_id: str,
        day_id: str,
        periods: list[dict[str, str]],
        etag: str,
    ) -> dict[str, Any]:
        """Replace one day of a zone's program.

        The Carrier replaces the day with the periods sent, so pass every period
        of the day, enabled or not, as the systems query returns them.

        Args:
            system_serial: Serial number of the system to update.
            zone_id: Carrier zone identifier.
            day_id: Carrier day identifier as the program returns it (``"0"`` to
                ``"6"``).
            periods: The day's periods, each with ``id`` and ``activity`` and
                optionally ``time`` (``HH:MM``) and ``enabled`` (``on``/``off``).
            etag: Etag read from the systems query, which the mutation requires.

        Returns:
            The decoded mutation response.

        Raises:
            ValueError: If a period is missing ``id`` or ``activity``, has an
                unknown key, or names an activity that is not a valid
                ``ActivityTypes`` value.
        """
        activities = {activity.value for activity in ActivityTypes}
        allowed_keys = {"id", "activity", "time", "enabled"}
        for period in periods:
            unknown_keys = set(period) - allowed_keys
            if unknown_keys:
                raise ValueError(f"unknown program period keys: {sorted(unknown_keys)}")
            if not period.get("id"):
                raise ValueError("program period is missing its id")
            if period.get("activity") not in activities:
                raise ValueError(f"{period.get('activity')} is not a valid activity type")
        variables = {
            "input": {
                "serial": system_serial,
                "etag": etag,
                "zoneId": zone_id,
                "dayId": day_id,
                "period": [dict(period) for period in periods],
            }
        }
        return await self._update_infinity_program_day(variables=variables)
