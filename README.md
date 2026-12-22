[![GitHub Release][releases-shield]][releases]
[![GitHub Activity][commits-shield]][commits]
[![Coverage][coverage-shield]][coverage]
[![License][license-shield]](LICENSE)

![Project Maintenance][maintenance-shield]
[![BuyMeCoffee][buymecoffeebadge]][buymecoffee]

[![PyPI][pypi-logo]][pypi]

# carrier_api

Async Python client for Carrier Infinity and Bryant Evolution HVAC systems.

This package wraps the Carrier Infinity GraphQL API, exposes typed model objects for system profile, status, configuration, and energy data, and includes helper methods for common thermostat updates. It is intended for integrations and local automation code that need a lightweight API client rather than a full application.

The client is unofficial and depends on Carrier's private web and mobile API behavior. Carrier can change that API without notice.

## Requirements

- Python 3.14 or newer
- A Carrier or Bryant account that works in the official app
- Network access to Carrier's cloud API

## Installation

Install the published package in a virtual environment:

```bash
python3.14 -m venv .venv
.venv/bin/python -m pip install carrier_api
```

## Live Smoke Test

The live smoke test connects to a real Carrier account, prints loaded system state, starts websocket listeners, and sends one sample manual activity update to the first available zone.

```bash
scripts/live_smoke_test
```

Use it only when you want to exercise the live Carrier API. It can change thermostat settings.

To run non-interactively, put credentials in a local `env` file and pass it with `--credentials-file`. Supported keys are `CARRIER_USERNAME`/`CARRIER_PASSWORD`.

```bash
scripts/live_smoke_test --credentials-file scripts/carrier_api.env --output-file /private/tmp/carrier_api.txt --schema-output-file /private/tmp/carrier_api_schema.json --read-only
```

Use `--output-file` when you want a full transcript for later API debugging or fixture updates. Use `--schema-output-file` to also capture the authenticated GraphQL introspection schema without temporarily editing the client. Use `--read-only` to skip the sample thermostat mutation while still loading systems, capturing schema, and listening for websocket messages.

## Basic Usage

```python
import asyncio

from carrier_api import ApiConnectionGraphql


async def main() -> None:
    api = ApiConnectionGraphql(
        username="your-account@example.com",
        password="your-password",
    )
    try:
        systems = await api.load_data()
        for system in systems:
            print(system.profile.name)
            print(system.status.mode)
            print(system.as_dict())
    finally:
        await api.cleanup()


asyncio.run(main())
```

`load_data()` authenticates when needed and returns a list of `System` objects. Each `System` includes:

- `profile`: system identity and location metadata
- `status`: current mode, temperature, humidity, zone, and equipment state
- `config`: configured zones, activities, schedules, and holds
- `energy`: reported energy usage data

Model objects provide `as_dict()` for structured serialization. Their string and repr forms are intended for readable debugging output.

`System` also exposes HVAC capability helpers:

- `supports_heat()`
- `supports_cool()`
- `supports_fan()`
- `supported_hvac_capabilities()`

These helpers prefer Carrier's energy configuration flags, then use known equipment hints from Carrier's indoor and outdoor unit types to supplement.

For zone-level profile resolution, call `ConfigZone.current_status_activity(status_zone)` with matching zones from the same system. This uses Carrier's reported current activity type from live status data. Use `ConfigZone.current_scheduled_activity()` when you want the activity implied by schedule and hold configuration instead.

Deprecated compatibility aliases:

- `StatusZone.current_activity` is an alias for `StatusZone.current_status_activity_type`. It returns Carrier's live status-derived activity type/name.
- `ConfigZone.current_activity()` is an alias for `ConfigZone.current_scheduled_activity()`. It returns the schedule/configuration-derived activity.

To get both activity sources together, use `ConfigZone.as_dict(status_zone)["current_activity"]` or `System.as_dict()["config"]["zones"][...]["current_activity"]`. That object has `from_schedule` and `from_status` keys. `System.as_dict()` performs the status/config pairing for the aggregate system.

`System.as_dict()` includes `supported_hvac_capabilities` and passes status-zone context into config serialization so each zone dictionary includes `current_activity.from_schedule` and `current_activity.from_status`.

### Reusing an aiohttp session

Pass `client_session` to share an existing `aiohttp.ClientSession`, for example Home Assistant's shared session:

```python
api = ApiConnectionGraphql(
    username="your-account@example.com",
    password="your-password",
    client_session=session,
)
```

The websocket connects through that session, and GraphQL requests share its connection pool: gql builds each request's session on the shared connector without taking ownership of it. `cleanup()` stops the websocket tasks but leaves a session you passed in open, so the owner of that session closes it. A session the connection created itself is closed by `cleanup()`.

## Updating Thermostat Settings

Mutation helpers send Carrier configuration updates and then request websocket reconciliation when a websocket manager is available.

```python
import asyncio

from carrier_api import ActivityTypes, ApiConnectionGraphql, FanModes, SystemModes


async def main() -> None:
    api = ApiConnectionGraphql(
        username="your-account@example.com",
        password="your-password",
    )
    try:
        systems = await api.load_data()
        system = systems[0]
        zone = system.config.zones[0]

        await api.set_config_mode(system.profile.serial, SystemModes.AUTO)
        await api.update_fan(
            system_serial=system.profile.serial,
            zone_id=zone.api_id,
            activity_type=ActivityTypes.HOME,
            fan_mode=FanModes.LOW,
        )
        await api.set_config_manual_activity(
            system_serial=system.profile.serial,
            zone_id=zone.api_id,
            heat_set_point="68",
            cool_set_point="74",
            fan_mode=FanModes.LOW,
        )
    finally:
        await api.cleanup()


asyncio.run(main())
```

Available update helpers include:

- `set_config_mode(...)`
- `set_config_heat_humidity(...)`
- `set_heat_source(...)`
- `set_humidifier(...)`
- `set_ventilation(...)`
- `update_fan(...)`
- `set_config_hold(...)`
- `resume_schedule(...)`
- `set_config_manual_activity(...)`
- `set_program_day(...)`

`set_program_day(...)` replaces one day of a zone's program (`updateInfinityProgramDay`). Send every period of the day, enabled or not, with the `etag` the systems query returns (`load_data()` now reads the program's and each day's `etag`). It has not yet been verified against a live system.

`set_ventilation(...)` sets the Home profile's ventilator (ERV/HRV) speed while heating and/or while cooling (`heating_speed=` / `cooling_speed=`, each a `VentilationSpeeds` member); a speed left out stays as it is. The current settings are `system.config.home_ventilation`. Carrier doesn't send a websocket configuration message after this change, so update your copy (or reload) rather than wait for one.

The value's meaning depends on the profile's fresh air mode (`home_ventilation.heating` / `.cooling`: `auto`, `manual` or `off`). In `auto` it is the maximum fresh air (`LOW`, `MEDIUM`, `HIGH`); in `manual` it is a fixed setting (`HIGH`, `MEDIUM`, or low speed for 100/75/50/25 % of each hour: `LOW_100` ... `LOW_25`). `set_ventilation` doesn't change the mode. A mode written with a raw `updateInfinityConfig` reaches the thermostat, with one exception seen so far: the thermostat ignores an `auto` to `manual` write while the profile's value is `low`, which exists only in `auto` (Carrier accepts the write and reports `manual`, but the thermostat stays in `auto`). Writing a value that also exists in `manual` (`high` or `med`) first and the mode after it works, but not within the same second: two writes sent back to back can overwrite each other at Carrier, so read the first one back before sending the second. On the one thermostat tested (in winter; system mode heat, auto or cool), a cooling value written on its own while cooling was in `auto` never reached the thermostat, although Carrier accepted and reported it, also when a heating value in the same write did. In `manual` a cooling value on its own applied, and so did a cooling mode change and a cooling value sent together with one. A value changed at the thermostat reaches the API only together with a mode change.

These methods can change real HVAC settings. Validate the selected system, zone, mode, and set points before calling them from automation.

## Realtime Updates

`ApiWebsocket` manages Carrier realtime messages. `WebsocketDataUpdater` can merge incoming websocket messages into the `System` objects returned by `load_data()`.

```python
import asyncio

from carrier_api import ApiConnectionGraphql, WebsocketDataUpdater


async def main() -> None:
    api = ApiConnectionGraphql(
        username="your-account@example.com",
        password="your-password",
    )
    try:
        systems = await api.load_data()
        updater = WebsocketDataUpdater(systems)

        if api.api_websocket is None:
            raise RuntimeError("websocket manager was not initialized")

        api.api_websocket.callback_add(updater.message_handler)
        await api.api_websocket.create_task_listener()
    finally:
        await api.cleanup()


asyncio.run(main())
```

Callbacks receive the raw websocket message text. Register `WebsocketDataUpdater.message_handler` first when later callbacks need to read the updated in-memory system state.

If a callback raises `ValueError`, `KeyError`, `TypeError`, `IndexError` or `AttributeError` for a message, the error is logged and the message is dropped; the connection stays open and later callbacks still run. `WebsocketDataUpdater` skips messages for devices and zones that `load_data()` did not return.

When the connection drops, the listener reconnects with exponential backoff and jitter, starting at 1 second and capped at 5 minutes. A connection that stays up for a minute resets the delay. Call `api.api_websocket.stop()`, or `api.cleanup()`, to cancel the listener and heartbeat tasks and close the websocket.

## Authentication

The access token is refreshed 60 seconds before it expires. If Carrier rejects a request with HTTP 401 or 403, the token is refreshed and the request is retried once before `CarrierApiAuthError` is raised. If the refresh token itself is rejected, the connection logs in again with the stored password. If Carrier rate limits the refresh, `CarrierApiRateLimitError` (a subclass of `CarrierApiTokenRefreshError`) is raised and the refresh token is kept, so the next call retries the refresh instead of logging in.

## Development

Clone this repository and install the development environment:

```bash
git clone https://github.com/dahlb/carrier_api.git
cd carrier_api
scripts/setup
```

Use the repository scripts so commands run through the local `.venv`.

```bash
scripts/setup
scripts/test
scripts/lint
```

The underlying commands are:

```bash
./.venv/bin/pytest
./.venv/bin/prek run --all-files
./.venv/bin/mypy
```

`mypy` runs in strict mode (`strict = true` in `pyproject.toml`) over `src/carrier_api` and `tests`. The Lint workflow runs the same check on every push and pull request.

Add or update deterministic pytest coverage for behavior changes. Fixture data for GraphQL and websocket responses lives under `tests/graphql` and `tests/messages`.

## Updating the Captured Schema

To refresh captured GraphQL schema data, run the live smoke test with `--schema-output-file`:

```bash
scripts/live_smoke_test --credentials-file scripts/carrier_api.env --schema-output-file /private/tmp/carrier_api_schema.json --read-only
```

The command authenticates with Carrier, runs the GraphQL introspection query, and writes the schema JSON to the path you provide. Add `--output-file /private/tmp/carrier_api.txt` when you also want the full live smoke-test transcript.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for contribution guidance. Please open bugs and feature requests in the
[issue tracker](https://github.com/dahlb/carrier_api/issues).

[carrier_api]: https://github.com/dahlb/carrier_api
[commits-shield]: https://img.shields.io/github/commit-activity/y/dahlb/carrier_api.svg?style=for-the-badge
[commits]: https://github.com/dahlb/carrier_api/commits/main
[license-shield]: https://img.shields.io/github/license/dahlb/carrier_api.svg?style=for-the-badge
[maintenance-shield]: https://img.shields.io/badge/maintainer-Bren%20Dahl%20%40dahlb-blue.svg?style=for-the-badge
[pypi-logo]: https://img.shields.io/badge/PyPI-3775A9?logo=pypi&logoColor=fff&style=for-the-badge
[pypi]: https://pypi.org/project/carrier_api/
[coverage]: https://htmlpreview.github.io/?https://github.com/dahlb/carrier_api/blob/python-coverage-comment-action-data/htmlcov/index.html
[coverage-shield]: https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fdahlb%2Fcarrier_api%2Fpython-coverage-comment-action-data%2Fendpoint.json&style=for-the-badge
[releases-shield]: https://img.shields.io/github/release/dahlb/carrier_api.svg?style=for-the-badge
[releases]: https://github.com/dahlb/carrier_api/releases
[buymecoffee]: https://www.buymeacoffee.com/dahlb
[buymecoffeebadge]: https://img.shields.io/badge/buy%20me%20a%20coffee-donate-yellow.svg?style=for-the-badge
