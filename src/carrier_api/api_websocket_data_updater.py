"""Apply Carrier realtime websocket messages to in-memory system models."""

from copy import deepcopy
from datetime import UTC, datetime
from json import loads
from logging import getLogger
from typing import Any

from deepmerge import always_merger

from .config import Config
from .status import Status
from .system import System
from .util import unwrap_json_value

_LOGGER = getLogger(__name__)


# ``type`` of the app notifications a wall control sends over the websocket.
NOTIFICATION_MESSAGE_TYPE = "NOTIFICATION"


def find_by_id(collection: list[dict[str, Any]], item_id: str) -> dict[str, Any]:
    """Find an item in a Carrier payload collection by id.

    Args:
        collection: List of dictionaries containing Carrier ``id`` fields.
        item_id: Identifier to match, compared as a string for API consistency.

    Returns:
        The matching dictionary from the collection.

    Raises:
        ValueError: If no item in the collection has the requested id.
    """
    for item in collection:
        if str(item["id"]) == str(item_id):
            return item
    raise ValueError(f"id: {item_id} not found in collection")


def find_zone(collection: Any, zone_id: str, message_type: str) -> dict[str, Any] | None:
    """Find a zone in a raw payload, logging and returning ``None`` when absent.

    Carrier can report a zone that was not part of the last GraphQL load, for
    example one enabled after startup. Such zones are skipped rather than
    failing the whole message.

    Args:
        collection: Raw ``zones`` list from a status or config payload; anything
            that isn't a list (a ``null`` zone list) has no zones to match, and
            entries that aren't objects with an ``id`` are ignored.
        zone_id: Zone identifier from the websocket message.
        message_type: Message type, used only for logging.

    Returns:
        The matching zone dictionary, or ``None`` when it is not loaded.
    """
    if not isinstance(collection, list):
        _LOGGER.debug("%s for zone %s skipped: no zone list loaded", message_type, zone_id)
        return None
    zones = [zone for zone in collection if isinstance(zone, dict) and "id" in zone]
    try:
        return find_by_id(zones, zone_id)
    except ValueError:
        _LOGGER.debug("%s for unknown zone %s skipped", message_type, zone_id)
        return None


def list_or_empty(value: Any) -> list[Any]:
    """Return a raw collection, or an empty list when Carrier sent none.

    Carrier can send ``null`` or a placeholder where a list of zones or
    activities belongs; those carry no items to merge.

    Args:
        value: Raw value of a ``zones`` or ``activities`` field.

    Returns:
        The value when it is a list, otherwise an empty list.
    """
    return value if isinstance(value, list) else []


def unwrap_envelope(websocket_message_json: dict[str, Any]) -> dict[str, Any]:
    """Unwrap a Carrier websocket message delivered inside a ``payload`` envelope.

    Carrier sends some realtime messages as ``{"deviceId": ..., "payload": {...}}``
    with the message body, including ``messageType``, nested under ``payload``.
    Messages that are already flat are returned unchanged.

    Args:
        websocket_message_json: Parsed websocket message.

    Returns:
        The message body to dispatch on, carrying the envelope ``deviceId``
        forward when the body does not supply one of its own.
    """
    payload = websocket_message_json.get("payload")
    if not isinstance(payload, dict):
        return websocket_message_json
    unwrapped = dict(payload)
    envelope_device_id = websocket_message_json.get("deviceId")
    if envelope_device_id is not None and unwrapped.get("deviceId") is None:
        unwrapped["deviceId"] = envelope_device_id
    return unwrapped


def unwrap_unit_values(status_values: dict[str, Any]) -> dict[str, Any]:
    """Replace wrapped ``idu`` and ``odu`` readings with their scalar values.

    The two message types that carry unit readings wrap the same field
    differently: ``diagnostic-device-info`` sends
    ``{"attr": "unit", "attr_value": "PSI", "dischargepressure": "265"}`` and
    ``InfinityStatus`` sends ``{"_": "352"}``. Merged as objects, both forms
    would end up side by side in one object and the older value could win.
    Unwrapping first lets each message's value replace the previous one.

    Args:
        status_values: Status payload fragment, changed in place.

    Returns:
        The same fragment, with wrapped unit readings unwrapped.
    """
    for unit_key in ("idu", "odu"):
        unit_values = status_values.get(unit_key)
        if isinstance(unit_values, dict):
            for field_name, field_value in unit_values.items():
                unit_values[field_name] = unwrap_json_value(field_value, field_name)
    return status_values


def diagnostic_status_values(value: dict[str, Any]) -> dict[str, Any]:
    """Build a status payload fragment from a ``diagnostic-device-info`` value.

    The diagnostic message reports system-wide readings under ``system`` and
    unit readings under ``idu`` and ``odu``. Those unit objects carry
    refrigerant and electrical readings, such as ``suctpress`` and ``linevolt``,
    that are not present in the GraphQL status payload.

    Args:
        value: The ``value`` object from a ``diagnostic-device-info`` message.

    Returns:
        A fragment shaped like a raw status payload, empty when the message
        carries no recognized sections.
    """
    status_values: dict[str, Any] = {}
    system_values = value.get("system")
    if isinstance(system_values, dict):
        status_values.update(system_values)
    for unit_key in ("idu", "odu"):
        unit_values = value.get(unit_key)
        if isinstance(unit_values, dict):
            status_values[unit_key] = unit_values
    return status_values


class WebsocketDataUpdater:
    """Merge Carrier websocket payloads into existing system model instances."""

    def __init__(
        self,
        systems: list[System],
    ) -> None:
        """Create a data updater for a set of Carrier systems.

        Args:
            systems: System objects previously loaded from the GraphQL API.
        """
        self.systems = systems

    def find_system(self, serial_id: str) -> System | None:
        """Return the loaded system with the requested serial number, if any.

        Args:
            serial_id: Carrier system serial number from a websocket message.

        Returns:
            The matching system object, or ``None`` when it is not loaded.
        """
        for system in self.systems:
            if system.profile.serial == serial_id:
                return system
        return None

    def carrier_system(self, serial_id: str) -> System:
        """Return the loaded system with the requested serial number.

        Args:
            serial_id: Carrier system serial number from a websocket message.

        Returns:
            The matching system object.

        Raises:
            ValueError: If no loaded system has the requested serial number.
        """
        system = self.find_system(serial_id)
        if system is not None:
            return system
        raise ValueError(f"No carrier_system found for serial {serial_id}")

    async def message_handler(self, websocket_message: str) -> None:
        """Apply one raw Carrier websocket message to the matching system.

        Messages wrapped in a ``payload`` envelope are unwrapped before dispatch.
        Status messages update the raw status payload, refresh its timestamp,
        and rebuild the ``Status`` model. Config messages merge zone activity and
        program changes into the raw config payload before rebuilding ``Config``.
        ``diagnostic-device-info`` messages merge their system and unit readings
        into the raw status payload. Wrapped unit readings are unwrapped before
        either merge, so a newer value always replaces an older one.

        Messages for a device that is not loaded, and zones that are not in the
        loaded payload, are logged at debug level and skipped. So are
        ``NOTIFICATION`` messages, the app notifications a wall control sends
        (for example "Change humidifier pad"): they carry no system state.

        Each message is merged into a copy of the raw payload, and the stored
        payload is only replaced once the rebuilt model parses. A message that
        fails to parse therefore raises without leaving its values behind in
        ``raw``, where they would fail every later message for that system too.

        Args:
            websocket_message: JSON websocket message text from Carrier realtime
                updates.
        """
        websocket_message_json = unwrap_envelope(loads(websocket_message))
        message_type = websocket_message_json.pop("messageType", None)
        message_name = websocket_message_json.pop("name", None)
        serial_id = websocket_message_json.pop("deviceId", None)
        if serial_id is None:
            serial_id = websocket_message_json.pop("serial", None)
        _timestamp = websocket_message_json.pop("timestamp", None)
        _updated_time = websocket_message_json.pop("updatedTime", None)
        if serial_id is None:
            _LOGGER.debug(
                "Received message without deviceId, skipping messageType=%s", message_type
            )
            return
        system = self.find_system(serial_id)
        if system is None:
            _LOGGER.debug(
                "Received %s for unknown device %s, skipping",
                message_type or message_name,
                serial_id,
            )
            return
        if message_type is None and message_name is None:
            body_type = websocket_message_json.get("type")
            if body_type == NOTIFICATION_MESSAGE_TYPE:
                # The title and severity are enough to follow notifications in a
                # debug log; the raw message also carries account details.
                _LOGGER.debug(
                    "Notification received from %s (severity=%s): %s",
                    websocket_message_json.get("source"),
                    websocket_message_json.get("severity"),
                    websocket_message_json.get("title"),
                )
                return
        match message_type or message_name:
            case "InfinityStatus":
                _LOGGER.debug("InfinityStatus received: %s", websocket_message)
                status_raw = deepcopy(system.status.raw)
                zones = list_or_empty(websocket_message_json.pop("zones", None))
                for zone in zones:
                    if not isinstance(zone, dict) or "id" not in zone:
                        continue
                    _timestamp = zone.pop("timestamp", None)
                    stale_zone = find_zone(status_raw.get("zones"), zone["id"], "InfinityStatus")
                    if stale_zone is not None:
                        always_merger.merge(stale_zone, zone)
                unwrap_unit_values(websocket_message_json)
                merged_status = always_merger.merge(status_raw, websocket_message_json)
                merged_status.update({"utcTime": datetime.now(UTC).isoformat()})
                system.status = Status(merged_status)
            case "InfinityConfig":
                _message_id = websocket_message_json.pop("id", None)
                _config_id = websocket_message_json.pop("infinitySystemConfigurationId", None)
                _LOGGER.debug("InfinityConfig received: %s", websocket_message)
                config_raw = deepcopy(system.config.raw)
                zones = list_or_empty(websocket_message_json.pop("zones", None))
                for zone in zones:
                    if not isinstance(zone, dict):
                        continue
                    _timestamp = zone.pop("timestamp", None)
                    if "id" in zone:
                        zone_id = zone["id"]
                        stale_zone = find_zone(config_raw.get("zones"), zone_id, "InfinityConfig")
                        if stale_zone is None:
                            continue
                        if not isinstance(stale_zone.get("activities"), list):
                            stale_zone["activities"] = []
                        activities = list_or_empty(zone.pop("activities", None))
                        for activity in activities:
                            if not isinstance(activity, dict):
                                continue
                            _timestamp = activity.pop("timestamp", None)
                            _zone_configuration_id = activity.pop("zoneConfigurationId", None)
                            _fan_setting_id = activity.pop("fanSettingId", None)
                            # Every activity of a zone carries the zone's id, so match on type.
                            stale_activity = next(
                                (
                                    stale
                                    for stale in stale_zone["activities"]
                                    if isinstance(stale, dict)
                                    and stale.get("type") == activity.get("type")
                                ),
                                None,
                            )
                            if stale_activity is not None:
                                always_merger.merge(stale_activity, activity)
                            else:
                                stale_zone["activities"].append(activity)
                        always_merger.merge(stale_zone, zone)
                merged_config = always_merger.merge(config_raw, websocket_message_json)
                system.config = Config(merged_config)
            case "diagnostic-device-info":
                _LOGGER.debug("diagnostic-device-info received: %s", websocket_message)
                value = websocket_message_json.pop("value", None)
                if not isinstance(value, dict):
                    _LOGGER.debug("diagnostic-device-info carried no value object, skipping")
                    return
                status_values = unwrap_unit_values(diagnostic_status_values(value))
                if not status_values:
                    _LOGGER.debug("diagnostic-device-info carried no known sections, skipping")
                    return
                merged_status = always_merger.merge(deepcopy(system.status.raw), status_values)
                merged_status.update({"utcTime": datetime.now(UTC).isoformat()})
                system.status = Status(merged_status)
            case _:
                # Log only the message's identifiers at error level. The raw
                # payload can carry account details such as the username, so it
                # goes to debug with the other raw message logs.
                _LOGGER.error(
                    "Received unknown message: messageType=%s name=%s type=%s source=%s",
                    message_type,
                    message_name,
                    websocket_message_json.get("type"),
                    websocket_message_json.get("source"),
                )
                _LOGGER.debug("Unknown message payload: %s", websocket_message)
