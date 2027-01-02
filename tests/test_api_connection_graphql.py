"""Tests for Carrier GraphQL API connection helpers."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import json
import logging
from pathlib import Path
from typing import Any, ClassVar, Self, cast
from unittest.mock import AsyncMock

from aiohttp import ClientConnectionError, ClientError, ClientSession
from gql import Client, GraphQLRequest, gql
from gql.transport.aiohttp import AIOHTTPTransport
from gql.transport.exceptions import TransportQueryError, TransportServerError
from graphql import (
    FieldNode,
    GraphQLSchema,
    OperationDefinitionNode,
    SelectionSetNode,
    build_client_schema,
    print_ast,
    validate,
)
from graphql.execution.values import get_variable_values
import pytest

import carrier_api
from carrier_api import errors
from carrier_api.api_connection_graphql import (
    GRAPHQL_NO_AUTH_URL,
    UPDATE_INFINITY_CONFIG_MUTATION,
    ApiConnectionGraphql,
)
from carrier_api.const import (
    TOKEN_REFRESH_MARGIN_SECONDS,
    ActivityTypes,
    FanModes,
    HeatSourceTypes,
    SystemModes,
    VentilationSpeeds,
)
from carrier_api.system import System


class FakeSession:
    """Minimal session double used by connection tests."""

    def __init__(self) -> None:
        """Initialize captured session state."""
        self.closed = False

    async def close(self) -> None:
        """Record that the session was closed."""
        self.closed = True


class FakeGraphQLClient:
    """Minimal gql client double that captures constructor arguments."""

    execute_timeout: int | float | None = None

    def __init__(self, **kwargs: Any) -> None:
        """Capture gql client keyword arguments.

        Args:
            kwargs: Keyword arguments passed to ``gql.Client``.
        """
        self.kwargs = kwargs
        FakeGraphQLClient.execute_timeout = kwargs.get("execute_timeout")

    async def __aenter__(self) -> Self:
        """Enter the fake async context manager.

        Returns:
            The fake GraphQL client.
        """
        return self

    async def __aexit__(self, *args: object) -> None:
        """Exit the fake async context manager.

        Args:
            args: Context manager exception details.
        """

    async def execute(
        self,
        query: GraphQLRequest,
        *,
        variable_values: dict[str, Any],
        operation_name: str,
    ) -> dict[str, Any]:
        """Return captured query metadata.

        Args:
            query: GraphQL request.
            variable_values: Variables supplied to the query.
            operation_name: GraphQL operation name.

        Returns:
            Captured query metadata.
        """
        return {
            "query": query,
            "variables": variable_values,
            "operation_name": operation_name,
        }


def graphql_client_double(
    *,
    result: dict[str, Any] | None = None,
    error: BaseException | None = None,
) -> type[object]:
    """Create a GraphQL client double that returns or raises during execute.

    Args:
        result: Optional GraphQL result returned by ``execute``.
        error: Optional error raised by ``execute``.

    Returns:
        A GraphQL client double class suitable for monkeypatching ``Client``.
    """

    class ConfiguredGraphQLClient:
        """GraphQL client double with configured execute behavior."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            """Accept GraphQL client construction arguments."""

        async def __aenter__(self) -> Self:
            """Return the fake session.

            Returns:
                The fake GraphQL session.
            """
            return self

        async def __aexit__(self, *args: object) -> None:
            """Exit the fake session context."""

        async def execute(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            """Return or raise the configured GraphQL result.

            Returns:
                The configured GraphQL result.

            Raises:
                BaseException: When ``error`` is configured.
            """
            if error is not None:
                raise error
            assert result is not None
            return result

    return ConfiguredGraphQLClient


class SpyConnection(ApiConnectionGraphql):
    """Connection test double that captures GraphQL and mutation calls."""

    def __init__(self) -> None:
        """Initialize the connection with a fake HTTP session."""
        super().__init__(
            username="user@example.com",
            password="password",
            client_session=cast("ClientSession", FakeSession()),
        )
        self.authed_calls: list[tuple[str, dict[str, Any]]] = []
        self.config_updates: list[dict[str, Any]] = []
        self.zone_activity_updates: list[dict[str, Any]] = []
        self.zone_config_updates: list[dict[str, Any]] = []
        self.login_count = 0
        self.refresh_count = 0

    async def login(self) -> None:
        """Record login calls and seed token state."""
        self.login_count += 1
        self.refresh_token = "refresh"
        self.expires_at = datetime.now(UTC) + timedelta(hours=1)

    async def refresh_auth_token(self) -> None:
        """Record refresh calls and extend token state."""
        self.refresh_count += 1
        self.expires_at = datetime.now(UTC) + timedelta(hours=1)

    async def authed_query(
        self,
        operation_name: str,
        query: GraphQLRequest,
        variable_values: dict[str, Any],
    ) -> dict[str, Any]:
        """Capture authenticated query metadata.

        Args:
            operation_name: GraphQL operation name.
            query: Parsed GraphQL request.
            variable_values: GraphQL variables.

        Returns:
            A small response containing the operation metadata.
        """
        assert query is not None
        self.authed_calls.append((operation_name, variable_values))
        return {"operation": operation_name, "variables": variable_values}

    async def _update_infinity_config(self, variables: dict[str, Any]) -> dict[str, Any]:
        """Capture system config mutation variables.

        Args:
            variables: Mutation variables.

        Returns:
            A small mutation result.
        """
        self.config_updates.append(variables)
        return {"ok": True, "variables": variables}

    async def _update_infinity_zone_activity(self, variables: dict[str, Any]) -> dict[str, Any]:
        """Capture zone activity mutation variables.

        Args:
            variables: Mutation variables.

        Returns:
            A small mutation result.
        """
        self.zone_activity_updates.append(variables)
        return {"ok": True, "variables": variables}

    async def _update_infinity_zone_config(self, variables: dict[str, Any]) -> dict[str, Any]:
        """Capture zone config mutation variables.

        Args:
            variables: Mutation variables.

        Returns:
            A small mutation result.
        """
        self.zone_config_updates.append(variables)
        return {"ok": True, "variables": variables}


@pytest.mark.asyncio
async def test_authed_query_uses_extended_execute_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Authenticated queries allow slow Carrier responses to complete."""
    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client",
        FakeGraphQLClient,
    )
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )
    connection.refresh_token = "refresh"
    connection.token_type = "Bearer"
    connection.access_token = "access"
    connection.expires_at = datetime.now(UTC) + timedelta(hours=1)

    await connection.authed_query(
        operation_name="ExampleQuery",
        query=gql("query ExampleQuery { example }"),
        variable_values={},
    )

    assert FakeGraphQLClient.execute_timeout == 60


@pytest.fixture
def connection() -> SpyConnection:
    """Build a spy connection for API helper tests.

    Returns:
        A connection double that captures calls instead of using the network.
    """
    return SpyConnection()


def test_public_error_exports_use_carrier_api_prefix() -> None:
    """Expose Carrier-prefixed public API exception classes."""
    assert errors.CarrierApiError.__name__ == "CarrierApiError"
    assert errors.CarrierApiAuthError.__name__ == "CarrierApiAuthError"
    assert errors.CarrierApiConnectionError.__name__ == "CarrierApiConnectionError"
    assert errors.CarrierApiGraphqlError.__name__ == "CarrierApiGraphqlError"
    assert errors.CarrierApiTokenRefreshError.__name__ == "CarrierApiTokenRefreshError"
    assert errors.CarrierApiRateLimitError.__name__ == "CarrierApiRateLimitError"
    assert errors.CarrierApiWebsocketError.__name__ == "CarrierApiWebsocketError"
    assert issubclass(errors.CarrierApiAuthError, errors.CarrierApiError)
    assert issubclass(errors.CarrierApiConnectionError, errors.CarrierApiError)
    assert issubclass(errors.CarrierApiConnectionError, ClientError)
    assert issubclass(errors.CarrierApiGraphqlError, errors.CarrierApiError)
    assert issubclass(errors.CarrierApiTokenRefreshError, errors.CarrierApiConnectionError)
    assert not issubclass(errors.CarrierApiTokenRefreshError, errors.CarrierApiAuthError)
    assert issubclass(errors.CarrierApiRateLimitError, errors.CarrierApiTokenRefreshError)
    assert not issubclass(errors.CarrierApiRateLimitError, errors.CarrierApiAuthError)
    assert issubclass(errors.CarrierApiWebsocketError, errors.CarrierApiConnectionError)
    assert carrier_api.CarrierApiError is errors.CarrierApiError
    assert carrier_api.CarrierApiAuthError is errors.CarrierApiAuthError
    assert carrier_api.CarrierApiConnectionError is errors.CarrierApiConnectionError
    assert carrier_api.CarrierApiGraphqlError is errors.CarrierApiGraphqlError
    assert carrier_api.CarrierApiTokenRefreshError is errors.CarrierApiTokenRefreshError
    assert carrier_api.CarrierApiRateLimitError is errors.CarrierApiRateLimitError
    assert carrier_api.CarrierApiWebsocketError is errors.CarrierApiWebsocketError
    assert errors.AuthError is errors.CarrierApiAuthError
    assert errors.BaseError is errors.CarrierApiError
    assert carrier_api.AuthError is errors.CarrierApiAuthError
    assert carrier_api.BaseError is errors.CarrierApiError


@pytest.mark.asyncio
async def test_login_failure_uses_readable_message_and_preserves_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expose a readable auth failure message while preserving payload access.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client.
    """
    payload = {
        "assistedLogin": {
            "success": False,
            "status": "FAILED",
            "errorMessage": "invalid credentials",
        }
    }

    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client", graphql_client_double(result=payload)
    )
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )

    with pytest.raises(errors.CarrierApiAuthError) as error:
        await connection.login()

    assert error.value.args[0] == "Carrier assistedLogin failed: invalid credentials"
    assert error.value.payload == payload


@pytest.mark.asyncio
async def test_login_failure_logs_status_and_hides_tokens(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Debug-log why Carrier refused a login without logging token values.

    Carrier reports most refusals only as ``"Login Failed."``, so the
    ``status`` field is the only clue to the cause.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client.
        caplog: Pytest log capture fixture.
    """
    payload = {
        "assistedLogin": {
            "success": False,
            "status": "LOCKED_OUT",
            "errorMessage": "Login Failed.",
            "data": {"access_token": "secret-access", "refresh_token": "secret-refresh"},
        }
    }
    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client", graphql_client_double(result=payload)
    )
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )

    with (
        caplog.at_level(logging.DEBUG, logger="carrier_api.api_connection_graphql"),
        pytest.raises(errors.CarrierApiAuthError),
    ):
        await connection.login()

    assert "status='LOCKED_OUT'" in caplog.text
    assert "errorMessage='Login Failed.'" in caplog.text
    assert "data keys=['access_token', 'refresh_token']" in caplog.text
    assert "secret-access" not in caplog.text
    assert "secret-refresh" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_message",
    [
        "API call exceeded rate limit due to too many requests.",
        "Too Many Requests",
    ],
)
async def test_login_treats_rate_limit_as_transient(
    monkeypatch: pytest.MonkeyPatch,
    error_message: str,
) -> None:
    """Raise a rate-limit error, not an auth error, when Carrier throttles a login.

    A throttled login says nothing about the password, so callers must be able
    to retry later instead of asking the user to reauthenticate.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client.
        error_message: Rate-limit message reported by Carrier.
    """
    payload = {
        "assistedLogin": {"success": False, "status": "FAILED", "errorMessage": error_message}
    }
    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client", graphql_client_double(result=payload)
    )
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )

    with pytest.raises(errors.CarrierApiRateLimitError) as error:
        await connection.login()

    assert not isinstance(error.value, errors.CarrierApiAuthError)
    assert error.value.payload == payload
    assert connection.refresh_token is None


@pytest.mark.asyncio
async def test_cleanup_leaves_provided_session_open() -> None:
    """Leave a caller-provided HTTP session open on cleanup."""
    session = FakeSession()
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", session),
    )

    await connection.cleanup()

    assert not session.closed


@pytest.mark.asyncio
async def test_cleanup_closes_owned_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Close the HTTP session the connection created itself.

    Args:
        monkeypatch: Pytest helper for replacing ``ClientSession``.
    """
    created: list[FakeSession] = []

    def session_factory(**_kwargs: Any) -> FakeSession:
        """Create and record a fake session.

        Args:
            _kwargs: ``ClientSession`` keyword arguments.

        Returns:
            A fake session.
        """
        session = FakeSession()
        created.append(session)
        return session

    monkeypatch.setattr("carrier_api.api_connection_graphql.ClientSession", session_factory)
    connection = ApiConnectionGraphql(username="user@example.com", password="password")

    await connection.cleanup()

    assert len(created) == 1
    assert created[0].closed


@pytest.mark.asyncio
async def test_cleanup_stops_websocket() -> None:
    """Stop the websocket tasks before closing the session."""

    class StoppableWebsocket:
        """Websocket manager double that records stop calls."""

        def __init__(self) -> None:
            """Initialize stop state."""
            self.stopped = False

        async def stop(self) -> None:
            """Record the stop request."""
            self.stopped = True

    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )
    websocket = StoppableWebsocket()
    connection.api_websocket = websocket  # type: ignore[assignment]

    await connection.cleanup()

    assert websocket.stopped


def test_token_state_is_instance_scoped() -> None:
    """Keep token state on each connection rather than shared class attributes."""
    first = ApiConnectionGraphql(
        username="first@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )
    second = ApiConnectionGraphql(
        username="second@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )

    first.access_token = "first-token"

    assert second.access_token is None
    assert "access_token" not in vars(ApiConnectionGraphql)
    assert "expires_at" not in vars(ApiConnectionGraphql)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cleanup_error",
    [
        ClientConnectionError("cleanup connection failed"),
        TimeoutError("cleanup timed out"),
        OSError("cleanup socket failed"),
    ],
)
async def test_cleanup_wraps_session_close_errors(
    cleanup_error: ClientError | TimeoutError | OSError,
) -> None:
    """Raise Carrier connection errors instead of raw session cleanup errors.

    Args:
        cleanup_error: Error raised by the fake session close.
    """

    class FailingCloseSession(FakeSession):
        """Session double that fails during cleanup."""

        async def close(self) -> None:
            """Raise the configured cleanup error.

            Raises:
                ClientError | TimeoutError | OSError: Always raised for this
                    failing session.
            """
            raise cleanup_error

    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FailingCloseSession()),
    )
    connection._owns_session = True

    with pytest.raises(errors.CarrierApiConnectionError) as error:
        await connection.cleanup()

    assert error.value.__cause__ is cleanup_error


class FetchAccessTokenClient:
    """GraphQL client double for ``fetchAccessToken`` refresh calls."""

    calls: ClassVar[list[dict[str, Any]]] = []
    result: ClassVar[object] = None
    error: ClassVar[BaseException | None] = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Accept GraphQL client construction arguments."""

    async def __aenter__(self) -> Self:
        """Return the fake session.

        Returns:
            The fake GraphQL session.
        """
        return self

    async def __aexit__(self, *args: object) -> None:
        """Exit the fake session context.

        Args:
            args: Context manager exception details.
        """

    async def execute(
        self,
        query: GraphQLRequest,
        *,
        variable_values: dict[str, Any],
        operation_name: str,
    ) -> object:
        """Record the refresh call and return or raise the configured outcome.

        Args:
            query: GraphQL request.
            variable_values: Variables supplied to the mutation.
            operation_name: GraphQL operation name.

        Returns:
            The configured GraphQL result.

        Raises:
            BaseException: When ``error`` is configured.
        """
        FetchAccessTokenClient.calls.append(
            {"operation_name": operation_name, "variables": variable_values}
        )
        if FetchAccessTokenClient.error is not None:
            raise FetchAccessTokenClient.error
        return FetchAccessTokenClient.result


@pytest.fixture
def fetch_access_token(monkeypatch: pytest.MonkeyPatch) -> type[FetchAccessTokenClient]:
    """Route GraphQL clients to the ``fetchAccessToken`` double.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client.

    Returns:
        The configured client double class.
    """
    FetchAccessTokenClient.calls = []
    FetchAccessTokenClient.result = None
    FetchAccessTokenClient.error = None
    monkeypatch.setattr("carrier_api.api_connection_graphql.Client", FetchAccessTokenClient)
    return FetchAccessTokenClient


def _fetch_result(**data: object) -> dict[str, Any]:
    """Build a successful ``fetchAccessToken`` result.

    Args:
        data: Token fields overriding the defaults.

    Returns:
        A GraphQL result payload.
    """
    token_data: dict[str, object] = {
        "token_type": "Bearer",
        "expires_in": 3600,
        "access_token": "new-access",
        "scope": "login",
        "refresh_token": "new-refresh",
        **data,
    }
    return {"fetchAccessToken": {"success": True, "errorMessage": None, "data": token_data}}


def _refresh_connection() -> ApiConnectionGraphql:
    """Build a connection holding a stored refresh token.

    Returns:
        A connection ready for ``refresh_auth_token``.
    """
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )
    connection.refresh_token = "old-refresh"
    return connection


@pytest.mark.asyncio
async def test_refresh_auth_token_uses_fetch_access_token(
    fetch_access_token: type[FetchAccessTokenClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Refresh through Carrier's mutation and store the rotated token state.

    Args:
        fetch_access_token: GraphQL client double for the refresh mutation.
        caplog: Pytest log capture fixture.
    """
    caplog.set_level("DEBUG", logger="carrier_api.api_connection_graphql")
    fetch_access_token.result = _fetch_result()
    connection = _refresh_connection()

    await connection.refresh_auth_token()

    assert fetch_access_token.calls == [
        {
            "operation_name": "fetchAccessToken",
            "variables": {"input": {"username": "user@example.com", "refreshToken": "old-refresh"}},
        }
    ]
    assert connection.token_type == "Bearer"
    assert connection.access_token == "new-access"
    assert connection.refresh_token == "new-refresh"
    assert connection.expires_at > datetime.now(UTC)
    assert "refresh token rotated" in caplog.text
    assert "new-refresh" not in caplog.text
    assert "new-access" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_token", ["old-refresh", None])
async def test_refresh_auth_token_keeps_unrotated_refresh_token(
    fetch_access_token: type[FetchAccessTokenClient],
    caplog: pytest.LogCaptureFixture,
    refresh_token: str | None,
) -> None:
    """Keep the stored refresh token when the provider does not rotate it.

    Args:
        fetch_access_token: GraphQL client double for the refresh mutation.
        caplog: Pytest log capture fixture.
        refresh_token: Refresh token returned by the mutation.
    """
    caplog.set_level("DEBUG", logger="carrier_api.api_connection_graphql")
    fetch_access_token.result = _fetch_result(refresh_token=refresh_token)
    connection = _refresh_connection()

    await connection.refresh_auth_token()

    assert connection.refresh_token == "old-refresh"
    assert connection.access_token == "new-access"
    assert "refresh token unchanged" in caplog.text


@pytest.mark.asyncio
async def test_refresh_auth_token_treats_unsuccessful_result_as_auth_error(
    fetch_access_token: type[FetchAccessTokenClient],
) -> None:
    """Raise auth errors when Carrier reports the refresh as unsuccessful.

    Args:
        fetch_access_token: GraphQL client double for the refresh mutation.
    """
    rejection = {
        "success": False,
        "errorMessage": "AADSTS9002313: Invalid request.",
        "data": None,
    }
    fetch_access_token.result = {"fetchAccessToken": rejection}
    connection = _refresh_connection()

    with pytest.raises(errors.CarrierApiAuthError) as error:
        await connection.refresh_auth_token()

    assert error.value.payload == rejection
    assert connection.refresh_token == "old-refresh"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_message",
    [
        "API call exceeded rate limit due to too many requests.",
        "Too Many Requests",
    ],
)
async def test_refresh_auth_token_treats_rate_limit_as_transient(
    fetch_access_token: type[FetchAccessTokenClient],
    error_message: str,
) -> None:
    """Raise a transient refresh error when Carrier reports rate limiting.

    A rate-limited refresh must not look like a rejected refresh token, or
    ``check_auth_expiration`` drops the token and retries a password login
    inside the same rate-limit window.

    Args:
        fetch_access_token: GraphQL client double for the refresh mutation.
        error_message: Rate-limit message reported by Carrier.
    """
    rejection = {"success": False, "errorMessage": error_message, "data": None}
    fetch_access_token.result = {"fetchAccessToken": rejection}
    connection = _refresh_connection()

    with pytest.raises(errors.CarrierApiRateLimitError) as error:
        await connection.refresh_auth_token()

    assert isinstance(error.value, errors.CarrierApiTokenRefreshError)
    assert not isinstance(error.value, errors.CarrierApiAuthError)
    assert error.value.payload == rejection
    assert connection.refresh_token == "old-refresh"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("refresh_error", "expected"),
    [
        (TransportQueryError("refresh failed"), errors.CarrierApiTokenRefreshError),
        (ClientConnectionError("connection failed"), errors.CarrierApiTokenRefreshError),
        (TimeoutError("timed out"), errors.CarrierApiTokenRefreshError),
        (OSError("socket failed"), errors.CarrierApiTokenRefreshError),
        (TransportServerError("server error", 500), errors.CarrierApiTokenRefreshError),
        (TransportServerError("unauthorized", 401), errors.CarrierApiAuthError),
    ],
)
async def test_refresh_auth_token_normalizes_request_failures(
    fetch_access_token: type[FetchAccessTokenClient],
    refresh_error: BaseException,
    expected: type[errors.CarrierApiError],
) -> None:
    """Map refresh request failures to Carrier errors.

    Args:
        fetch_access_token: GraphQL client double for the refresh mutation.
        refresh_error: Error raised by the GraphQL client.
        expected: Carrier error expected from the refresh.
    """
    fetch_access_token.error = refresh_error
    connection = _refresh_connection()

    with pytest.raises(expected) as error:
        await connection.refresh_auth_token()

    assert type(error.value) is expected
    assert error.value.__cause__ is refresh_error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [
        None,
        {},
        {"fetchAccessToken": None},
        {"fetchAccessToken": {"success": True, "errorMessage": None, "data": None}},
        {"fetchAccessToken": {"success": True, "data": {}}},
        {"fetchAccessToken": {"success": True, "data": {"token_type": "Bearer"}}},
    ],
)
async def test_refresh_auth_token_rejects_malformed_results(
    fetch_access_token: type[FetchAccessTokenClient],
    result: object,
) -> None:
    """Raise token refresh errors for malformed mutation results.

    Args:
        fetch_access_token: GraphQL client double for the refresh mutation.
        result: Malformed GraphQL result.
    """
    fetch_access_token.result = result
    connection = _refresh_connection()

    with pytest.raises(errors.CarrierApiTokenRefreshError):
        await connection.refresh_auth_token()

    assert connection.refresh_token == "old-refresh"
    assert connection.access_token is None


@pytest.mark.asyncio
async def test_check_auth_expiration_logs_in_then_refreshes_when_expired(
    connection: SpyConnection,
) -> None:
    """Log in when missing a refresh token and refresh expired tokens.

    Args:
        connection: Spy connection under test.
    """
    await connection.check_auth_expiration()
    connection.expires_at = datetime.now(UTC) - timedelta(seconds=1)

    await connection.check_auth_expiration()

    assert connection.login_count == 1
    assert connection.refresh_count == 1


class RefreshSpyConnection(ApiConnectionGraphql):
    """Connection double whose token refresh outcome is configurable."""

    def __init__(self, refresh_error: BaseException | None = None) -> None:
        """Initialize an expired connection with a stored refresh token.

        Args:
            refresh_error: Optional error raised by every token refresh.
        """
        super().__init__(
            username="user@example.com",
            password="password",
            client_session=cast("ClientSession", FakeSession()),
        )
        self.refresh_error = refresh_error
        self.login_error: BaseException | None = None
        self.refresh_token = "stored-refresh"
        self.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        self.login_count = 0
        self.refreshed_tokens: list[str | None] = []

    async def login(self) -> None:
        """Record login calls and seed fresh token state.

        Raises:
            BaseException: When ``login_error`` is configured.
        """
        self.login_count += 1
        if self.login_error is not None:
            raise self.login_error
        self.refresh_token = "login-refresh"
        self.expires_at = datetime.now(UTC) + timedelta(hours=1)

    async def refresh_auth_token(self) -> None:
        """Record the refresh token used and rotate it like Okta.

        Raises:
            BaseException: When ``refresh_error`` is configured.
        """
        self.refreshed_tokens.append(self.refresh_token)
        await asyncio.sleep(0)
        if self.refresh_error is not None:
            raise self.refresh_error
        self.refresh_token = f"rotated-{len(self.refreshed_tokens)}"
        self.expires_at = datetime.now(UTC) + timedelta(hours=1)


@pytest.mark.asyncio
async def test_check_auth_expiration_logs_in_when_refresh_is_rejected() -> None:
    """Fall back to one password login when Carrier rejects the refresh token."""
    connection = RefreshSpyConnection(errors.CarrierApiAuthError("rejected"))

    await connection.check_auth_expiration()

    assert connection.refreshed_tokens == ["stored-refresh"]
    assert connection.login_count == 1
    assert connection.refresh_token == "login-refresh"
    assert connection.expires_at > datetime.now(UTC)


@pytest.mark.asyncio
async def test_check_auth_expiration_raises_when_fallback_login_is_rejected() -> None:
    """Surface auth errors when the fallback password login is also rejected."""
    connection = RefreshSpyConnection(errors.CarrierApiAuthError("rejected"))
    login_error = errors.CarrierApiAuthError("bad password")
    connection.login_error = login_error

    with pytest.raises(errors.CarrierApiAuthError) as error:
        await connection.check_auth_expiration()

    assert error.value is login_error
    assert connection.refresh_token == "stored-refresh"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "login_error",
    [
        errors.CarrierApiAuthError("Carrier assistedLogin failed: Login Failed."),
        errors.CarrierApiRateLimitError("Carrier login was rate limited"),
        errors.CarrierApiConnectionError("Carrier authentication connection failed"),
    ],
)
async def test_check_auth_expiration_retries_refresh_token_after_failed_fallback_login(
    login_error: BaseException,
) -> None:
    """Try the refresh token again once a failed fallback login clears up.

    Carrier has refused a valid refresh token and the correct password in the
    same moment. Dropping the refresh token then left only the password, so
    keep it and refresh with it on the next check.

    Args:
        login_error: Error the fallback password login raises.
    """
    connection = RefreshSpyConnection(errors.CarrierApiAuthError("rejected"))
    connection.login_error = login_error

    with pytest.raises(type(login_error)):
        await connection.check_auth_expiration()

    connection.refresh_error = None
    connection.login_error = None
    await connection.check_auth_expiration()

    assert connection.refreshed_tokens == ["stored-refresh", "stored-refresh"]
    assert connection.login_count == 1
    assert connection.refresh_token == "rotated-2"


@pytest.mark.asyncio
async def test_check_auth_expiration_keeps_token_on_transient_refresh_failure() -> None:
    """Do not log in again when token refresh fails for transient reasons."""
    connection = RefreshSpyConnection(errors.CarrierApiTokenRefreshError("network"))

    with pytest.raises(errors.CarrierApiTokenRefreshError):
        await connection.check_auth_expiration()

    assert connection.login_count == 0
    assert connection.refresh_token == "stored-refresh"


@pytest.mark.asyncio
async def test_check_auth_expiration_serializes_concurrent_refreshes() -> None:
    """Send a single-use refresh token only once when callers race after expiry."""
    connection = RefreshSpyConnection()

    await asyncio.gather(
        connection.check_auth_expiration(),
        connection.check_auth_expiration(),
        connection.check_auth_expiration(),
    )

    assert connection.refreshed_tokens == ["stored-refresh"]
    assert connection.refresh_token == "rotated-1"


@pytest.mark.asyncio
async def test_login_wraps_graphql_query_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Raise Carrier GraphQL errors instead of raw GraphQL query exceptions.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client.
    """
    transport_error = TransportQueryError("invalid credentials")

    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client", graphql_client_double(error=transport_error)
    )
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )

    with pytest.raises(errors.CarrierApiGraphqlError) as error:
        await connection.login()

    assert error.value.__cause__ is transport_error
    assert isinstance(error.value, errors.CarrierApiError)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "transport_error",
    [
        ClientConnectionError("connection failed"),
        TimeoutError("connection timed out"),
        OSError("socket failed"),
    ],
)
async def test_login_wraps_connection_errors(
    monkeypatch: pytest.MonkeyPatch,
    transport_error: ClientError | TimeoutError | OSError,
) -> None:
    """Raise Carrier connection errors instead of raw login transport exceptions.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client.
        transport_error: Network or transport exception raised by the fake client.
    """
    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client", graphql_client_double(error=transport_error)
    )
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )

    with pytest.raises(errors.CarrierApiConnectionError) as error:
        await connection.login()

    assert error.value.__cause__ is transport_error


@pytest.mark.asyncio
async def test_authed_query_wraps_graphql_query_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Raise Carrier API errors instead of raw GraphQL transport exceptions.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client.
    """
    transport_error = TransportQueryError("query failed")

    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client", graphql_client_double(error=transport_error)
    )
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )
    connection.refresh_token = "refresh"
    connection.token_type = "Bearer"
    connection.access_token = "access"
    connection.expires_at = datetime.now(UTC) + timedelta(hours=1)

    with pytest.raises(errors.CarrierApiGraphqlError) as error:
        await connection.authed_query(
            operation_name="getUser",
            query=cast("GraphQLRequest", object()),
            variable_values={},
        )

    assert error.value.__cause__ is transport_error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "transport_error",
    [
        TransportServerError("server unavailable", code=503),
        ClientConnectionError("connection failed"),
        TimeoutError("connection timed out"),
        OSError("socket failed"),
    ],
)
async def test_authed_query_wraps_connection_errors(
    monkeypatch: pytest.MonkeyPatch,
    transport_error: Exception | TimeoutError | OSError,
) -> None:
    """Raise Carrier connection errors instead of raw network exceptions.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client.
        transport_error: Network or transport exception raised by the fake client.
    """
    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client", graphql_client_double(error=transport_error)
    )
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )
    connection.refresh_token = "refresh"
    connection.token_type = "Bearer"
    connection.access_token = "access"
    connection.expires_at = datetime.now(UTC) + timedelta(hours=1)

    with pytest.raises(errors.CarrierApiConnectionError) as error:
        await connection.authed_query(
            operation_name="getUser",
            query=cast("GraphQLRequest", object()),
            variable_values={},
        )

    assert error.value.__cause__ is transport_error


class SequencedGraphQLClient:
    """GraphQL client double that replays queued results or errors in order."""

    outcomes: ClassVar[list[dict[str, Any] | BaseException]] = []
    authorizations: ClassVar[list[str | None]] = []

    def __init__(self, *, transport: Any, **_kwargs: Any) -> None:
        """Capture the Authorization header sent with the request.

        Args:
            transport: gql transport for the request.
            _kwargs: Other gql client keyword arguments.
        """
        headers = getattr(transport, "headers", None) or {}
        SequencedGraphQLClient.authorizations.append(headers.get("Authorization"))

    async def __aenter__(self) -> Self:
        """Enter the fake session context.

        Returns:
            The fake GraphQL session.
        """
        return self

    async def __aexit__(self, *args: object) -> None:
        """Exit the fake session context.

        Args:
            args: Context manager exception details.
        """

    async def execute(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Return or raise the next queued outcome.

        Args:
            args: Positional execute arguments.
            kwargs: Keyword execute arguments.

        Returns:
            The next queued GraphQL result.

        Raises:
            BaseException: When the next queued outcome is an error.
        """
        outcome = SequencedGraphQLClient.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class TokenRotatingConnection(ApiConnectionGraphql):
    """Connection whose refresh issues a new access token without the network."""

    def __init__(self) -> None:
        """Initialize a connection holding a still-valid access token."""
        super().__init__(
            username="user@example.com",
            password="password",
            client_session=cast("ClientSession", FakeSession()),
        )
        self.refresh_token = "refresh"
        self.token_type = "Bearer"
        self.access_token = "access-1"
        self.expires_at = datetime.now(UTC) + timedelta(hours=1)
        self.refresh_count = 0

    async def refresh_auth_token(self) -> None:
        """Issue the next access token and extend its expiry."""
        self.refresh_count += 1
        self.access_token = f"access-{self.refresh_count + 1}"
        self.expires_at = datetime.now(UTC) + timedelta(hours=1)


@pytest.fixture
def sequenced_client(monkeypatch: pytest.MonkeyPatch) -> type[SequencedGraphQLClient]:
    """Install a GraphQL client double with an empty outcome queue.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client.

    Returns:
        The client double class whose ``outcomes`` the test fills.
    """
    SequencedGraphQLClient.outcomes = []
    SequencedGraphQLClient.authorizations = []
    monkeypatch.setattr("carrier_api.api_connection_graphql.Client", SequencedGraphQLClient)
    return SequencedGraphQLClient


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_authed_query_maps_auth_transport_errors_to_auth_error(
    sequenced_client: type[SequencedGraphQLClient],
    status: int,
) -> None:
    """Raise auth errors when Carrier still rejects the request after a refresh.

    Args:
        sequenced_client: GraphQL client double with queued outcomes.
        status: HTTP status raised by the fake GraphQL transport.
    """
    first_error = TransportServerError("unauthorized", code=status)
    transport_error = TransportServerError("unauthorized", code=status)
    sequenced_client.outcomes = [first_error, transport_error]
    connection = TokenRotatingConnection()

    with pytest.raises(errors.CarrierApiAuthError) as error:
        await connection.authed_query(
            operation_name="getUser",
            query=cast("GraphQLRequest", object()),
            variable_values={},
        )

    assert error.value.__cause__ is transport_error
    assert connection.refresh_count == 1
    assert sequenced_client.authorizations == ["Bearer access-1", "Bearer access-2"]


@pytest.mark.asyncio
async def test_authed_query_refreshes_and_retries_once_after_auth_rejection(
    sequenced_client: type[SequencedGraphQLClient],
) -> None:
    """Refresh a rejected token and retry the operation with the new one.

    Args:
        sequenced_client: GraphQL client double with queued outcomes.
    """
    sequenced_client.outcomes = [
        TransportServerError("unauthorized", code=401),
        {"user": {"username": "user@example.com"}},
    ]
    connection = TokenRotatingConnection()

    result = await connection.authed_query(
        operation_name="getUser",
        query=cast("GraphQLRequest", object()),
        variable_values={},
    )

    assert result == {"user": {"username": "user@example.com"}}
    assert connection.refresh_count == 1
    assert sequenced_client.authorizations == ["Bearer access-1", "Bearer access-2"]


@pytest.mark.asyncio
async def test_authed_query_does_not_retry_non_auth_errors(
    sequenced_client: type[SequencedGraphQLClient],
) -> None:
    """Leave connection failures to the caller without refreshing or retrying.

    Args:
        sequenced_client: GraphQL client double with queued outcomes.
    """
    sequenced_client.outcomes = [TransportServerError("unavailable", code=503)]
    connection = TokenRotatingConnection()

    with pytest.raises(errors.CarrierApiConnectionError):
        await connection.authed_query(
            operation_name="getUser",
            query=cast("GraphQLRequest", object()),
            variable_values={},
        )

    assert connection.refresh_count == 0
    assert len(sequenced_client.authorizations) == 1


@pytest.mark.asyncio
async def test_expire_access_token_keeps_a_token_replaced_concurrently() -> None:
    """Do not expire a token another caller already refreshed."""
    connection = TokenRotatingConnection()
    expires_at = connection.expires_at

    await connection._expire_access_token("stale-token")

    assert connection.expires_at == expires_at


@pytest.mark.asyncio
async def test_check_auth_expiration_refreshes_shortly_before_expiry() -> None:
    """Refresh a token that is about to expire, not only one that already has."""
    connection = TokenRotatingConnection()
    connection.expires_at = datetime.now(UTC) + timedelta(seconds=TOKEN_REFRESH_MARGIN_SECONDS / 2)

    await connection.check_auth_expiration()

    assert connection.refresh_count == 1


@pytest.mark.asyncio
async def test_check_auth_expiration_keeps_token_outside_refresh_margin() -> None:
    """Keep a token that is valid beyond the refresh margin."""
    connection = TokenRotatingConnection()
    connection.expires_at = datetime.now(UTC) + timedelta(seconds=TOKEN_REFRESH_MARGIN_SECONDS * 2)

    await connection.check_auth_expiration()

    assert connection.refresh_count == 0


@pytest.mark.asyncio
async def test_query_helpers_send_expected_operation_and_variables(
    connection: SpyConnection,
) -> None:
    """Build GraphQL query operations with the expected variable values.

    Args:
        connection: Spy connection under test.
    """
    assert await connection.get_user_info() == {
        "operation": "getUser",
        "variables": {"userName": "user@example.com"},
    }
    assert await connection.get_systems() == {
        "operation": "getInfinitySystems",
        "variables": {"userName": "user@example.com"},
    }
    assert await connection.get_energy("SERIAL") == {
        "operation": "getInfinityEnergy",
        "variables": {"serial": "SERIAL"},
    }

    assert connection.authed_calls == [
        ("getUser", {"userName": "user@example.com"}),
        ("getInfinitySystems", {"userName": "user@example.com"}),
        ("getInfinityEnergy", {"serial": "SERIAL"}),
    ]


@pytest.fixture(scope="module")
def carrier_schema() -> GraphQLSchema:
    """Build the captured Carrier GraphQL schema from ``schema.graphql``.

    Returns:
        The client schema built from the stored introspection result.
    """
    introspection = json.loads((Path(__file__).parent.parent / "schema.graphql").read_text())
    return build_client_schema(introspection)


async def _capture_read_query(
    monkeypatch: pytest.MonkeyPatch, method_name: str, *args: str
) -> GraphQLRequest:
    """Call a read method and return the GraphQL request it would send.

    Args:
        monkeypatch: Pytest fixture used to capture the outgoing request.
        method_name: Connection method that sends the query.
        *args: Positional arguments for the method.

    Returns:
        The single request the method built.
    """
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )
    captured: list[GraphQLRequest] = []

    async def capture_query(
        operation_name: str, query: GraphQLRequest, variable_values: dict[str, Any]
    ) -> dict[str, Any]:
        """Record the request instead of sending it.

        Args:
            operation_name: GraphQL operation name.
            query: Parsed GraphQL request.
            variable_values: GraphQL variables.

        Returns:
            An empty response.
        """
        captured.append(query)
        return {}

    monkeypatch.setattr(connection, "authed_query", capture_query)
    await getattr(connection, method_name)(*args)

    assert len(captured) == 1
    return captured[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method_name", "args"),
    [
        ("get_user_info", ()),
        ("get_systems", ()),
        ("get_energy", ("SERIAL",)),
    ],
)
async def test_read_queries_validate_against_captured_schema(
    monkeypatch: pytest.MonkeyPatch,
    carrier_schema: GraphQLSchema,
    method_name: str,
    args: tuple[str, ...],
) -> None:
    """Validate each read query against the captured Carrier schema.

    Catches misspelled or removed fields before Carrier rejects the query at runtime.

    Args:
        monkeypatch: Pytest fixture used to capture the outgoing request.
        carrier_schema: Captured Carrier GraphQL schema.
        method_name: Connection method that sends the query.
        args: Positional arguments for the method.
    """
    request = await _capture_read_query(monkeypatch, method_name, *args)

    assert validate(carrier_schema, request.document) == []
    if method_name == "get_systems":
        query_text = print_ast(request.document)
        for field in ("ventlvl", "cfgvent", "venthtg", "ventspdhtg", "ventclg", "ventspdclg"):
            assert field in query_text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method_name", "transport_error"),
    [
        ("get_user_info", TimeoutError("get user timed out")),
        ("get_user_info", OSError("get user socket failed")),
        ("load_data", TimeoutError("load data timed out")),
        ("load_data", OSError("load data socket failed")),
    ],
)
async def test_public_query_helpers_preserve_connection_error_normalization(
    monkeypatch: pytest.MonkeyPatch,
    method_name: str,
    transport_error: TimeoutError | OSError,
) -> None:
    """Keep public query helpers from leaking raw network exceptions.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client.
        method_name: Public helper method called by API consumers.
        transport_error: Network exception raised by the fake client.
    """
    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client", graphql_client_double(error=transport_error)
    )
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )
    connection.refresh_token = "refresh"
    connection.token_type = "Bearer"
    connection.access_token = "access"
    connection.expires_at = datetime.now(UTC) + timedelta(hours=1)

    with pytest.raises(errors.CarrierApiConnectionError) as error:
        await getattr(connection, method_name)()

    assert error.value.__cause__ is transport_error


@pytest.mark.asyncio
async def test_load_data_builds_systems_from_query_payloads(
    system_response: dict[str, Any],
    energy_response: dict[str, Any],
) -> None:
    """Build system aggregates from stored GraphQL fixture payloads.

    Args:
        system_response: Parsed systems fixture.
        energy_response: Parsed energy fixture.
    """

    class FixtureConnection(SpyConnection):
        """Connection that returns fixture-backed system and energy payloads."""

        async def get_systems(self) -> dict[str, Any]:
            """Return fixture system data.

            Returns:
                Stored GraphQL systems fixture.
            """
            return system_response

        async def get_energy(self, system_serial: str) -> dict[str, Any]:
            """Return fixture energy data for a system.

            Args:
                system_serial: Serial requested by ``load_data``.

            Returns:
                Stored GraphQL energy fixture.
            """
            assert system_serial == "SERIALXXX"
            return energy_response

    systems = await FixtureConnection().load_data()

    assert len(systems) == 1
    assert isinstance(systems[0], System)
    assert systems[0].profile.serial == "SERIALXXX"
    assert systems[0].energy.current_year_measurements() is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method_name", "args", "expected"),
    [
        (
            "set_config_mode",
            ("SERIAL", SystemModes.HEAT),
            {"input": {"serial": "SERIAL", "mode": "heat"}},
        ),
        (
            "set_config_heat_humidity",
            ("SERIAL", 0),
            {"input": {"serial": "SERIAL", "humidityHome": {"humidifier": "off"}}},
        ),
        (
            "set_config_heat_humidity",
            ("SERIAL", 35),
            {"input": {"serial": "SERIAL", "humidityHome": {"humidifier": "on", "rhtg": 7.0}}},
        ),
        (
            "set_heat_source",
            ("SERIAL", HeatSourceTypes.SYSTEM),
            {"input": {"serial": "SERIAL", "heatsource": "system"}},
        ),
    ],
)
async def test_system_config_mutations_build_expected_variables(
    connection: SpyConnection,
    method_name: str,
    args: tuple[Any, ...],
    expected: dict[str, Any],
) -> None:
    """Build expected system-level config mutation variables.

    Args:
        connection: Spy connection under test.
        method_name: Name of the mutation helper to call.
        args: Arguments passed to the helper.
        expected: Expected mutation variables.
    """
    method = getattr(connection, method_name)

    assert await method(*args) == {"ok": True, "variables": expected}
    assert connection.config_updates[-1] == expected


@pytest.mark.asyncio
async def test_set_humidifier_builds_combined_home_humidity_payload(
    connection: SpyConnection,
) -> None:
    """Build combined humidifier, over-cooling, cooling, and heating settings.

    Args:
        connection: Spy connection under test.
    """
    await connection.set_humidifier(
        system_serial="SERIAL",
        over_cooling=True,
        cooling_percent=40,
        heating_percent=25,
    )
    await connection.set_humidifier(system_serial="SERIAL", humidifier_on=False)

    assert connection.config_updates == [
        {
            "input": {
                "serial": "SERIAL",
                "humidityHome": {
                    "humid": "manual",
                    "humidifier": "on",
                    "rclgovercool": "on",
                    "rclg": 8.0,
                    "rhtg": 5.0,
                },
            }
        },
        {
            "input": {
                "serial": "SERIAL",
                "humidityHome": {
                    "humid": "off",
                    "humidifier": "off",
                },
            }
        },
    ]


@pytest.mark.asyncio
async def test_zone_mutations_build_expected_variables(connection: SpyConnection) -> None:
    """Build expected zone activity and zone config mutation variables.

    Args:
        connection: Spy connection under test.
    """
    await connection.update_fan("SERIAL", "1", ActivityTypes.HOME, FanModes.HIGH)
    await connection.set_config_hold("SERIAL", "1", ActivityTypes.MANUAL, "23:00")
    await connection.resume_schedule("SERIAL", "1")
    await connection.set_config_manual_activity("SERIAL", "1", "70", "76", FanModes.LOW)
    await connection.set_config_manual_activity("SERIAL", "1", "68", "74")

    assert connection.zone_activity_updates == [
        {
            "input": {
                "serial": "SERIAL",
                "zoneId": "1",
                "activityType": "home",
                "fan": "high",
            }
        },
        {
            "input": {
                "serial": "SERIAL",
                "zoneId": "1",
                "activityType": "manual",
                "clsp": "76",
                "htsp": "70",
                "fan": "low",
            }
        },
        {
            "input": {
                "serial": "SERIAL",
                "zoneId": "1",
                "activityType": "manual",
                "clsp": "74",
                "htsp": "68",
            }
        },
    ]
    assert connection.zone_config_updates == [
        {
            "input": {
                "serial": "SERIAL",
                "zoneId": "1",
                "hold": "on",
                "holdActivity": "manual",
                "otmr": "23:00",
            }
        },
        {
            "input": {
                "serial": "SERIAL",
                "zoneId": "1",
                "hold": "off",
                "holdActivity": None,
                "otmr": None,
            }
        },
    ]


@pytest.mark.asyncio
async def test_update_methods_send_reconcile_when_websocket_exists() -> None:
    """Send reconcile after low-level mutation helpers when websocket is available."""

    class ReconcileWebsocket:
        """Fake websocket that records reconcile requests."""

        def __init__(self) -> None:
            """Initialize call count."""
            self.calls = 0

        async def send_reconcile(self) -> None:
            """Record a reconcile request."""
            self.calls += 1

    class MutatingConnection(ApiConnectionGraphql):
        """Connection with authed queries stubbed for mutation helper tests."""

        async def authed_query(
            self,
            operation_name: str,
            query: GraphQLRequest,
            variable_values: dict[str, Any],
        ) -> dict[str, Any]:
            """Return captured mutation metadata.

            Args:
                operation_name: GraphQL operation name.
                query: Parsed GraphQL request.
                variable_values: GraphQL variables.

            Returns:
                Mutation metadata.
            """
            assert query is not None
            return {"operation": operation_name, "variables": variable_values}

    websocket = ReconcileWebsocket()
    connection = MutatingConnection(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )
    connection.api_websocket = websocket  # type: ignore[assignment]
    config_variables: dict[str, Any] = {"input": {"serial": "SERIAL"}}
    zone_activity_variables: dict[str, Any] = {"input": {"serial": "SERIAL"}}
    zone_config_variables: dict[str, Any] = {"input": {"serial": "SERIAL"}}
    program_day_variables: dict[str, Any] = {"input": {"serial": "SERIAL"}}

    assert await connection._update_infinity_config(config_variables) == {
        "operation": "updateInfinityConfig",
        "variables": config_variables,
    }
    assert await connection._update_infinity_zone_activity(zone_activity_variables) == {
        "operation": "updateInfinityZoneActivity",
        "variables": zone_activity_variables,
    }
    assert await connection._update_infinity_zone_config(zone_config_variables) == {
        "operation": "updateInfinityZoneConfig",
        "variables": zone_config_variables,
    }
    assert await connection._update_infinity_program_day(program_day_variables) == {
        "operation": "updateInfinityProgramDay",
        "variables": program_day_variables,
    }
    assert websocket.calls == 4


@pytest.mark.asyncio
async def test_get_entry_level_systems_sends_username(connection: SpyConnection) -> None:
    """Query entry-level systems by account username."""
    await connection.get_entry_level_systems()
    assert connection.authed_calls[-1] == (
        "getEntryLevelSystems",
        {"username": connection.username},
    )


@pytest.mark.asyncio
async def test_update_entry_level_zone_builds_input(connection: SpyConnection) -> None:
    """Send only provided fields, pairing cool and heat set points."""
    await connection.update_entry_level_zone(
        "SERIALXXX",
        0,
        mode="cool",
        cool_set_point=74,
        heat_set_point=62,
    )
    operation, variables = connection.authed_calls[-1]
    assert operation == "updateEntryLevelZone"
    assert variables == {
        "input": {
            "serial": "SERIALXXX",
            "index": 0,
            "mode": "cool",
            "clsp": {"current": 74},
            "htsp": {"current": 62},
        }
    }


@pytest.mark.asyncio
async def test_hold_entry_level_zone_disables_schedule(connection: SpyConnection) -> None:
    """Holding a zone disables its schedule and applies the set point."""
    await connection.hold_entry_level_zone("SERIALXXX", cool_set_point=74)
    _, variables = connection.authed_calls[-1]
    assert variables["input"]["schedule_enabled"] is False
    assert variables["input"]["clsp"] == {"current": 74}


@pytest.mark.asyncio
async def test_resume_entry_level_schedule_enables_schedule(connection: SpyConnection) -> None:
    """Resuming a zone re-enables its schedule."""
    await connection.resume_entry_level_schedule("SERIALXXX")
    _, variables = connection.authed_calls[-1]
    assert variables["input"] == {
        "serial": "SERIALXXX",
        "index": 0,
        "schedule_enabled": True,
    }


@pytest.mark.asyncio
async def test_load_entry_level_data_parses_systems(
    connection: SpyConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Build EntryLevelSystem models from the query response."""

    async def fake_get_entry_level_systems() -> dict[str, Any]:
        return {
            "entryLevelSystems": [{"serial": "SERIALXXX", "zones": [{"index": 0, "mode": "cool"}]}]
        }

    monkeypatch.setattr(connection, "get_entry_level_systems", fake_get_entry_level_systems)
    systems = await connection.load_entry_level_data()
    assert len(systems) == 1
    assert systems[0].serial == "SERIALXXX"
    assert systems[0].zones[0].mode == "cool"


PROGRAM_DAY_PERIODS: list[dict[str, str]] = [
    {"id": "1", "activity": "wake", "time": "06:00", "enabled": "on"},
    {"id": "2", "activity": "away", "time": "08:00", "enabled": "on"},
    {"id": "3", "activity": "home", "time": "18:00", "enabled": "on"},
    {"id": "4", "activity": "sleep", "time": "22:00", "enabled": "on"},
    {"id": "5", "activity": "home", "time": "00:00", "enabled": "off"},
]


@pytest.mark.asyncio
async def test_set_program_day_sends_the_day_with_its_etag(connection: SpyConnection) -> None:
    """Send every period of the day unchanged with the caller's etag.

    Args:
        connection: Spy connection under test.
    """
    await connection.set_program_day(
        system_serial="SERIAL",
        zone_id="1",
        day_id="3",
        periods=PROGRAM_DAY_PERIODS,
        etag="ETAG",
    )

    assert connection.authed_calls == [
        (
            "updateInfinityProgramDay",
            {
                "input": {
                    "serial": "SERIAL",
                    "etag": "ETAG",
                    "zoneId": "1",
                    "dayId": "3",
                    "period": PROGRAM_DAY_PERIODS,
                }
            },
        )
    ]


@pytest.mark.asyncio
async def test_set_program_day_omits_optional_period_fields(connection: SpyConnection) -> None:
    """Send only the period fields the caller supplied.

    Args:
        connection: Spy connection under test.
    """
    await connection.set_program_day("SERIAL", "1", "0", [{"id": "1", "activity": "home"}], "E")

    assert connection.authed_calls[0][1]["input"]["period"] == [{"id": "1", "activity": "home"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "period",
    [
        {"activity": "home", "time": "06:00"},
        {"id": "1", "time": "06:00"},
        {"id": "1", "activity": "nap", "time": "06:00"},
        {"id": "1", "activity": "home", "colour": "blue"},
    ],
)
async def test_set_program_day_rejects_invalid_periods(
    connection: SpyConnection, period: dict[str, str]
) -> None:
    """Reject periods the Carrier schema would refuse before sending anything.

    Args:
        connection: Spy connection under test.
        period: Invalid period payload.
    """
    with pytest.raises(ValueError):
        await connection.set_program_day("SERIAL", "1", "0", [period], "ETAG")

    assert connection.authed_calls == []


@pytest.mark.asyncio
async def test_set_program_day_surfaces_a_stale_etag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Raise a Carrier GraphQL error when the server refuses the day.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client.
    """
    transport_error = TransportQueryError("etag mismatch")
    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client", graphql_client_double(error=transport_error)
    )
    connection = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )
    connection.refresh_token = "refresh"
    connection.token_type = "Bearer"
    connection.access_token = "access"
    connection.expires_at = datetime.now(UTC) + timedelta(hours=1)

    with pytest.raises(errors.CarrierApiGraphqlError) as error:
        await connection.set_program_day("SERIAL", "1", "0", PROGRAM_DAY_PERIODS, "STALE")

    assert error.value.__cause__ is transport_error


@pytest.mark.asyncio
async def test_graphql_transport_shares_the_session_connection_pool() -> None:
    """Build GraphQL transports on the session's connector without letting gql close it."""
    session = ClientSession()
    try:
        connection = ApiConnectionGraphql(
            username="user@example.com", password="password", client_session=session
        )

        transport = connection._graphql_transport(
            "https://example.invalid/graphql", headers={"Authorization": "Bearer token"}
        )

        assert transport.client_session_args == {
            "connector": session.connector,
            "connector_owner": False,
        }
        assert transport.headers == {"Authorization": "Bearer token"}
        await transport.connect()
        assert transport.session is not None
        assert transport.session.connector is session.connector
        await transport.close()
        assert session.connector is not None
        assert not session.connector.closed
        assert not session.closed
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_graphql_transport_close_closes_its_request_session() -> None:
    """Close gql's per-request session when the transport closes, but not the shared pool.

    gql skips ``session.close()`` when ``connector_owner`` is False. Left open, each
    request session is garbage-collected unclosed and aiohttp reports "Unclosed client
    session" through the event loop's exception handler.
    """
    session = ClientSession()
    try:
        connection = ApiConnectionGraphql(
            username="user@example.com", password="password", client_session=session
        )
        transport = connection._graphql_transport("https://example.invalid/graphql")

        await transport.connect()
        request_session = transport.session
        assert request_session is not None
        await transport.close()

        assert request_session.closed
        assert transport.session is None
        assert session.connector is not None
        assert not session.connector.closed
        assert not session.closed
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_graphql_transport_close_without_a_shared_connector() -> None:
    """Close the transport's own session when there is no connector to share."""
    closed_session = ClientSession()
    await closed_session.close()
    connection = ApiConnectionGraphql(
        username="user@example.com", password="password", client_session=closed_session
    )
    transport = connection._graphql_transport("https://example.invalid/graphql")

    await transport.connect()
    request_session = transport.session
    assert request_session is not None
    await transport.close()

    assert request_session.closed
    assert transport.session is None


@pytest.mark.asyncio
async def test_graphql_transport_falls_back_without_an_open_connector() -> None:
    """Let gql open its own session when the connection's session has no open connector."""
    duck_typed = ApiConnectionGraphql(
        username="user@example.com",
        password="password",
        client_session=cast("ClientSession", FakeSession()),
    )
    assert duck_typed._graphql_transport(GRAPHQL_NO_AUTH_URL).client_session_args is None

    closed_session = ClientSession()
    await closed_session.close()
    closed = ApiConnectionGraphql(
        username="user@example.com", password="password", client_session=closed_session
    )
    assert closed._graphql_transport(GRAPHQL_NO_AUTH_URL).client_session_args is None


@pytest.mark.asyncio
async def test_every_graphql_request_uses_the_shared_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Build login, token refresh and authenticated query transports through one helper.

    Args:
        monkeypatch: Pytest helper for replacing the GraphQL client and transport helper.
    """
    built: list[str] = []
    original = ApiConnectionGraphql._graphql_transport

    def recording_transport(
        self: ApiConnectionGraphql, url: str, headers: dict[str, str] | None = None
    ) -> Any:
        """Record the endpoint and delegate to the real helper.

        Args:
            self: Connection building the transport.
            url: GraphQL endpoint URL.
            headers: Optional HTTP headers.

        Returns:
            The transport built by the real helper.
        """
        built.append(url)
        return original(self, url, headers)

    monkeypatch.setattr(ApiConnectionGraphql, "_graphql_transport", recording_transport)
    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client",
        graphql_client_double(error=ClientConnectionError("offline")),
    )
    connection = _refresh_connection()

    with pytest.raises(errors.CarrierApiConnectionError):
        await connection.login()
    with pytest.raises(errors.CarrierApiTokenRefreshError):
        await connection.refresh_auth_token()

    monkeypatch.setattr("carrier_api.api_connection_graphql.Client", FakeGraphQLClient)
    connection.token_type = "Bearer"
    connection.access_token = "token"
    connection.expires_at = datetime.now(UTC) + timedelta(hours=1)
    await connection.authed_query("getUser", gql("query getUser { user { username } }"), {})

    assert built == [
        GRAPHQL_NO_AUTH_URL,
        GRAPHQL_NO_AUTH_URL,
        "https://dataservice.infinity.iot.carrier.com/graphql",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "expected"),
    [(True, "on"), (False, "off")],
)
async def test_set_system_vacation_sends_only_system_flag(
    connection: SpyConnection, enabled: bool, expected: str
) -> None:
    """System Vacation toggles use the public API and preserve dates/setpoints."""
    response = await connection.set_system_vacation("ABC123", enabled)

    assert connection.config_updates == [{"input": {"serial": "ABC123", "vacat": expected}}]
    assert response == {
        "ok": True,
        "variables": {"input": {"serial": "ABC123", "vacat": expected}},
    }


def _selected_fields(selection_set: SelectionSetNode | None, path: tuple[str, ...]) -> set[str]:
    """Return the field names selected at a path in a GraphQL selection set.

    Args:
        selection_set: Selection set to start from.
        path: Field names to descend through, outermost first.

    Returns:
        The names of the fields selected at the end of the path, empty when the
        path is not selected.
    """
    for name in path:
        if selection_set is None:
            return set()
        selection_set = next(
            (
                selection.selection_set
                for selection in selection_set.selections
                if isinstance(selection, FieldNode) and selection.name.value == name
            ),
            None,
        )
    if selection_set is None:
        return set()
    return {
        selection.name.value
        for selection in selection_set.selections
        if isinstance(selection, FieldNode)
    }


@pytest.mark.asyncio
async def test_systems_query_requests_unit_readings_and_damper_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Request the readings the models parse, so they have values after a refresh.

    Without them the outdoor unit readings, the furnace inducer speed (and so
    the burner state, dahlb/ha_carrier#551) and zone damper positions stay empty
    until a websocket message supplies them.

    Args:
        monkeypatch: Pytest fixture used to capture the outgoing request.
    """
    request = await _capture_read_query(monkeypatch, "get_systems")

    (operation,) = request.document.definitions
    assert isinstance(operation, OperationDefinitionNode)
    status_path = ("infinitySystems", "status")
    assert {
        "opmode",
        "oducoiltmp",
        "linevolt",
        "comprpm",
        "suctpress",
        "sucttemp",
        "suctsupheat",
        "dischargetmp",
        "exvpos",
        "blwrpm",
        "statpress",
    } <= _selected_fields(operation.selection_set, (*status_path, "odu"))
    assert "inducerrpm" in _selected_fields(operation.selection_set, (*status_path, "idu"))
    assert "damperposition" in _selected_fields(operation.selection_set, (*status_path, "zones"))
    # Carrier rejects the whole query when it includes config.staticPressure.
    assert "staticPressure" not in _selected_fields(
        operation.selection_set, ("infinitySystems", "config")
    )


@pytest.mark.asyncio
async def test_systems_query_requests_zone_occupancy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Request zone occupancy, so a full refresh does not discard it.

    Args:
        monkeypatch: Pytest fixture used to capture the outgoing request.
    """
    request = await _capture_read_query(monkeypatch, "get_systems")

    (operation,) = request.document.definitions
    assert isinstance(operation, OperationDefinitionNode)
    assert "occupancy" in _selected_fields(
        operation.selection_set, ("infinitySystems", "status", "zones")
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("speeds", "expected"),
    [
        ({"heating_speed": VentilationSpeeds.LOW}, {"ventspdhtg": "low"}),
        ({"cooling_speed": VentilationSpeeds.HIGH}, {"ventspdclg": "high"}),
        (
            {"heating_speed": VentilationSpeeds.HIGH, "cooling_speed": VentilationSpeeds.LOW},
            {"ventspdhtg": "high", "ventspdclg": "low"},
        ),
        ({"heating_speed": VentilationSpeeds.MEDIUM}, {"ventspdhtg": "med"}),
        ({"cooling_speed": VentilationSpeeds.LOW_25}, {"ventspdclg": "low25"}),
    ],
)
async def test_set_ventilation_sends_only_the_given_speeds(
    connection: SpyConnection, speeds: dict[str, VentilationSpeeds], expected: dict[str, str]
) -> None:
    """Send only the given Home-profile speeds, so the other speed and humidifier stay as they are.

    Args:
        connection: Spy connection under test.
        speeds: Keyword arguments passed to ``set_ventilation``.
        expected: The ``humidityHome`` fields the request should carry.
    """
    result = await connection.set_ventilation("SERIAL", **speeds)

    expected_variables = {"input": {"serial": "SERIAL", "humidityHome": expected}}
    assert result == {"ok": True, "variables": expected_variables}
    assert connection.config_updates == [expected_variables]


@pytest.mark.asyncio
async def test_set_ventilation_speeds_are_keyword_only(connection: SpyConnection) -> None:
    """Refuse positional speeds, which would make heating and cooling easy to swap.

    Args:
        connection: Spy connection under test.
    """
    set_ventilation: Any = connection.set_ventilation

    with pytest.raises(TypeError):
        await set_ventilation("SERIAL", VentilationSpeeds.HIGH)

    assert connection.config_updates == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("speeds", "error"),
    [
        ({}, ValueError),
        ({"heating_speed": "low"}, TypeError),
        ({"cooling_speed": HeatSourceTypes.SYSTEM}, TypeError),
        ({"heating_speed": VentilationSpeeds.LOW, "cooling_speed": "medium"}, TypeError),
    ],
)
async def test_set_ventilation_rejects_missing_or_invalid_speeds(
    connection: SpyConnection, speeds: dict[str, Any], error: type[Exception]
) -> None:
    """Send nothing when no speed is given or a speed isn't a ``VentilationSpeeds`` member.

    Args:
        connection: Spy connection under test.
        speeds: Keyword arguments passed to ``set_ventilation``.
        error: Exception expected: ``ValueError`` without a speed, ``TypeError``
            for a value that isn't a ``VentilationSpeeds`` member.
    """
    with pytest.raises(error):
        await connection.set_ventilation("SERIAL", **speeds)

    assert connection.config_updates == []


@pytest.mark.asyncio
async def test_set_ventilation_variables_match_the_captured_schema(
    connection: SpyConnection, carrier_schema: GraphQLSchema
) -> None:
    """Send variables the captured schema accepts for the ``updateInfinityConfig`` mutation.

    Args:
        connection: Spy connection under test.
        carrier_schema: Captured Carrier GraphQL schema.
    """
    await connection.set_ventilation(
        "SERIAL", heating_speed=VentilationSpeeds.HIGH, cooling_speed=VentilationSpeeds.LOW
    )
    operation = UPDATE_INFINITY_CONFIG_MUTATION.document.definitions[0]
    assert isinstance(operation, OperationDefinitionNode)

    result = get_variable_values(
        carrier_schema, operation.variable_definitions or (), connection.config_updates[-1]
    )

    assert not isinstance(result, list), [error.message for error in result]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["assistedLogin", "fetchAccessToken"])
@pytest.mark.filterwarnings(
    "ignore:Using variable_values and operation_name:DeprecationWarning:gql.client"
)
async def test_graphql_transport_debug_logs_hide_the_password_and_tokens(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """Run the real gql transport with fake HTTP replies and a concurrent client."""
    logger = logging.getLogger("gql.transport.aiohttp")
    caplog.set_level(logging.DEBUG, logger=logger.name)
    original_filters = logger.filters.copy()
    started = asyncio.Event()
    resume = asyncio.Event()

    @asynccontextmanager
    async def post(_session: ClientSession, url: str, **kwargs: Any) -> AsyncIterator[AsyncMock]:
        """Pause Carrier's request while another client uses the same transport logger."""
        if url == GRAPHQL_NO_AUTH_URL:
            started.set()
            await resume.wait()
            result = {operation: _fetch_result()["fetchAccessToken"]}
        else:
            result = {"access_token": "other-client-marker"}
        response = AsyncMock()
        response.json.return_value = {"data": result}
        response.text.return_value = json.dumps(response.json.return_value)
        yield response

    monkeypatch.setattr(ClientSession, "post", post)
    connection = _refresh_connection()
    connection.password = 'test"escaped\\value'
    auth = connection.login if operation == "assistedLogin" else connection.refresh_auth_token
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(auth())
        await started.wait()
        async with Client(transport=AIOHTTPTransport(url="https://other.invalid")) as other:
            await other.execute(gql("query Other { access_token }"))
        resume.set()

    assert logger.filters == original_filters
    assert connection.access_token == "new-access"
    assert "other-client-marker" in caplog.text
    assert "user@example.com" in caplog.text
    assert '"scope": "login"' in caplog.text
    assert caplog.text.count("**REDACTED**") == 3
    for marker in ("escaped", "old-refresh", "new-access", "new-refresh"):
        assert marker not in caplog.text


@pytest.mark.asyncio
async def test_cancelled_login_removes_transport_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave the shared logger unchanged when login is cancelled during execution."""
    logger = logging.getLogger("gql.transport.aiohttp")
    original_filters = logger.filters.copy()
    monkeypatch.setattr(
        "carrier_api.api_connection_graphql.Client",
        graphql_client_double(error=asyncio.CancelledError()),
    )

    with pytest.raises(asyncio.CancelledError):
        await _refresh_connection().login()

    assert logger.filters == original_filters


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [ClientConnectionError("closed"), BrokenPipeError()])
async def test_successful_mutation_survives_reconcile_disconnect(
    failure: Exception,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return the accepted write if the follow-up websocket request fails.

    Args:
        failure: Simulated transport error when sending the reconcile request.
        monkeypatch: Replace the network calls.
    """
    connection = ApiConnectionGraphql("fixture", "fixture", cast("ClientSession", FakeSession()))
    result = {"updateInfinityConfig": {"success": True}}
    query = AsyncMock(return_value=result)
    monkeypatch.setattr(connection, "authed_query", query)
    websocket = AsyncMock()
    websocket.send_reconcile.side_effect = failure
    connection.api_websocket = websocket

    assert await connection.set_config_mode("SERIAL", SystemModes.HEAT) == result
    query.assert_awaited_once()
    websocket.send_reconcile.assert_awaited_once()


@pytest.mark.asyncio
async def test_reconcile_cancellation_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave task cancellation visible to the caller.

    Args:
        monkeypatch: Replace the network calls.
    """
    connection = ApiConnectionGraphql("fixture", "fixture", cast("ClientSession", FakeSession()))
    monkeypatch.setattr(connection, "authed_query", AsyncMock(return_value={}))
    websocket = AsyncMock()
    websocket.send_reconcile.side_effect = asyncio.CancelledError()
    connection.api_websocket = websocket

    with pytest.raises(asyncio.CancelledError):
        await connection.set_config_mode("SERIAL", SystemModes.HEAT)
