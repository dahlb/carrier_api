"""Configuration models and schedule helpers for Carrier systems."""

from datetime import UTC, datetime
from logging import getLogger
from typing import TYPE_CHECKING, Any

from .const import ActivityTypes, FanModes
from .util import list_or_warn_once, safely_get_enum, safely_get_json_value

if TYPE_CHECKING:
    from .status import StatusZone

_LOGGER = getLogger(__name__)


def active_schedule_periods(periods_json: Any) -> list[dict[str, Any]]:
    """Filter a Carrier schedule period list down to enabled periods.

    Args:
        periods_json: Raw period objects from a Carrier zone schedule day. A
            value that isn't a list (``null`` or a placeholder) has no periods.

    Returns:
        A list containing only period objects whose ``enabled`` value is ``"on"``.
    """
    if not isinstance(periods_json, list):
        return []
    return [
        period
        for period in periods_json
        if isinstance(period, dict) and safely_get_json_value(period, "enabled") == "on"
    ]


def period_start(period: dict[str, Any]) -> tuple[int, int] | None:
    """Read a schedule period's start time.

    Args:
        period: Raw period object from a Carrier zone schedule day.

    Returns:
        ``(hours, minutes)`` for a ``"HH:MM"`` start time, or ``None`` when the
        time is missing or not in that form, so the period can be skipped.
    """
    time_text = period.get("time")
    if not isinstance(time_text, str):
        return None
    hours, separator, minutes = time_text.strip().partition(":")
    if not separator or not hours.isdigit() or not minutes.isdigit():
        return None
    return int(hours), int(minutes)


class ConfigZoneActivity:
    """Configured set points and fan mode for a zone activity."""

    def __init__(self, zone_activity_json: dict[str, Any]) -> None:
        """Build a zone activity from Carrier configuration data.

        Args:
            zone_activity_json: Raw activity object from a zone configuration,
                including activity type, set points, and fan mode.
        """
        # Unknown or missing values are None (see safely_get_enum) rather than
        # failing the whole config; ConfigZone drops an activity without a type.
        self.type: ActivityTypes | None = safely_get_enum(zone_activity_json, "type", ActivityTypes)
        self.api_id = safely_get_json_value(zone_activity_json, "id")
        self.fan: FanModes | None = safely_get_enum(zone_activity_json, "fan", FanModes)
        self.heat_set_point: float = safely_get_json_value(zone_activity_json, "htsp", float)
        self.cool_set_point: float = safely_get_json_value(zone_activity_json, "clsp", float)

    def as_dict(self) -> dict[str, Any]:
        """Return a dictionary representation of the activity configuration.

        Returns:
            A dictionary containing the activity identifier, type, fan mode, and
            configured heat and cool set points.
        """
        return {
            "api_id": self.api_id,
            "type": self.type.value if self.type is not None else None,
            "fan": self.fan.value if self.fan is not None else None,
            "heat_set_point": self.heat_set_point,
            "cool_set_point": self.cool_set_point,
        }

    def __repr__(self) -> str:
        """Return a developer-readable representation of the activity.

        Returns:
            The activity dictionary representation converted to a string.
        """
        return str(self.as_dict())

    def __str__(self) -> str:
        """Return a readable string representation of the activity.

        Returns:
            The activity representation converted to a string.
        """
        return str(self.as_dict())


class ConfigVentilation:
    """Configured ventilator (ERV/HRV) mode and speed for one humidity profile."""

    def __init__(self, humidity_profile_json: dict[str, Any]) -> None:
        """Build ventilator settings from a Carrier humidity profile.

        Args:
            humidity_profile_json: Raw ``humidityHome``, ``humidityAway`` or
                ``humidityVacation`` object from the system configuration.
        """
        self.heating: str | None = safely_get_json_value(humidity_profile_json, "venthtg")
        self.heating_speed: str | None = safely_get_json_value(humidity_profile_json, "ventspdhtg")
        self.cooling: str | None = safely_get_json_value(humidity_profile_json, "ventclg")
        self.cooling_speed: str | None = safely_get_json_value(humidity_profile_json, "ventspdclg")

    def as_dict(self) -> dict[str, Any]:
        """Return a dictionary representation of the ventilator settings.

        Returns:
            A dictionary containing the ventilator mode and speed for heating
            and cooling.
        """
        return {
            "heating": self.heating,
            "heating_speed": self.heating_speed,
            "cooling": self.cooling,
            "cooling_speed": self.cooling_speed,
        }

    def __repr__(self) -> str:
        """Return a developer-readable representation of the ventilator settings.

        Returns:
            The ventilator settings dictionary representation converted to a string.
        """
        return str(self.as_dict())

    def __str__(self) -> str:
        """Return a readable string representation of the ventilator settings.

        Returns:
            The ventilator settings representation converted to a string.
        """
        return str(self.as_dict())


class ConfigZone:
    """Configurable schedule, hold, and activity settings for one zone."""

    def __init__(self, zone_json: dict[str, Any], vacation_json: dict[str, Any]) -> None:
        """Build zone configuration from Carrier zone and vacation settings.

        Args:
            zone_json: Raw enabled zone configuration from the Carrier API.
            vacation_json: Synthetic activity payload derived from system-level
                vacation set points and fan mode.
        """
        self.api_id = safely_get_json_value(zone_json, "id", str)
        self.name: str = safely_get_json_value(zone_json, "name")
        self.hold_activity: ActivityTypes | None = safely_get_enum(
            zone_json, "holdActivity", ActivityTypes
        )
        self.hold: bool = safely_get_json_value(zone_json, "hold") == "on"
        self.hold_until: str = safely_get_json_value(zone_json, "otmr")
        program_json = safely_get_json_value(zone_json, "program")
        # A program that isn't an object (null or a placeholder) is no program.
        self.program_json: dict[str, Any] | None = (
            program_json if isinstance(program_json, dict) else None
        )
        self.occupancy_enabled: bool = safely_get_json_value(zone_json, "occEnabled") == "on"
        self.activities: list[ConfigZoneActivity] = []
        activities_json = safely_get_json_value(zone_json, "activities")
        for zone_activity_json in activities_json if isinstance(activities_json, list) else []:
            self._add_activity(ConfigZoneActivity(zone_activity_json=zone_activity_json))
        if vacation_json["fan"] is not None:
            self._add_activity(ConfigZoneActivity(zone_activity_json=vacation_json))

    def _add_activity(self, activity: ConfigZoneActivity) -> None:
        """Keep an activity whose type is known; one without a type can't be selected.

        Args:
            activity: Activity parsed from the zone configuration.
        """
        if activity.type is None:
            _LOGGER.debug("Skipping a zone activity without a known type: %s", activity.api_id)
            return
        self.activities.append(activity)

    def find_activity(self, activity_name: ActivityTypes | None) -> ConfigZoneActivity | None:
        """Find a configured zone activity by activity type.

        Args:
            activity_name: Activity type to locate; ``None`` (an unknown type)
                matches no activity.

        Returns:
            The matching configured activity, or ``None`` when the activity is
            not present for the zone or the type is unknown.
        """
        if activity_name is None:
            return None
        for activity in self.activities:
            if activity.type == activity_name:
                return activity
        return None

    def yesterday_active_periods(self) -> list[dict[str, Any]]:
        """Return enabled schedule periods for yesterday.

        Returns:
            Enabled schedule periods from the zone's previous schedule day,
            using the local system date to select the day.
        """
        now = datetime.now(UTC).astimezone()
        sunday_0_index_today = int(now.date().strftime("%w"))
        return self._day_active_periods((sunday_0_index_today + 8) % 7)

    def today_active_periods(self) -> list[dict[str, Any]]:
        """Return enabled schedule periods for today.

        Returns:
            Enabled schedule periods from the zone's current schedule day,
            using the local system date to select the day.
        """
        now = datetime.now(UTC).astimezone()
        sunday_0_index_today = int(now.date().strftime("%w"))
        return self._day_active_periods(sunday_0_index_today)

    def _day_active_periods(self, day_index: int) -> list[dict[str, Any]]:
        """Return the enabled periods of one program day.

        Args:
            day_index: Position of the day in the program, Sunday = 0.

        Returns:
            The day's enabled period objects; empty when the program, the day
            or its period list is missing or not the expected shape.
        """
        days = self.program_json.get("day") if self.program_json is not None else None
        if not isinstance(days, list) or not 0 <= day_index < len(days):
            return []
        day = days[day_index]
        return active_schedule_periods(day.get("period") if isinstance(day, dict) else None)

    def current_scheduled_activity(self) -> ConfigZoneActivity | None:
        """Determine the zone activity implied by local schedule configuration.

        This is schedule/configuration-derived. Held zones resolve directly to
        their configured hold activity. Non-held zones use the latest enabled
        schedule period earlier than the current local time, falling back to
        yesterday's final enabled period when today's schedule has not started
        yet.

        Use ``current_status_activity`` when resolving Carrier's live
        ``StatusZone.current_status_activity_type`` report instead of the local
        schedule calculation.

        Returns:
            The activity profile implied by schedule/configuration data, or
            ``None`` when no active period is available in today or yesterday's
            schedule.
        """
        if self.hold:
            return self.find_activity(self.hold_activity)
        now = datetime.now(UTC).astimezone()
        reversed_active_periods = reversed(self.today_active_periods())
        for active_period in reversed_active_periods:
            start = period_start(active_period)
            if start is not None and start <= (now.hour, now.minute):
                return self.find_activity(safely_get_enum(active_period, "activity", ActivityTypes))
        yesterday_active_periods = list(self.yesterday_active_periods())
        if not yesterday_active_periods:
            return None
        return self.find_activity(
            safely_get_enum(yesterday_active_periods[-1], "activity", ActivityTypes)
        )

    def current_activity(self) -> ConfigZoneActivity | None:
        """Return the schedule-derived current activity.

        Deprecated:
            Use ``current_scheduled_activity`` instead. This alias returns the
            schedule-derived value; it does not return Carrier's
            live status activity and it does not return the combined
            ``{"from_schedule": ..., "from_status": ...}`` serialization.

        Use ``as_dict(status_zone)["current_activity"]`` or
        ``System.as_dict()["config"]["zones"][...]["current_activity"]`` when
        both schedule-derived and status-derived activity profiles are needed.

        Returns:
            The activity profile implied by schedule data, or
            ``None`` when no active period is available.
        """
        return self.current_scheduled_activity()

    def current_status_activity(self, status_zone: StatusZone) -> ConfigZoneActivity | None:
        """Return the activity profile matching Carrier's live status report.

        This is status-derived and always resolves the
        ``StatusZone.current_status_activity_type`` value Carrier reported for the
        matching zone. It intentionally does not consult local hold state
        because config and status updates can arrive separately.

        Args:
            status_zone: Runtime zone status containing Carrier's reported
                current activity value. This must come from the same Carrier
                system as this config zone; status zones do not include system
                identity, so this method can only validate the zone ID.

        Returns:
            The configured activity matching the status/hold activity, or
            ``None`` when the status belongs to a different zone or that
            activity is missing from this zone's configuration.
        """
        if status_zone.api_id != self.api_id:
            return None
        return self.find_activity(status_zone.current_status_activity_type)

    def next_activity_time(self) -> str | None:
        """Find the next scheduled activity start time.

        Returns:
            The next enabled period time from today, the first enabled period
            from tomorrow, or ``None`` when neither day has enabled periods.
        """
        now = datetime.now(UTC).astimezone()
        sunday_0_index_today = int(now.date().strftime("%w"))
        for active_period in self.today_active_periods():
            start = period_start(active_period)
            if start is not None and start > (now.hour, now.minute):
                period_time: str = active_period["time"]
                return period_time
        for active_period in self._day_active_periods((sunday_0_index_today + 1) % 7):
            if period_start(active_period) is not None:
                first_period_time: str = active_period["time"]
                return first_period_time
        return None

    def as_dict(self, status_zone: StatusZone | None = None) -> dict[str, Any]:
        """Return a dictionary representation of the zone configuration.

        Args:
            status_zone: Optional runtime status for this zone. When provided,
                ``current_activity.from_status`` resolves Carrier's live status
                activity; when omitted, that field is ``None``. The
                ``current_activity.from_schedule`` value is always derived from
                local schedule/hold configuration.

        Returns:
            A dictionary containing hold state, occupancy configuration,
            configured activities, and ``current_activity`` split into
            ``from_schedule`` and ``from_status`` sources.
        """
        current_scheduled_activity = self.current_scheduled_activity()
        current_status_activity = (
            self.current_status_activity(status_zone) if status_zone is not None else None
        )
        builder = {
            "api_id": self.api_id,
            "name": self.name,
            "current_activity": {
                "from_schedule": current_scheduled_activity.as_dict()
                if current_scheduled_activity
                else None,
                "from_status": current_status_activity.as_dict()
                if current_status_activity
                else None,
            },
            "hold_activity": self.hold_activity,
            "hold": self.hold,
            "hold_until": self.hold_until,
            "occupancy_enabled": self.occupancy_enabled,
            "activities": [activity.as_dict() for activity in self.activities],
        }
        if self.hold_activity is not None:
            builder["hold_activity"] = self.hold_activity.value
        return builder

    def __repr__(self) -> str:
        """Return a developer-readable representation of the zone configuration.

        Returns:
            The zone configuration dictionary representation converted to a string.
        """
        return str(self.as_dict())

    def __str__(self) -> str:
        """Return a readable string representation of the zone configuration.

        Returns:
            The zone configuration representation converted to a string.
        """
        return str(self.as_dict())


class Config:
    """Configurable system settings and enabled zone configurations."""

    temperature_unit: str | None = None
    mode: str | None = None
    heat_source: str | None = None
    etag: str | None = None
    fuel_type: str | None = None
    gas_unit: str | None = None
    fan_enabled: bool | None = None
    vacation_enabled: bool
    zones: list[ConfigZone]
    uv_enabled: bool | None = None
    humidifier_enabled: bool | None = None
    ventilator_enabled: bool | None = None
    home_ventilation: ConfigVentilation | None = None
    away_ventilation: ConfigVentilation | None = None
    vacation_ventilation: ConfigVentilation | None = None
    humidifier_heat_target: int | None = None

    def __init__(
        self,
        raw: dict[str, Any],
    ) -> None:
        """Build system configuration from a Carrier GraphQL config payload.

        Args:
            raw: Raw ``config`` object returned by the Carrier GraphQL API.
        """
        self.raw = raw
        self.temperature_unit = safely_get_json_value(self.raw, "cfgem")
        self.mode = safely_get_json_value(self.raw, "mode")
        self.heat_source = safely_get_json_value(self.raw, "heatsource")
        self.etag = safely_get_json_value(self.raw, "etag")
        self.fuel_type = safely_get_json_value(self.raw, "fueltype")
        self.gas_unit = safely_get_json_value(self.raw, "gasunit")
        raw_fan_enabled = safely_get_json_value(self.raw, "cfgfan")
        self.fan_enabled = None if raw_fan_enabled is None else raw_fan_enabled == "on"
        self.vacation_enabled = safely_get_json_value(self.raw, "vacat") == "on"
        self.uv_enabled = safely_get_json_value(self.raw, "cfguv") == "on"
        self.humidifier_enabled = safely_get_json_value(self.raw, "cfghumid") == "on"
        self.ventilator_enabled = safely_get_json_value(self.raw, "cfgvent") == "on"
        self.home_ventilation = self._ventilation("humidityHome")
        self.away_ventilation = self._ventilation("humidityAway")
        self.vacation_ventilation = self._ventilation("humidityVacation")
        self.humidifier_heat_target = safely_get_json_value(self.raw, "humidityHome.rhtg", int)
        if self.humidifier_heat_target is not None:
            self.humidifier_heat_target = self.humidifier_heat_target * 5
        vacation_json = {
            "type": "vacation",
            "clsp": self.raw["vacmaxt"],
            "htsp": self.raw["vacmint"],
            "fan": self.raw["vacfan"],
        }
        self.zones = []
        for zone_json in list_or_warn_once(
            safely_get_json_value(self.raw, "zones"), "config.zones"
        ):
            if safely_get_json_value(zone_json, "enabled") == "on":
                self.zones.append(ConfigZone(zone_json=zone_json, vacation_json=vacation_json))

    def _ventilation(self, profile_key: str) -> ConfigVentilation | None:
        """Build ventilator settings from one humidity profile of the raw config.

        Args:
            profile_key: Raw config key of the humidity profile, such as
                ``humidityHome``.

        Returns:
            The profile's ventilator settings, or None when Carrier omits the profile.
        """
        profile_json = self.raw.get(profile_key)
        if not isinstance(profile_json, dict):
            return None
        return ConfigVentilation(profile_json)

    def as_dict(self, status_zones: list[StatusZone] | None = None) -> dict[str, Any]:
        """Return a dictionary representation of the system configuration.

        Args:
            status_zones: Optional runtime status zones used to include
                status-resolved current activity profiles in zone dictionaries.
                These must come from the same Carrier system as this config.

        Returns:
            A dictionary containing high-level settings and enabled zones.
        """
        status_zones_by_id = {status_zone.api_id: status_zone for status_zone in status_zones or []}
        return {
            "temperature_unit": self.temperature_unit,
            "mode": self.mode,
            "heat_source": self.heat_source,
            "etag": self.etag,
            "fuel_type": self.fuel_type,
            "gas_unit": self.gas_unit,
            "fan_enabled": self.fan_enabled,
            "vacation_enabled": self.vacation_enabled,
            "uv_enabled": self.uv_enabled,
            "humidifier_enabled": self.humidifier_enabled,
            "humidifier_heat_target": self.humidifier_heat_target,
            "ventilator_enabled": self.ventilator_enabled,
            "home_ventilation": self.home_ventilation.as_dict() if self.home_ventilation else None,
            "away_ventilation": self.away_ventilation.as_dict() if self.away_ventilation else None,
            "vacation_ventilation": self.vacation_ventilation.as_dict()
            if self.vacation_ventilation
            else None,
            "zones": [
                zone.as_dict(status_zones_by_id.get(zone.api_id)) for zone in self.zones or []
            ],
        }

    def __repr__(self) -> str:
        """Return a developer-readable representation of the configuration.

        Returns:
            The configuration dictionary representation converted to a string.
        """
        return str(self.as_dict())

    def __str__(self) -> str:
        """Return a readable string representation of the configuration.

        Returns:
            The configuration representation converted to a string.
        """
        return str(self.as_dict())
