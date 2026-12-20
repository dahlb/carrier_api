"""Tests for merging Carrier websocket updates into loaded system models."""

from copy import deepcopy
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from carrier_api import (
    ActivityTypes,
    Config,
    Energy,
    FanModes,
    Profile,
    Status,
    System,
    WebsocketDataUpdater,
    api_websocket_data_updater,
)
from carrier_api.api_websocket_data_updater import (
    diagnostic_status_values,
    find_by_id,
    unwrap_envelope,
    unwrap_unit_values,
)

FIXTURE_ROOT = Path(__file__).parent


@pytest.fixture
def system_response() -> dict[str, Any]:
    """Load the GraphQL systems fixture.

    Returns:
        The parsed systems response fixture.
    """
    response = json.loads((FIXTURE_ROOT / "graphql/systems.json").read_text())
    if not isinstance(response, dict):
        raise TypeError("systems fixture must contain a JSON object")
    return response


@pytest.fixture
def energy_response() -> dict[str, Any]:
    """Load the GraphQL energy fixture.

    Returns:
        The parsed energy response fixture.
    """
    response = json.loads((FIXTURE_ROOT / "graphql/energy.json").read_text())
    if not isinstance(response, dict):
        raise TypeError("energy fixture must contain a JSON object")
    return response


@pytest.fixture
def systems(system_response: dict[str, Any], energy_response: dict[str, Any]) -> list[System]:
    """Build Carrier systems from stored API fixtures.

    Args:
        system_response: The parsed systems response fixture.
        energy_response: The parsed energy response fixture.

    Returns:
        Carrier systems built from the fixture responses.
    """
    prepared_systems: list[System] = []
    for single_system_response in system_response["infinitySystems"]:
        profile = Profile(raw=single_system_response["profile"])
        status = Status(raw=single_system_response["status"])
        config = Config(raw=single_system_response["config"])
        energy = Energy(raw=energy_response["infinityEnergy"])
        prepared_systems.append(
            System(profile=profile, status=status, config=config, energy=energy)
        )
    return prepared_systems


@pytest.fixture
def data_updater(systems: list[System]) -> WebsocketDataUpdater:
    """Build a websocket data updater for the prepared systems.

    Args:
        systems: Carrier systems built from fixture responses.

    Returns:
        A websocket data updater using the prepared systems.
    """
    return WebsocketDataUpdater(systems)


@pytest.fixture
def carrier_system(systems: list[System]) -> System:
    """Return the primary Carrier system under test.

    Args:
        systems: Carrier systems built from fixture responses.

    Returns:
        The first Carrier system from the fixtures.
    """
    return systems[0]


@pytest.fixture
def websocket_message_str(request: pytest.FixtureRequest) -> str:
    """Load a websocket message fixture selected by the test.

    Args:
        request: The pytest fixture request containing the message path parameter.

    Returns:
        The raw websocket message fixture contents.
    """
    message_path = request.param
    if not isinstance(message_path, str):
        raise TypeError("websocket message fixture parameter must be a string")
    return (FIXTURE_ROOT / message_path).read_text()


def test_find_by_id_error_message_omits_collection() -> None:
    """Raise a concise formatted error when no collection item matches."""
    collection = [{"id": "1", "name": "Zone 1"}]

    with pytest.raises(ValueError) as error:
        find_by_id(collection, "2")

    assert str(error.value) == "id: 2 not found in collection"
    assert error.value.args == ("id: 2 not found in collection",)


def test_carrier_system_error_message_is_formatted(
    data_updater: WebsocketDataUpdater,
) -> None:
    """Raise a formatted error when no loaded system matches a serial number.

    Args:
        data_updater: A websocket data updater built from fixture systems.
    """
    with pytest.raises(ValueError) as error:
        data_updater.carrier_system(serial_id="missing-serial")

    assert str(error.value) == "No carrier_system found for serial missing-serial"
    assert error.value.args == ("No carrier_system found for serial missing-serial",)


@pytest.mark.asyncio
@pytest.mark.parametrize("websocket_message_str", ["messages/status_idu_cfm.json"], indirect=True)
async def test_status_idu_cfm_setup(
    system_response: dict[str, Any],
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Verify the base fixture state used before applying an IDU CFM message.

    Args:
        system_response: Parsed GraphQL system fixture.
        carrier_system: Prepared system model built from the fixture.
        websocket_message_str: Raw IDU CFM websocket message fixture.
    """
    assert carrier_system.status.raw == system_response["infinitySystems"][0]["status"]
    assert websocket_message_str


@pytest.mark.asyncio
@pytest.mark.parametrize("websocket_message_str", ["messages/status_idu_cfm.json"], indirect=True)
async def test_status_idu_cfm_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply an IDU CFM status message and rebuild the status model.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw IDU CFM websocket message fixture.
    """
    assert carrier_system.status.airflow_cfm == 1239
    await data_updater.message_handler(websocket_message_str)
    assert carrier_system.status.airflow_cfm == 525
    assert Status(raw=carrier_system.status.raw).airflow_cfm == 525


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str", ["messages/status_odu_opmode.json"], indirect=True
)
async def test_status_odu_opmode_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply an ODU operating mode status message without losing status state.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw ODU operating mode websocket message fixture.
    """
    assert carrier_system.status.mode == "heat"
    await data_updater.message_handler(websocket_message_str)
    assert carrier_system.status.mode == "heat"
    assert Status(raw=carrier_system.status.raw).mode == "heat"


@pytest.mark.asyncio
@pytest.mark.parametrize("websocket_message_str", ["messages/status_zone_rh.json"], indirect=True)
async def test_status_zone_rh_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply a zone humidity status message to the matching zone.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw zone humidity websocket message fixture.
    """
    assert carrier_system.status.zones[0].humidity == 32
    await data_updater.message_handler(websocket_message_str)
    assert carrier_system.status.zones[0].humidity == 34
    assert Status(raw=carrier_system.status.raw).zones[0].humidity == 34


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str", ["messages/status_zone_conditioning.json"], indirect=True
)
async def test_status_zone_conditioning_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply a zone conditioning status message and preserve parseability.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw zone conditioning websocket message fixture.
    """
    assert carrier_system.status.zones[0].conditioning == "active_heat"
    await data_updater.message_handler(websocket_message_str)
    assert carrier_system.status.zones[0].conditioning == "idle"
    assert Status(raw=carrier_system.status.raw).zones[0].conditioning == "idle"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str", ["messages/status_zone_activity.json"], indirect=True
)
async def test_status_zone_activity_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply a zone activity status message with set point changes.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw zone activity websocket message fixture.
    """
    assert carrier_system.status.zones[0].current_status_activity_type == ActivityTypes.WAKE
    assert carrier_system.status.zones[0].heat_set_point == 74
    assert carrier_system.status.zones[0].cool_set_point == 78
    await data_updater.message_handler(websocket_message_str)
    # Read the zone again so mypy does not keep the narrowed pre-update type.
    updated_zone = carrier_system.status.zones[0]
    assert updated_zone.current_status_activity_type == ActivityTypes.HOME
    assert carrier_system.status.zones[0].heat_set_point == 77
    assert carrier_system.status.zones[0].cool_set_point == 79
    reprocessed_status = Status(raw=carrier_system.status.raw)
    assert reprocessed_status.zones[0].current_status_activity_type == ActivityTypes.HOME
    assert reprocessed_status.zones[0].heat_set_point == 77
    assert reprocessed_status.zones[0].cool_set_point == 79


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str", ["messages/status_zone_activity_only.json"], indirect=True
)
async def test_status_zone_activity_only_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply a zone activity-only message while preserving unrelated fan state.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw activity-only websocket message fixture.
    """
    assert carrier_system.status.zones[0].current_status_activity_type == ActivityTypes.WAKE
    assert carrier_system.status.zones[0].fan == FanModes.MED
    await data_updater.message_handler(websocket_message_str)
    # Read the zone again so mypy does not keep the narrowed pre-update type.
    updated_zone = carrier_system.status.zones[0]
    assert updated_zone.current_status_activity_type == ActivityTypes.SLEEP
    assert carrier_system.status.zones[0].fan == FanModes.MED
    reprocessed_status = Status(raw=carrier_system.status.raw)
    assert reprocessed_status.zones[0].current_status_activity_type == ActivityTypes.SLEEP
    assert carrier_system.status.zones[0].fan == FanModes.MED


@pytest.mark.asyncio
@pytest.mark.parametrize("websocket_message_str", ["messages/status_zone_hold.json"], indirect=True)
async def test_status_zone_hold_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply a zone hold status message that moves the zone to manual activity.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw zone hold websocket message fixture.
    """
    assert carrier_system.status.zones[0].current_status_activity_type == ActivityTypes.WAKE
    await data_updater.message_handler(websocket_message_str)
    # Read the zone again so mypy does not keep the narrowed pre-update type.
    updated_zone = carrier_system.status.zones[0]
    assert updated_zone.current_status_activity_type == ActivityTypes.MANUAL
    reprocessed_status = Status(raw=carrier_system.status.raw)
    assert reprocessed_status.zones[0].current_status_activity_type == ActivityTypes.MANUAL


@pytest.mark.asyncio
@pytest.mark.parametrize("websocket_message_str", ["messages/status_zone_htsp.json"], indirect=True)
async def test_status_zone_htsp_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply zone heat and cool set point changes from a status message.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw zone set point websocket message fixture.
    """
    assert carrier_system.status.zones[0].heat_set_point == 74
    assert carrier_system.status.zones[0].cool_set_point == 78
    await data_updater.message_handler(websocket_message_str)
    assert carrier_system.status.zones[0].heat_set_point == 72
    assert carrier_system.status.zones[0].cool_set_point == 85
    reprocessed_status = Status(raw=carrier_system.status.raw)
    assert reprocessed_status.zones[0].heat_set_point == 72
    assert reprocessed_status.zones[0].cool_set_point == 85


@pytest.mark.asyncio
@pytest.mark.parametrize("websocket_message_str", ["messages/config_zone_hold.json"], indirect=True)
async def test_config_zone_hold_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply a zone hold config message and rebuild the config model.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw zone hold config websocket message fixture.
    """
    assert carrier_system.config.zones[0].hold_activity is None
    await data_updater.message_handler(websocket_message_str)
    assert carrier_system.config.zones[0].hold_activity == ActivityTypes.MANUAL
    reprocessed_config = Config(raw=carrier_system.config.raw)
    assert reprocessed_config.zones[0].hold_activity == ActivityTypes.MANUAL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str", ["messages/config_zone_program.json"], indirect=True
)
async def test_config_zone_program_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply a zone program config message without corrupting schedule data.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw zone program config websocket message fixture.
    """
    await data_updater.message_handler(websocket_message_str)
    reprocessed_config = Config(raw=carrier_system.config.raw)
    assert carrier_system.config.zones[0].program_json == reprocessed_config.zones[0].program_json


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str", ["messages/heartbeat_with_no_device_id.json"], indirect=True
)
async def test_heartbeat_with_no_device_id_message_handler(
    data_updater: WebsocketDataUpdater,
    websocket_message_str: str,
) -> None:
    """Ignore a heartbeat message that does not identify a Carrier device.

    Args:
        data_updater: Websocket updater under test.
        websocket_message_str: Raw heartbeat websocket message fixture.
    """
    await data_updater.message_handler(websocket_message_str)


def test_unwrap_envelope_returns_flat_messages_unchanged() -> None:
    """Leave a message that is not wrapped in a payload envelope untouched."""
    message = {"deviceId": "SERIALXXX", "messageType": "InfinityStatus", "oat": 79}

    assert unwrap_envelope(message) == message


def test_unwrap_envelope_carries_envelope_device_id_into_the_body() -> None:
    """Supply the envelope device id when the wrapped body omits its own."""
    message = {
        "deviceId": "SERIALXXX",
        "payload": {"name": "diagnostic-device-info", "value": {}},
    }

    assert unwrap_envelope(message) == {
        "deviceId": "SERIALXXX",
        "name": "diagnostic-device-info",
        "value": {},
    }


def test_unwrap_envelope_prefers_the_device_id_inside_the_body() -> None:
    """Keep the wrapped body's own device id when it supplies one."""
    message = {
        "deviceId": "ENVELOPE",
        "payload": {"deviceId": "BODY", "messageType": "InfinityStatus"},
    }

    assert unwrap_envelope(message)["deviceId"] == "BODY"


def test_unwrap_envelope_ignores_a_non_object_payload() -> None:
    """Treat a message whose payload is not an object as already flat."""
    message = {"deviceId": "SERIALXXX", "payload": "not-an-object"}

    assert unwrap_envelope(message) == message


def test_diagnostic_status_values_maps_system_and_unit_sections() -> None:
    """Flatten the system section and keep the unit sections addressable."""
    value = {"system": {"oat": 79}, "idu": {"blwrpm": 540}, "odu": {"suctpress": 193}}

    assert diagnostic_status_values(value) == {
        "oat": 79,
        "idu": {"blwrpm": 540},
        "odu": {"suctpress": 193},
    }


def test_diagnostic_status_values_skips_unknown_sections() -> None:
    """Return an empty fragment when no recognized section is present."""
    assert diagnostic_status_values({"unexpected": {"oat": 79}}) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str",
    ["messages/status_wrapped_in_payload_envelope.json"],
    indirect=True,
)
async def test_status_wrapped_in_payload_envelope_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply a status message that arrives inside a payload envelope.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw enveloped status websocket message fixture.
    """
    assert carrier_system.status.outdoor_temperature == 30
    await data_updater.message_handler(websocket_message_str)
    assert carrier_system.status.outdoor_temperature == 79
    assert "payload" not in carrier_system.status.raw


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str", ["messages/diagnostic_device_info.json"], indirect=True
)
async def test_diagnostic_device_info_message_handler(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Merge diagnostic unit readings that the status payload does not carry.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw diagnostic-device-info websocket message fixture.
    """
    assert "suctpress" not in carrier_system.status.raw["odu"]
    await data_updater.message_handler(websocket_message_str)

    outdoor_unit_raw = carrier_system.status.raw["odu"]
    assert outdoor_unit_raw["suctpress"] == 193
    assert outdoor_unit_raw["dischargetmp"] == 140
    assert outdoor_unit_raw["linevolt"] == 246
    assert outdoor_unit_raw["oducoiltmp"] == 76
    assert outdoor_unit_raw["sucttemp"] == 78
    assert outdoor_unit_raw["suctsupheat"] == 4.65234375
    assert outdoor_unit_raw["comprpm"] == 0
    assert outdoor_unit_raw["type"] == "ac2stgeverest"
    assert carrier_system.status.outdoor_unit is not None
    assert carrier_system.status.outdoor_unit.compressor_rpm == 0
    assert carrier_system.status.outdoor_temperature == 79
    assert carrier_system.status.blower_rpm == 540


@pytest.mark.asyncio
async def test_diagnostic_device_info_without_a_value_object_is_ignored(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
) -> None:
    """Leave the status model untouched when the diagnostic value is missing.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
    """
    original_status_payload = carrier_system.status.as_dict()
    message = json.dumps({"deviceId": "SERIALXXX", "payload": {"name": "diagnostic-device-info"}})

    await data_updater.message_handler(message)

    assert carrier_system.status.as_dict() == original_status_payload


@pytest.mark.asyncio
async def test_unknown_wrapped_message_is_still_logged(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Report a wrapped message whose body is not a known type.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        caplog: Log capture fixture.
    """
    original_status_payload = carrier_system.status.as_dict()
    message = json.dumps({"deviceId": "SERIALXXX", "payload": {"messageType": "SomethingNew"}})

    await data_updater.message_handler(message)

    assert "Received unknown message" in caplog.text
    assert carrier_system.status.as_dict() == original_status_payload


@pytest.mark.asyncio
async def test_unknown_message_error_log_omits_payload(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Keep account details from an unknown message out of the error log.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        caplog: Log capture fixture.
    """
    caplog.set_level("DEBUG", logger="carrier_api.api_websocket_data_updater")
    original_status_payload = carrier_system.status.as_dict()
    message = json.dumps(
        {
            "deviceId": "SERIALXXX",
            "payload": {
                "username": "user@example.com",
                "serial": "SERIALXXX",
                "type": "SOMETHING_NEW",
                "source": "wall-control-event",
            },
        }
    )

    await data_updater.message_handler(message)

    errors = [record.getMessage() for record in caplog.records if record.levelname == "ERROR"]
    expected_error = (
        "Received unknown message: messageType=None name=None type=SOMETHING_NEW "
        "source=wall-control-event"
    )
    assert errors == [expected_error]
    debug_messages = [
        record.getMessage() for record in caplog.records if record.levelname == "DEBUG"
    ]
    assert any("user@example.com" in message for message in debug_messages)
    assert carrier_system.status.as_dict() == original_status_payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str",
    ["messages/notification_wrapped_in_payload_envelope.json"],
    indirect=True,
)
async def test_notification_message_is_logged_at_debug_and_skipped(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Recognise a wall control notification instead of reporting it as unknown.

    Notifications such as "Change humidifier pad" carry no system state, so
    they leave the system untouched and log only their title at debug level,
    without the account details in the raw message.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Raw app notification websocket message fixture.
        caplog: Log capture fixture.
    """
    caplog.set_level("DEBUG", logger="carrier_api.api_websocket_data_updater")
    original_status_payload = carrier_system.status.as_dict()
    original_config_payload = carrier_system.config.as_dict()

    await data_updater.message_handler(websocket_message_str)

    assert [record for record in caplog.records if record.levelname != "DEBUG"] == []
    expected_debug = (
        "Notification received from wall-control-event (severity=NON_CRITICAL): "
        "'Zone 1' System Settings Updated"
    )
    assert caplog.messages == [expected_debug]
    assert "user@example.com" not in caplog.text
    assert carrier_system.status.as_dict() == original_status_payload
    assert carrier_system.config.as_dict() == original_config_payload


def _reject_marker(monkeypatch: pytest.MonkeyPatch, model_name: str, marker: str) -> None:
    """Make the updater's ``Status`` or ``Config`` raise for a payload containing a marker.

    Args:
        monkeypatch: Pytest fixture used to replace the model in the updater module.
        model_name: ``"Status"`` or ``"Config"``.
        marker: Text whose presence in the raw payload makes the model raise.
    """
    real_model = getattr(api_websocket_data_updater, model_name)

    def build(raw: dict[str, Any]) -> Any:
        """Build the real model, or raise for a payload carrying the marker.

        Args:
            raw: Raw payload the updater passes to the model.

        Returns:
            The real model instance.

        Raises:
            ValueError: When the payload contains the marker.
        """
        if marker in json.dumps(raw):
            raise ValueError(f"{marker!r} cannot be parsed")
        return real_model(raw)

    monkeypatch.setattr(api_websocket_data_updater, model_name, build)


@pytest.mark.asyncio
async def test_status_message_that_fails_to_parse_leaves_status_untouched(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep a status message that cannot be parsed out of the stored raw status.

    A merged value that fails ``Status`` would otherwise stay in ``raw`` and
    fail every later status message too. ``Status`` is made to fail for the
    marker value, so the test does not depend on which field Carrier sends that
    the models cannot read.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        monkeypatch: Pytest fixture used to make ``Status`` reject the marker.
    """
    _reject_marker(monkeypatch, "Status", "turbo")
    zone_id = carrier_system.status.zones[0].api_id
    original_status_payload = carrier_system.status.as_dict()
    bad_message = json.dumps(
        {
            "messageType": "InfinityStatus",
            "deviceId": "SERIALXXX",
            "zones": [{"id": zone_id, "fan": "turbo"}],
        }
    )
    good_message = json.dumps(
        {
            "messageType": "InfinityStatus",
            "deviceId": "SERIALXXX",
            "zones": [{"id": zone_id, "zoneconditioning": "idle"}],
        }
    )

    with pytest.raises(ValueError, match="turbo"):
        await data_updater.message_handler(bad_message)

    assert carrier_system.status.as_dict() == original_status_payload
    assert "turbo" not in json.dumps(carrier_system.status.raw)

    await data_updater.message_handler(good_message)

    assert carrier_system.status.zones[0].conditioning == "idle"


@pytest.mark.asyncio
async def test_config_message_that_fails_to_parse_leaves_config_untouched(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep a config message that cannot be parsed out of the stored raw config.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        monkeypatch: Pytest fixture used to make ``Config`` reject the marker.
    """
    _reject_marker(monkeypatch, "Config", "bogus")
    zone = carrier_system.config.raw["zones"][0]
    activity_id = zone["activities"][0]["id"]
    original_config_payload = carrier_system.config.as_dict()
    bad_message = json.dumps(
        {
            "messageType": "InfinityConfig",
            "deviceId": "SERIALXXX",
            "zones": [{"id": zone["id"], "activities": [{"id": activity_id, "type": "bogus"}]}],
        }
    )

    with pytest.raises(ValueError, match="bogus"):
        await data_updater.message_handler(bad_message)

    assert carrier_system.config.as_dict() == original_config_payload
    assert "bogus" not in json.dumps(carrier_system.config.raw)


@pytest.mark.asyncio
async def test_config_message_updates_the_activity_of_the_same_type(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
) -> None:
    """Merge an activity update into the activity of its type, not the first of the zone.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
    """
    zone = carrier_system.config.raw["zones"][0]
    before = {activity["type"]: dict(activity) for activity in zone["activities"]}
    assert zone["activities"][0]["type"] != "home"
    message = json.dumps(
        {
            "messageType": "InfinityConfig",
            "deviceId": "SERIALXXX",
            "zones": [
                {
                    "id": zone["id"],
                    "activities": [{"id": zone["id"], "type": "home", "htsp": "61", "clsp": "79"}],
                }
            ],
        }
    )

    await data_updater.message_handler(message)

    after = {
        activity["type"]: activity
        for activity in carrier_system.config.raw["zones"][0]["activities"]
    }
    assert set(after) == set(before)
    assert after["home"]["htsp"] == "61"
    assert after["home"]["clsp"] == "79"
    for activity_type in set(before) - {"home"}:
        assert after[activity_type] == before[activity_type]


@pytest.mark.asyncio
async def test_config_message_updates_ventilation_settings(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
) -> None:
    """Merge a ventilator speed change into the Home profile without losing humidifier settings.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
    """
    humidifier_heat_target = carrier_system.config.humidifier_heat_target
    message = json.dumps(
        {
            "messageType": "InfinityConfig",
            "deviceId": "SERIALXXX",
            "humidityHome": {"venthtg": "auto", "ventspdhtg": "low"},
        }
    )

    await data_updater.message_handler(message)

    home_ventilation = carrier_system.config.home_ventilation
    assert home_ventilation is not None
    assert home_ventilation.heating == "auto"
    assert home_ventilation.heating_speed == "low"
    assert carrier_system.config.humidifier_heat_target == humidifier_heat_target


@pytest.mark.asyncio
async def test_status_message_updates_ventilator_level(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
) -> None:
    """Merge a ventilator maintenance level change into the status model.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
    """
    message = json.dumps({"messageType": "InfinityStatus", "deviceId": "SERIALXXX", "ventlvl": 93})

    await data_updater.message_handler(message)

    assert carrier_system.status.ventilator_level == 93


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str", ["messages/status_unknown_device.json"], indirect=True
)
async def test_message_for_unknown_device_is_skipped(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Skip a message for a device that is not loaded instead of raising.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that must stay unchanged.
        websocket_message_str: Status message for an unknown device.
    """
    original_status_payload = carrier_system.status.as_dict()

    await data_updater.message_handler(websocket_message_str)

    assert carrier_system.status.as_dict() == original_status_payload


def test_find_system_returns_none_for_unknown_serial(
    data_updater: WebsocketDataUpdater,
) -> None:
    """Return ``None`` rather than raising for an unknown serial.

    Args:
        data_updater: Websocket updater under test.
    """
    assert data_updater.find_system("missing-serial") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str", ["messages/status_unknown_zone.json"], indirect=True
)
async def test_status_message_skips_unknown_zones(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply known zones from a status message and skip unknown ones.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Status message with an unknown and a known zone.
    """
    zone_ids = [zone.api_id for zone in carrier_system.status.zones]

    await data_updater.message_handler(websocket_message_str)

    assert [zone.api_id for zone in carrier_system.status.zones] == zone_ids
    assert carrier_system.status.zones[0].humidity == 34


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "websocket_message_str", ["messages/config_unknown_zone.json"], indirect=True
)
async def test_config_message_skips_unknown_zones(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    websocket_message_str: str,
) -> None:
    """Apply known zones from a config message and skip unknown ones.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        websocket_message_str: Config message with an unknown and a known zone.
    """
    zone_ids = [zone.api_id for zone in carrier_system.config.zones]

    await data_updater.message_handler(websocket_message_str)

    assert [zone.api_id for zone in carrier_system.config.zones] == zone_ids
    assert carrier_system.config.zones[0].hold_activity == ActivityTypes.MANUAL


DIAGNOSTIC_ODU_READINGS = "messages/diagnostic_device_info_odu_readings.json"
STATUS_ODU_READINGS = "messages/status_odu_readings.json"


def _load_message(message_path: str) -> str:
    """Read a stored websocket message fixture.

    Args:
        message_path: Fixture path relative to the tests folder.

    Returns:
        The raw websocket message text.
    """
    return (FIXTURE_ROOT / message_path).read_text()


@pytest.mark.asyncio
async def test_diagnostic_message_with_attribute_tagged_odu_readings(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
) -> None:
    """Read the outdoor unit readings Carrier wraps with ``attr`` / ``attr_value``.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
    """
    await data_updater.message_handler(_load_message(DIAGNOSTIC_ODU_READINGS))

    outdoor_unit = carrier_system.status.outdoor_unit
    assert outdoor_unit is not None
    assert outdoor_unit.line_current == 4.3
    assert outdoor_unit.discharge_pressure == 265.0
    assert outdoor_unit.discharge_superheat == 13.32
    assert outdoor_unit.outdoor_fan_rpm == 310
    assert outdoor_unit.expansion_valve_position == 23
    assert outdoor_unit.dc_bus_voltage == 324.2
    assert outdoor_unit.inverter_temperature == 76.3
    assert outdoor_unit.pfc_temperature == 45.6
    assert outdoor_unit.compressor_rpm == 2580
    assert carrier_system.status.raw["odu"]["dischargepressure"] == "265"


@pytest.mark.asyncio
async def test_status_message_with_underscore_wrapped_odu_readings(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
) -> None:
    """Read the outdoor unit readings ``InfinityStatus`` wraps as ``{"_": value}``.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
    """
    await data_updater.message_handler(_load_message(STATUS_ODU_READINGS))

    outdoor_unit = carrier_system.status.outdoor_unit
    assert outdoor_unit is not None
    assert outdoor_unit.line_current == 6.9
    assert outdoor_unit.discharge_pressure == 352.0
    assert outdoor_unit.discharge_superheat == 61.05
    assert outdoor_unit.outdoor_fan_rpm == 390
    assert outdoor_unit.expansion_valve_position == 25
    assert outdoor_unit.dc_bus_voltage == 314.9
    assert outdoor_unit.pfc_temperature == 49.6


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "second", "expected_pressure", "expected_current"),
    [
        (DIAGNOSTIC_ODU_READINGS, STATUS_ODU_READINGS, 352.0, 6.9),
        (STATUS_ODU_READINGS, DIAGNOSTIC_ODU_READINGS, 265.0, 4.3),
    ],
)
async def test_latest_odu_reading_wins_across_message_types(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    first: str,
    second: str,
    expected_pressure: float,
    expected_current: float,
) -> None:
    """Keep the newest reading when the two message types wrap it differently.

    Merging the wrapper objects as they arrive would leave both forms in one
    object, and the older value of the field's own key would win.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the updates.
        first: Message fixture applied first.
        second: Message fixture applied second.
        expected_pressure: Discharge pressure from the second message.
        expected_current: Line current from the second message.
    """
    await data_updater.message_handler(_load_message(first))
    await data_updater.message_handler(_load_message(second))

    outdoor_unit = carrier_system.status.outdoor_unit
    assert outdoor_unit is not None
    assert outdoor_unit.discharge_pressure == expected_pressure
    assert outdoor_unit.line_current == expected_current


def test_unwrap_unit_values_only_unwraps_wrapped_unit_readings() -> None:
    """Unwrap ``idu`` and ``odu`` readings and leave everything else alone."""
    status_values = {
        "oat": 37,
        "odu": {
            "aclinecurrent": {"attr": "unit", "attr_value": "A", "aclinecurrent": "4.3"},
            "dcbusvoltage": {"_": "314.9"},
            "outdoorfanrpm": {"outdoorfanrpm": "310"},
            "limits": {"min": 400, "max": 600},
            "comprpm": 2580,
        },
        "idu": {"blwrpm": {"_": "450"}},
        "zones": [{"id": "1", "rt": {"_": "70"}}],
    }

    assert unwrap_unit_values(status_values) == {
        "oat": 37,
        "odu": {
            "aclinecurrent": "4.3",
            "dcbusvoltage": "314.9",
            "outdoorfanrpm": "310",
            "limits": {"min": 400, "max": 600},
            "comprpm": 2580,
        },
        "idu": {"blwrpm": "450"},
        "zones": [{"id": "1", "rt": {"_": "70"}}],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message_path", "gas_valve_open", "inducer_rpm"),
    [
        ("messages/diagnostic_device_info_burner_gas_valve.json", True, 2460),
        ("messages/diagnostic_device_info_burner_inducer_only.json", None, 2720),
    ],
)
async def test_diagnostic_message_reports_a_firing_burner_while_opstat_is_off(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    message_path: str,
    gas_valve_open: bool | None,
    inducer_rpm: int,
) -> None:
    """Read the burner readings a modulating furnace sends while ``opstat`` is ``off``.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        message_path: Fixture holding the diagnostic message.
        gas_valve_open: Expected gas valve state.
        inducer_rpm: Expected inducer speed.
    """
    await data_updater.message_handler(_load_message(message_path))

    indoor_unit = carrier_system.status.indoor_unit
    assert indoor_unit is not None
    assert carrier_system.status.indoor_unit_operational_status == "off"
    assert indoor_unit.gas_valve_open is gas_valve_open
    assert indoor_unit.inducer_rpm == inducer_rpm
    assert indoor_unit.burner_firing is True


@pytest.mark.asyncio
async def test_no_value_placeholders_clear_a_reading_without_logging(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Merge Carrier's no-value placeholders as no reading, without cast errors.

    dahlb/ha_carrier#533: some systems send ``{}`` or only a unit tag for a
    reading they do not have; each used to log an ERROR with a traceback.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the updates.
        caplog: Log capture fixture.
    """

    def status_message(odu: dict[str, Any]) -> str:
        """Build an InfinityStatus message for the outdoor unit.

        Args:
            odu: Outdoor unit fields of the message.

        Returns:
            The websocket message text.
        """
        return json.dumps({"deviceId": "SERIALXXX", "messageType": "InfinityStatus", "odu": odu})

    with caplog.at_level(logging.ERROR):
        await data_updater.message_handler(
            status_message({"outdoorfanrpm": {"_": "390"}, "dcbusvoltage": {"_": "314.9"}})
        )
        outdoor_unit = carrier_system.status.outdoor_unit
        assert outdoor_unit is not None
        assert (outdoor_unit.outdoor_fan_rpm, outdoor_unit.dc_bus_voltage) == (390, 314.9)

        await data_updater.message_handler(
            status_message({"outdoorfanrpm": {}, "dcbusvoltage": {"$": {"unit": "V"}}})
        )
        outdoor_unit = carrier_system.status.outdoor_unit
        assert outdoor_unit is not None
        assert (outdoor_unit.outdoor_fan_rpm, outdoor_unit.dc_bus_voltage) == (None, None)

        await data_updater.message_handler(
            status_message({"outdoorfanrpm": {"_": "410", "$": {"unit": "RPM"}}})
        )
        outdoor_unit = carrier_system.status.outdoor_unit
        assert outdoor_unit is not None
        assert outdoor_unit.outdoor_fan_rpm == 410

    assert caplog.text == ""


@pytest.mark.asyncio
async def test_unknown_fan_and_activity_values_are_read_as_missing(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Read a fan mode or activity Carrier adds later as missing, warning once (#197).

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the updates.
        caplog: Log capture fixture.
    """
    zone_id = carrier_system.status.zones[0].api_id
    message = json.dumps(
        {
            "messageType": "InfinityStatus",
            "deviceId": "SERIALXXX",
            "zones": [{"id": zone_id, "fan": "turbo", "currentActivity": "eco"}],
        }
    )

    with caplog.at_level(logging.WARNING, logger="carrier_api.util"):
        await data_updater.message_handler(message)
        await data_updater.message_handler(message)

    zone = carrier_system.status.zones[0]
    assert (zone.fan, zone.current_status_activity_type) == (None, None)
    assert zone.as_dict()["fan"] is None
    assert caplog.text.count("Unknown FanModes value 'turbo'") == 1
    assert caplog.text.count("Unknown ActivityTypes value 'eco'") == 1
    assert "ERROR" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("zones", [None, "N/A", {}, [None, "N/A", {"fan": "low"}]])
async def test_status_message_without_usable_zones_still_merges(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    zones: Any,
) -> None:
    """A null or malformed zone list (or zone entries without an id) leaves the zones as they were.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        zones: Raw ``zones`` value of the message.
    """
    zones_before = carrier_system.status.as_dict()["zones"]
    message = json.dumps(
        {"messageType": "InfinityStatus", "deviceId": "SERIALXXX", "oat": "12", "zones": zones}
    )

    await data_updater.message_handler(message)

    assert carrier_system.status.outdoor_temperature == 12
    assert carrier_system.status.as_dict()["zones"] == zones_before


@pytest.mark.asyncio
async def test_messages_merge_when_the_loaded_zone_list_is_null(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
) -> None:
    """A zone message for a system loaded without a zone list is skipped, not a failure.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the updates.
    """
    zone_id = carrier_system.status.zones[0].api_id
    carrier_system.status = Status({**carrier_system.status.raw, "zones": None})
    carrier_system.config = Config({**carrier_system.config.raw, "zones": None})
    status_message = json.dumps(
        {
            "messageType": "InfinityStatus",
            "deviceId": "SERIALXXX",
            "oat": "12",
            "zones": [{"id": zone_id, "rt": "70"}],
        }
    )
    config_message = json.dumps(
        {"messageType": "InfinityConfig", "deviceId": "SERIALXXX", "zones": [{"id": zone_id}]}
    )

    await data_updater.message_handler(status_message)
    await data_updater.message_handler(config_message)

    assert carrier_system.status.outdoor_temperature == 12
    assert carrier_system.status.zones == []
    assert carrier_system.config.zones == []


@pytest.mark.asyncio
@pytest.mark.parametrize("activities", [None, "N/A", [None, "N/A"]])
async def test_config_message_without_usable_activities_keeps_the_zone_activities(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
    activities: Any,
) -> None:
    """A null or malformed activity list in a config message changes no activity.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
        activities: Raw ``activities`` value of the message's zone.
    """
    zone = carrier_system.config.zones[0]
    activities_before = [activity.as_dict() for activity in zone.activities]
    message = json.dumps(
        {
            "messageType": "InfinityConfig",
            "deviceId": "SERIALXXX",
            "zones": [{"id": zone.api_id, "name": "Renamed", "activities": activities}],
        }
    )

    await data_updater.message_handler(message)

    updated = carrier_system.config.zones[0]
    assert updated.name == "Renamed"
    assert [activity.as_dict() for activity in updated.activities] == activities_before


@pytest.mark.asyncio
async def test_config_message_adds_activities_to_a_zone_loaded_without_any(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
) -> None:
    """An activity for a zone whose loaded activity list was null starts a new list.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the update.
    """
    config_raw = deepcopy(carrier_system.config.raw)
    zone_raw = next(zone for zone in config_raw["zones"] if zone.get("enabled") == "on")
    zone_raw["activities"] = None
    carrier_system.config = Config(config_raw)
    message = json.dumps(
        {
            "messageType": "InfinityConfig",
            "deviceId": "SERIALXXX",
            "zones": [
                {
                    "id": zone_raw["id"],
                    "activities": [
                        {"type": "home", "fan": "off", "htsp": "70", "clsp": "74"},
                    ],
                }
            ],
        }
    )

    await data_updater.message_handler(message)

    zone = next(zone for zone in carrier_system.config.zones if zone.api_id == zone_raw["id"])
    home = zone.find_activity(ActivityTypes.HOME)
    assert home is not None
    assert home.heat_set_point == 70


@pytest.mark.asyncio
async def test_messages_merge_when_loaded_lists_hold_malformed_entries(
    data_updater: WebsocketDataUpdater,
    carrier_system: System,
) -> None:
    """Loaded zone and activity lists with null or id-less entries still accept messages.

    Args:
        data_updater: Websocket updater under test.
        carrier_system: Prepared system model that receives the updates.
    """
    status_raw = deepcopy(carrier_system.status.raw)
    status_raw["zones"] = [None, {"rt": "60"}, *status_raw["zones"]]
    carrier_system.status = Status(status_raw)
    config_raw = deepcopy(carrier_system.config.raw)
    zone_raw = next(zone for zone in config_raw["zones"] if zone.get("enabled") == "on")
    zone_raw["activities"] = [None, *zone_raw["activities"]]
    carrier_system.config = Config(config_raw)
    zone_id = zone_raw["id"]
    status_message = json.dumps(
        {
            "messageType": "InfinityStatus",
            "deviceId": "SERIALXXX",
            "zones": [{"id": zone_id, "rt": "70"}],
        }
    )
    config_message = json.dumps(
        {
            "messageType": "InfinityConfig",
            "deviceId": "SERIALXXX",
            "zones": [{"id": zone_id, "activities": [{"type": "home", "htsp": "71"}]}],
        }
    )

    await data_updater.message_handler(status_message)
    await data_updater.message_handler(config_message)

    status_zone = next(zone for zone in carrier_system.status.zones if zone.api_id == zone_id)
    assert status_zone.temperature == 70
    config_zone = next(zone for zone in carrier_system.config.zones if zone.api_id == zone_id)
    home = config_zone.find_activity(ActivityTypes.HOME)
    assert home is not None
    assert home.heat_set_point == 71
