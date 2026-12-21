"""Constants and enumerations used by the Carrier API models and mutations."""

from enum import Enum

VERSION: str = "3.17.0"


class SystemModes(Enum):
    """Operating modes accepted or reported by Carrier systems."""

    OFF = "off"
    COOL = "cool"
    HEAT = "heat"
    AUTO = "auto"
    FAN_ONLY = "fanonly"


class ActivityTypes(Enum):
    """Schedule and hold activity names used by Carrier zones."""

    HOME = "home"
    AWAY = "away"
    SLEEP = "sleep"
    WAKE = "wake"
    MANUAL = "manual"
    VACATION = "vacation"


class FanModes(Enum):
    """Fan speed modes accepted by zone activity updates."""

    OFF = "off"
    LOW = "low"
    MED = "med"
    HIGH = "high"


class TemperatureUnits(Enum):
    """Temperature unit symbols reported by Carrier configuration and status."""

    CELSIUS = "C"
    FAHRENHEIT = "F"


class HeatSourceTypes(Enum):
    """Heat source routing modes accepted by Carrier configuration updates."""

    IDU_ONLY = "idu only"
    ODU_ONLY = "odu only"
    SYSTEM = "system"


class VentilationSpeeds(Enum):
    """Ventilator (ERV/HRV) values for a humidity profile's heating or cooling setting.

    What the value means depends on the profile's fresh air mode (``venthtg`` /
    ``ventclg``), which is set at the thermostat:

    - ``auto``: the most fresh air the ventilator may provide (``LOW``,
      ``MEDIUM`` or ``HIGH``); the system picks the amount up to it.
    - ``manual``: a fixed setting, ``HIGH``, ``MEDIUM`` (cycles between low and
      high speed) or low speed for 100, 75, 50 or 25 % of each hour
      (``LOW_100`` ... ``LOW_25``).
    """

    LOW = "low"
    MEDIUM = "med"
    HIGH = "high"
    LOW_100 = "low100"
    LOW_75 = "low75"
    LOW_50 = "low50"
    LOW_25 = "low25"


# Seconds between websocket keepalive frames.
WEBSOCKET_HEARTBEAT_INTERVAL_SECONDS: float = 55
# Delay before the first websocket reconnect attempt; doubles after each
# connection that does not stay up, up to the maximum.
WEBSOCKET_RECONNECT_MIN_DELAY_SECONDS: float = 1
WEBSOCKET_RECONNECT_MAX_DELAY_SECONDS: float = 300
# A websocket connection that stays open this long resets the reconnect delay.
WEBSOCKET_STABLE_CONNECTION_SECONDS: float = 60
# Refresh the access token this many seconds before Carrier's stated expiry so
# requests in flight do not carry a token that expires mid-request.
TOKEN_REFRESH_MARGIN_SECONDS: float = 60

# Keys Carrier adds next to a field's own key when it wraps a scalar, e.g.
# ``{"attr": "unit", "attr_value": "PSI", "dischargepressure": "154"}``,
# ``{"_": "335.2", "dcbusvoltage": "335.2"}`` or
# ``{"_": "390", "$": {"unit": "RPM"}}`` (``$`` holds the unit as an attribute).
VALUE_WRAPPER_METADATA_KEYS: frozenset[str] = frozenset({"_", "attr", "attr_value", "$"})
# Wrapper keys that only describe a value (its unit), never hold one.
VALUE_WRAPPER_TAG_KEYS: frozenset[str] = VALUE_WRAPPER_METADATA_KEYS - {"_"}
# Text Carrier sends in place of a numeric reading it does not have ("" too, as
# GraphQL can return an empty string for a field a unit does not report).
NO_VALUE_TEXTS: frozenset[str] = frozenset({"", "n/a"})
