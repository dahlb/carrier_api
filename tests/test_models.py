"""Tests for Carrier model serialization and branch behavior."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import logging
from typing import Any

import pytest

import carrier_api
from carrier_api import (
    ENERGY_USAGE_METRIC_LABELS,
    Config,
    Energy,
    EnergyPeriod,
    EnergyUsageMetric,
    Profile,
    Status,
    System,
)
from carrier_api.config import (
    ConfigVentilation,
    ConfigZone,
    ConfigZoneActivity,
    active_schedule_periods,
)
from carrier_api.const import ActivityTypes, FanModes, HeatSourceTypes, SystemModes
from carrier_api.status import StatusUnit, StatusZone
from carrier_api.util import safely_get_json_value


def test_profile_as_dict_and_string_representations(system_response: dict[str, Any]) -> None:
    """Serialize profile identity and equipment metadata.

    Args:
        system_response: Parsed systems fixture.
    """
    profile = Profile(system_response["infinitySystems"][0]["profile"])

    assert profile.as_dict() == {
        "name": "HVAC",
        "serial": "SERIALXXX",
        "model": "SYSTXCCWIC01-B",
        "brand": "Carrier",
        "firmware": "CESR131626-04.70",
        "indoor_model": "59TN6A100V211122",
        "indoor_serial": "SERIALXXXX",
        "indoor_unit_type": "furnace",
        "indoor_unit_source": "gas",
        "outdoor_model": "24ANB736A00310",
        "outdoor_serial": "SERIALXXXXX",
        "outdoor_unit_type": "ac2stg",
    }
    assert repr(profile) == str(profile.as_dict())
    assert str(profile) == str(profile.as_dict())


def test_energy_as_dict_current_year_and_missing_year(
    energy_response: dict[str, Any],
) -> None:
    """Serialize energy payloads and handle missing current-year measurements.

    Args:
        energy_response: Parsed energy fixture.
    """
    energy = Energy(energy_response["infinityEnergy"])
    energy_without_year = Energy(
        {
            **energy_response["infinityEnergy"],
            "energyPeriods": [
                period
                for period in energy_response["infinityEnergy"]["energyPeriods"]
                if period["energyPeriodType"] != "year1"
            ],
        }
    )

    current_year = energy.current_year_measurements()

    assert current_year is not None
    assert current_year.as_dict()["gas"] == 25905
    assert energy_without_year.current_year_measurements() is None
    assert energy.as_dict()["periods"][0]["id"] == "day1"
    assert repr(energy) == str(energy.as_dict())
    assert str(current_year) == str(current_year.as_dict())


def test_energy_period_helpers_return_sensor_measurements(
    energy_response: dict[str, Any],
) -> None:
    """Look up sensor-facing energy values without raw payload access.

    Args:
        energy_response: Parsed energy fixture.
    """
    energy = Energy(energy_response["infinityEnergy"])

    daily = energy.measurement_for_period(EnergyPeriod.DAY_1)
    current_day = energy.current_day_measurements()
    monthly = energy.current_month_measurements()
    yearly = energy.current_year_measurements()

    assert daily is not None
    assert current_day is not None
    assert daily.as_dict() == current_day.as_dict()
    assert monthly is not None
    assert yearly is not None
    assert daily.value_for_metric(EnergyUsageMetric.GAS) == 397
    assert isinstance(daily.value_for_metric(EnergyUsageMetric.GAS), int)
    assert isinstance(daily.as_dict()["gas"], int)
    assert monthly.value_for_metric(EnergyUsageMetric.GAS) == 11012
    assert yearly.value_for_metric(EnergyUsageMetric.GAS) == 25905
    assert energy.value_for_period_metric(EnergyPeriod.DAY_1, EnergyUsageMetric.GAS) == 397
    assert energy.value_for_period_metric(EnergyPeriod.MONTH_1, "gas") == 11012
    assert energy.value_for_period_metric(EnergyPeriod.YEAR_1, "hp_heat") == 0
    assert energy.value_for_period_metric("missing", "gas") is None
    assert energy.value_for_period_metric(EnergyPeriod.YEAR_1, "unknown") is None
    assert yearly.value_for_metric("hp_heat") == 0
    assert yearly.value_for_metric("unknown") is None
    assert energy.measurement_for_period("missing") is None


def test_energy_measurements_preserve_fractional_usage_values(
    energy_response: dict[str, Any],
) -> None:
    """Preserve fractional Carrier energy readings for sensor consumers.

    Args:
        energy_response: Parsed energy fixture.
    """
    energy_payload = deepcopy(energy_response["infinityEnergy"])
    energy_payload["energyPeriods"][0]["coolingKwh"] = 0.9
    energy_payload["energyPeriods"][0]["gasKwh"] = 397.5

    energy = Energy(energy_payload)
    current_day = energy.current_day_measurements()

    assert current_day is not None
    assert current_day.cooling == 0.9
    assert isinstance(current_day.cooling, float)
    assert current_day.value_for_metric(EnergyUsageMetric.COOLING) == 0.9
    assert energy.value_for_period_metric(EnergyPeriod.DAY_1, EnergyUsageMetric.GAS) == 397.5
    assert current_day.as_dict()["cooling"] == 0.9


@pytest.mark.parametrize("invalid_value", ["nan", "inf", "1e999"])
def test_energy_measurements_reject_non_finite_usage_values(
    energy_response: dict[str, Any],
    invalid_value: str,
) -> None:
    """Reject non-finite energy readings instead of leaking invalid floats.

    Args:
        energy_response: Parsed energy fixture.
        invalid_value: Invalid energy value to parse.
    """
    energy_payload = deepcopy(energy_response["infinityEnergy"])
    energy_payload["energyPeriods"][0]["gasKwh"] = invalid_value

    energy = Energy(energy_payload)
    current_day = energy.current_day_measurements()

    assert current_day is not None
    assert current_day.gas is None
    assert current_day.value_for_metric(EnergyUsageMetric.GAS) is None
    assert current_day.as_dict()["gas"] is None


def test_energy_measurement_missing_metric_attribute_returns_none(
    energy_response: dict[str, Any],
) -> None:
    """Return None when a normalized metric attribute is unavailable.

    Args:
        energy_response: Parsed energy fixture.
    """
    energy = Energy(energy_response["infinityEnergy"])
    current_day = energy.current_day_measurements()

    assert current_day is not None
    del current_day.gas

    assert current_day.value_for_metric(EnergyUsageMetric.GAS) is None


def test_energy_enabled_usage_metrics_use_api_metric_vocabulary(
    energy_response: dict[str, Any],
) -> None:
    """Expose enabled usage metrics without caller-owned raw field maps.

    Args:
        energy_response: Parsed energy fixture.
    """
    energy = Energy(energy_response["infinityEnergy"])

    assert energy.enabled_usage_metrics() == (
        EnergyUsageMetric.COOLING,
        EnergyUsageMetric.GAS,
    )
    assert energy.is_usage_metric_enabled(EnergyUsageMetric.COOLING) is True
    assert energy.is_usage_metric_enabled("gas") is True
    assert energy.is_usage_metric_enabled(EnergyUsageMetric.ELECTRIC_HEAT) is False
    assert energy.is_usage_metric_enabled("unknown") is False


def test_energy_usage_metrics_expose_display_labels() -> None:
    """Expose human-readable labels for sensor names."""
    assert ENERGY_USAGE_METRIC_LABELS == {
        EnergyUsageMetric.COOLING: "Cooling",
        EnergyUsageMetric.ELECTRIC_HEAT: "Electric Heat",
        EnergyUsageMetric.FAN_GAS: "Fan Gas",
        EnergyUsageMetric.FAN: "Fan",
        EnergyUsageMetric.GAS: "Gas",
        EnergyUsageMetric.HP_HEAT: "Heat Pump Heat",
        EnergyUsageMetric.LOOP_PUMP: "Loop Pump",
        EnergyUsageMetric.REHEAT: "Reheat",
    }
    assert {metric.value: metric.label for metric in EnergyUsageMetric} == {
        "cooling": "Cooling",
        "hp_heat": "Heat Pump Heat",
        "fan": "Fan",
        "electric_heat": "Electric Heat",
        "reheat": "Reheat",
        "fan_gas": "Fan Gas",
        "gas": "Gas",
        "loop_pump": "Loop Pump",
    }


def test_status_modes_zone_conditioning_and_serialization(
    system_response: dict[str, Any],
) -> None:
    """Cover status mode mappings, zone conditioning mappings, and serialization.

    Args:
        system_response: Parsed systems fixture.
    """
    raw_status = system_response["infinitySystems"][0]["status"]
    status = Status(raw_status)

    heat_status = Status({**raw_status, "mode": "gasheat"})

    assert heat_status.mode_const == SystemModes.HEAT
    assert status.zones[0].zone_conditioning_const == SystemModes.HEAT
    assert status.zones[0].current_status_activity_type == ActivityTypes.WAKE
    assert status.zones[0].current_activity == ActivityTypes.WAKE
    assert status.zones[0].as_dict()["current_status_activity_type"] == "wake"
    assert "current_activity" not in status.zones[0].as_dict()
    assert status.zones[0].as_dict()["damper_position"] == status.zones[0].damper_position
    status.zones[0].current_activity = ActivityTypes.HOME
    # Read the zone again so mypy does not keep the narrowed pre-update type.
    updated_zone = status.zones[0]
    assert updated_zone.current_status_activity_type == ActivityTypes.HOME
    assert status.as_dict()["time_stamp"] == datetime(2025, 3, 3, 13, 42, 34, 328000, UTC)
    assert status.as_dict()["uv_lamp_level"] == 100
    assert status.outdoor_unit is not None
    assert status.outdoor_unit.as_dict() == {
        "type": "ac2stgeverest",
        "operational_status": "off",
        "lockout_active": False,
    }
    idu_without_airflow = {key: value for key, value in raw_status["idu"].items() if key != "cfm"}
    odu_with_airflow = Status(
        {
            **raw_status,
            "idu": idu_without_airflow,
            "odu": {**raw_status["odu"], "iducfm": "482"},
        }
    )
    assert odu_with_airflow.outdoor_unit is not None
    assert odu_with_airflow.outdoor_unit.airflow_cfm is None
    assert "airflow_cfm" not in odu_with_airflow.outdoor_unit.as_dict()
    assert odu_with_airflow.indoor_unit is not None
    assert odu_with_airflow.indoor_unit.airflow_cfm == 482
    assert odu_with_airflow.indoor_unit.as_dict()["airflow_cfm"] == 482
    assert odu_with_airflow.airflow_cfm == 482
    assert odu_with_airflow.as_dict()["airflow_cfm"] == 482
    assert status.indoor_unit is not None
    indoor_unit_data = status.indoor_unit.as_dict()
    assert indoor_unit_data == {
        "type": "furnace2stg",
        "operational_status": "low",
        "airflow_cfm": 1239,
        "static_pressure": pytest.approx(1.399999976158142),
        "blower_rpm": 1224,
        "lockout_active": True,
    }
    assert StatusUnit({"lockactive": True}).lockout_active is True
    assert StatusUnit({"lockoutactive": False}).lockout_active is False
    assert StatusUnit({"opstat": "off"}).lockout_active is None
    assert StatusUnit({"lockactive": "active"}).lockout_active is True
    assert repr(status.zones[0]) == str(status.zones[0].as_dict())

    cool_zone = StatusZone({**raw_status["zones"][0], "zoneconditioning": "active_cool"})
    idle_zone = StatusZone({**raw_status["zones"][0], "zoneconditioning": "idle"})
    unknown_zone = StatusZone({**raw_status["zones"][0], "zoneconditioning": "unknown"})
    cool_status = Status({**raw_status, "mode": "dehumidify"})
    unknown_status = Status({**raw_status, "mode": "fanonly"})

    assert cool_zone.zone_conditioning_const == SystemModes.COOL
    assert idle_zone.zone_conditioning_const == SystemModes.OFF
    assert cool_status.mode_const == SystemModes.COOL
    with pytest.raises(ValueError, match="Unknown conditioning: unknown"):
        _ = unknown_zone.zone_conditioning_const
    with pytest.raises(ValueError, match="Unknown mode: fanonly"):
        _ = unknown_status.mode_const


@pytest.mark.parametrize(
    ("utc_time", "expected"),
    [
        ("2025-03-03T13:42:34.328Z", datetime(2025, 3, 3, 13, 42, 34, 328000, UTC)),
        ("2026-09-22T18:42:50.000Z", datetime(2026, 9, 22, 18, 42, 50, tzinfo=UTC)),
        ("2025-03-03T13:42:34Z", datetime(2025, 3, 3, 13, 42, 34, tzinfo=UTC)),
        ("2025-03-03T13:42:34.302301+00:00", datetime(2025, 3, 3, 13, 42, 34, 302301, UTC)),
    ],
)
def test_status_time_stamp_parses_carrier_and_websocket_utc_formats(
    system_response: dict[str, Any], utc_time: str, expected: datetime
) -> None:
    """Parse Carrier ``Z`` timestamps and the websocket updater's ``+00:00`` form as UTC.

    Args:
        system_response: The parsed systems response fixture.
        utc_time: Raw ``utcTime`` value.
        expected: The timezone-aware datetime it should parse to.
    """
    status_raw = deepcopy(system_response["infinitySystems"][0]["status"])
    status_raw["utcTime"] = utc_time

    time_stamp = Status(status_raw).time_stamp

    assert time_stamp == expected
    assert time_stamp is not None
    assert time_stamp.utcoffset() == timedelta(0)


@pytest.mark.parametrize("utc_time", [None, "N/A", "", {}, "yesterday"])
def test_status_without_a_readable_utc_time_still_builds(
    system_response: dict[str, Any], utc_time: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """A missing, placeholder or non-ISO ``utcTime`` leaves only the timestamp unknown.

    Args:
        system_response: The parsed systems response fixture.
        utc_time: Raw ``utcTime`` value Carrier might send.
        caplog: Captures log records.
    """
    status_raw = deepcopy(system_response["infinitySystems"][0]["status"])
    status_raw["utcTime"] = utc_time

    with caplog.at_level(logging.DEBUG):
        status = Status(status_raw)

    assert status.time_stamp is None
    assert status.zones
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


@pytest.mark.parametrize("zones", [None, {}, "N/A"])
def test_status_and_config_without_a_zone_list_have_no_zones(
    system_response: dict[str, Any],
    zones: Any,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``zones`` value that isn't a list reads as no zones, warning once per field.

    Args:
        system_response: The parsed systems response fixture.
        zones: Raw ``zones`` value Carrier might send.
        caplog: Captures log records.
        monkeypatch: Resets the once-per-process report set.
    """
    monkeypatch.setattr(carrier_api.util, "_REPORTED_MISSING_LISTS", set())
    raw_system = deepcopy(system_response["infinitySystems"][0])
    raw_system["status"]["zones"] = zones
    raw_system["config"]["zones"] = zones

    with caplog.at_level(logging.WARNING, logger="carrier_api.util"):
        for _ in range(2):
            status = Status(raw_system["status"])
            config = Config(raw_system["config"])

    assert status.zones == []
    assert config.zones == []
    assert status.as_dict()["zones"] == []
    warnings = [record.getMessage() for record in caplog.records]
    assert [message.split(" without")[0] for message in warnings] == [
        "Carrier sent status.zones",
        "Carrier sent config.zones",
    ]


def test_ventilation_speeds_is_exported_from_package() -> None:
    """Expose ``VentilationSpeeds`` for ``set_ventilation`` callers."""
    assert carrier_api.VentilationSpeeds.LOW.value == "low"
    assert carrier_api.VentilationSpeeds.HIGH.value == "high"


@pytest.mark.parametrize(
    "reported",
    # Values Carrier reported for ventspdhtg from a thermostat set to auto
    # (low/med/high) and manual (high, med, low 100/75/50/25 % of the hour).
    ["low", "med", "high", "low100", "low75", "low50", "low25"],
)
def test_ventilation_speeds_cover_every_reported_value(reported: str) -> None:
    """Map every ventilator value Carrier reports to a ``VentilationSpeeds`` member.

    Args:
        reported: A ``ventspdhtg`` / ``ventspdclg`` value from Carrier.
    """
    assert carrier_api.VentilationSpeeds(reported).value == reported


def test_config_ventilation_keeps_a_manual_value_as_reported() -> None:
    """Keep a manual-mode value such as ``low25`` as Carrier sent it."""
    ventilation = ConfigVentilation(
        {"venthtg": "manual", "ventspdhtg": "low25", "ventclg": "auto", "ventspdclg": "med"}
    )

    assert ventilation.heating == "manual"
    assert ventilation.heating_speed == "low25"
    assert ventilation.cooling_speed == "med"


def test_heat_source_types_is_exported_from_package() -> None:
    """Expose ``HeatSourceTypes`` for ``set_heat_source`` callers."""
    assert carrier_api.HeatSourceTypes is HeatSourceTypes
    assert "HeatSourceTypes" in carrier_api.__all__


def test_config_schedule_branches_and_serialization(system_response: dict[str, Any]) -> None:
    """Cover config activity lookup, schedule branches, and serialization.

    Args:
        system_response: Parsed systems fixture.
    """
    raw_config = deepcopy(system_response["infinitySystems"][0]["config"])
    zone_json = raw_config["zones"][0]
    vacation_json = {
        "type": "vacation",
        "clsp": raw_config["vacmaxt"],
        "htsp": raw_config["vacmint"],
        "fan": raw_config["vacfan"],
    }
    zone = ConfigZone(zone_json, vacation_json)
    held_zone = ConfigZone({**zone_json, "hold": "on", "holdActivity": "manual"}, vacation_json)
    config = Config(raw_config)

    assert active_schedule_periods(
        [
            {"enabled": "off", "time": "00:00"},
            {"enabled": "on", "time": "08:00"},
        ]
    ) == [{"enabled": "on", "time": "08:00"}]
    assert isinstance(zone.find_activity(ActivityTypes.HOME), ConfigZoneActivity)
    assert zone.find_activity(ActivityTypes.VACATION) is not None
    assert zone.find_activity(ActivityTypes.MANUAL) is not None
    assert zone.today_active_periods()
    assert zone.yesterday_active_periods()
    assert zone.current_scheduled_activity() is not None
    assert zone.current_activity() is zone.current_scheduled_activity()
    assert held_zone.current_scheduled_activity() is held_zone.find_activity(ActivityTypes.MANUAL)
    assert zone.next_activity_time() is not None
    assert config.humidifier_heat_target == 35
    assert config.as_dict()["zones"][0]["activities"][-1]["type"] == "vacation"
    assert config.as_dict()["zones"][0]["current_activity"]["from_status"] is None
    config_dict = config.as_dict()
    assert config_dict["etag"] == config.etag
    assert config_dict["fuel_type"] == config.fuel_type
    assert config_dict["gas_unit"] == config.gas_unit
    assert config_dict["vacation_enabled"] == config.vacation_enabled
    assert config_dict["uv_enabled"] == config.uv_enabled
    assert config_dict["humidifier_enabled"] == config.humidifier_enabled
    assert config_dict["humidifier_heat_target"] == 35
    assert config_dict["ventilator_enabled"] == config.ventilator_enabled
    for key in ("home_ventilation", "away_ventilation", "vacation_ventilation"):
        ventilation = getattr(config, key)
        assert config_dict[key] == (ventilation.as_dict() if ventilation else None)
    assert repr(config) == str(config.as_dict())
    assert str(zone) == str(zone.as_dict())


def test_config_zone_current_activity_from_status_uses_api_reported_profile(
    system_response: dict[str, Any],
) -> None:
    """Resolve the current activity profile from Carrier status data.

    Args:
        system_response: Parsed systems fixture.
    """
    raw_system = system_response["infinitySystems"][0]
    config = Config(raw_system["config"])
    status = Status(raw_system["status"])
    zone = config.zones[0]
    status_zone = status.zones[0]

    current_status_activity = zone.current_status_activity(status_zone)

    assert current_status_activity is not None
    current_scheduled_activity = zone.current_scheduled_activity()
    assert current_scheduled_activity is not None
    assert current_status_activity.type == ActivityTypes.WAKE
    assert current_status_activity is zone.find_activity(ActivityTypes.WAKE)
    assert zone.as_dict(status_zone)["current_activity"] == {
        "from_schedule": current_scheduled_activity.as_dict(),
        "from_status": current_status_activity.as_dict(),
    }


def test_config_zone_current_activity_from_status_uses_status_when_config_hold_lags(
    system_response: dict[str, Any],
) -> None:
    """Resolve status activity from status data even when config hold state lags.

    Args:
        system_response: Parsed systems fixture.
    """
    raw_system = system_response["infinitySystems"][0]
    raw_config = deepcopy(raw_system["config"])
    raw_status = deepcopy(raw_system["status"])
    raw_config["zones"][0]["hold"] = "on"
    raw_config["zones"][0]["holdActivity"] = "manual"
    raw_status["zones"][0]["currentActivity"] = "wake"
    config = Config(raw_config)
    status = Status(raw_status)
    zone = config.zones[0]

    current_status_activity = zone.current_status_activity(status.zones[0])

    assert current_status_activity is not None
    assert current_status_activity.type == ActivityTypes.WAKE


def test_config_zone_current_activity_from_status_returns_none_for_missing_profile(
    system_response: dict[str, Any],
) -> None:
    """Return no profile when Carrier reports an activity not present in config.

    Args:
        system_response: Parsed systems fixture.
    """
    raw_system = system_response["infinitySystems"][0]
    raw_config = deepcopy(raw_system["config"])
    raw_status = deepcopy(raw_system["status"])
    raw_config["zones"][0]["activities"] = [
        activity for activity in raw_config["zones"][0]["activities"] if activity["type"] != "wake"
    ]
    config = Config(raw_config)
    status = Status(raw_status)

    assert config.zones[0].current_status_activity(status.zones[0]) is None


def test_config_zone_current_activity_from_status_returns_none_for_wrong_zone(
    system_response: dict[str, Any],
) -> None:
    """Return no profile when the supplied status belongs to another zone.

    Args:
        system_response: Parsed systems fixture.
    """
    raw_system = system_response["infinitySystems"][0]
    config = Config(raw_system["config"])
    wrong_status_zone = StatusZone(
        {
            **raw_system["status"]["zones"][0],
            "id": "2",
            "enabled": "on",
            "currentActivity": "wake",
        }
    )

    assert config.zones[0].current_status_activity(wrong_status_zone) is None
    assert config.zones[0].as_dict(wrong_status_zone)["current_activity"]["from_status"] is None


def test_config_next_activity_time_returns_none_when_today_and_tomorrow_are_disabled() -> None:
    """Return no next activity time when today and tomorrow have no enabled periods."""
    zone = ConfigZone(
        zone_json={
            "id": "1",
            "name": "Zone 1",
            "holdActivity": "home",
            "hold": "off",
            "otmr": None,
            "occEnabled": "off",
            "activities": [
                {
                    "type": "home",
                    "id": "1",
                    "fan": "low",
                    "htsp": "68",
                    "clsp": "72",
                }
            ],
            "program": {
                "day": [
                    {
                        "period": [
                            {
                                "enabled": "off",
                                "time": "00:00",
                                "activity": "home",
                            }
                        ]
                    }
                    for _ in range(7)
                ]
            },
        },
        vacation_json={
            "type": "vacation",
            "fan": None,
            "htsp": None,
            "clsp": None,
        },
    )

    assert zone.next_activity_time() is None


def test_system_as_dict_uses_nested_model_dictionaries(
    systems: list[System],
) -> None:
    """Serialize system aggregates with nested model dictionaries.

    Args:
        systems: Prepared system fixture models.
    """
    system = systems[0]

    assert system.as_dict()["profile"] == system.profile.as_dict()
    assert system.as_dict()["status"] == system.status.as_dict()
    assert system.as_dict()["config"] == system.config.as_dict(system.status.zones)
    assert system.as_dict()["energy"] == system.energy.as_dict()
    assert (
        system.as_dict()["config"]["zones"][0]["current_activity"]["from_status"]["type"] == "wake"
    )
    assert repr(system) == str(system.as_dict())


def test_system_reports_supported_hvac_capabilities_from_equipment_and_config(
    systems: list[System],
) -> None:
    """Expose supported heat, cool, and fan controls from best-known raw data.

    Args:
        systems: Prepared system fixture models.
    """
    system = systems[0]

    assert system.supports_heat()
    assert system.supports_cool()
    assert system.supports_fan()
    assert system.supported_hvac_capabilities() == {
        "heat": True,
        "cool": True,
        "fan": True,
    }
    assert system.as_dict()["supported_hvac_capabilities"] == {
        "heat": True,
        "cool": True,
        "fan": True,
    }


def test_system_hvac_capabilities_ignore_profile_equipment_strings(
    system_response: dict[str, Any],
    energy_response: dict[str, Any],
) -> None:
    """Avoid reporting support from unsupported profile strings.

    Args:
        system_response: Parsed systems fixture.
        energy_response: Parsed energy fixture.
    """
    raw_system = deepcopy(system_response["infinitySystems"][0])
    raw_system["profile"]["idutype"] = "unknown"
    raw_system["profile"]["idusource"] = "gas"
    raw_system["profile"]["odutype"] = "unknown"
    raw_system["config"]["cfgfan"] = "off"
    raw_energy = deepcopy(energy_response["infinityEnergy"])
    for energy_config in raw_energy["energyConfig"].values():
        if isinstance(energy_config, dict):
            energy_config["display"] = False
            energy_config["enabled"] = False
    system = System(
        Profile(raw_system["profile"]),
        Status(raw_system["status"]),
        Config(raw_system["config"]),
        Energy(raw_energy),
    )

    assert system.supported_hvac_capabilities() == {
        "heat": False,
        "cool": False,
        "fan": False,
    }


@pytest.mark.parametrize(
    ("outdoor_unit_type", "expected_capabilities"),
    [
        ("multistghp", {"heat": True, "cool": True, "fan": False}),
        ("MultiStgHp ", {"heat": True, "cool": True, "fan": False}),
        ("multistgac", {"heat": False, "cool": True, "fan": False}),
        ("ac2stg", {"heat": False, "cool": True, "fan": False}),
        ("AC2STG", {"heat": False, "cool": True, "fan": False}),
        ("varcaphp", {"heat": True, "cool": True, "fan": False}),
        ("ac1stg", {"heat": False, "cool": True, "fan": False}),
        ("varcapac", {"heat": False, "cool": True, "fan": False}),
    ],
)
def test_system_hvac_capabilities_use_known_outdoor_unit_types(
    system_response: dict[str, Any],
    energy_response: dict[str, Any],
    outdoor_unit_type: str,
    expected_capabilities: dict[str, bool],
) -> None:
    """Supplement energy flags with known outdoor unit capability hints.

    Args:
        system_response: Parsed systems fixture.
        energy_response: Parsed energy fixture.
        outdoor_unit_type: Outdoor unit type to test.
        expected_capabilities: Expected capability map for the equipment type.
    """
    raw_system = deepcopy(system_response["infinitySystems"][0])
    raw_system["profile"]["idutype"] = "unknown"
    raw_system["profile"]["odutype"] = outdoor_unit_type
    raw_system["config"]["cfgfan"] = "off"
    raw_energy = deepcopy(energy_response["infinityEnergy"])
    for energy_config in raw_energy["energyConfig"].values():
        if isinstance(energy_config, dict):
            energy_config["display"] = False
            energy_config["enabled"] = False
    system = System(
        Profile(raw_system["profile"]),
        Status(raw_system["status"]),
        Config(raw_system["config"]),
        Energy(raw_energy),
    )

    assert system.supported_hvac_capabilities() == expected_capabilities


@pytest.mark.parametrize(
    ("indoor_unit_type", "fan_enabled", "expected_capabilities"),
    [
        ("furnace", False, {"heat": True, "cool": False, "fan": False}),
        ("Furnace", False, {"heat": True, "cool": False, "fan": False}),
        ("furnace ", False, {"heat": True, "cool": False, "fan": False}),
        ("fancoil", None, {"heat": False, "cool": False, "fan": True}),
        ("Fancoil ", None, {"heat": False, "cool": False, "fan": True}),
    ],
)
def test_system_hvac_capabilities_use_known_indoor_unit_types(
    system_response: dict[str, Any],
    energy_response: dict[str, Any],
    indoor_unit_type: str,
    fan_enabled: bool | None,
    expected_capabilities: dict[str, bool],
) -> None:
    """Supplement energy flags with known indoor unit capability hints.

    Args:
        system_response: Parsed systems fixture.
        energy_response: Parsed energy fixture.
        indoor_unit_type: Indoor unit type to test.
        fan_enabled: Optional config fan flag override used to exercise fallback.
        expected_capabilities: Expected capability map for the equipment type.
    """
    raw_system = deepcopy(system_response["infinitySystems"][0])
    raw_system["profile"]["idutype"] = indoor_unit_type
    raw_system["profile"]["odutype"] = "unknown"
    raw_system["config"]["cfgfan"] = fan_enabled
    raw_energy = deepcopy(energy_response["infinityEnergy"])
    for energy_config in raw_energy["energyConfig"].values():
        if isinstance(energy_config, dict):
            energy_config["display"] = False
            energy_config["enabled"] = False
    system = System(
        Profile(raw_system["profile"]),
        Status(raw_system["status"]),
        Config(raw_system["config"]),
        Energy(raw_energy),
    )

    assert system.supported_hvac_capabilities() == expected_capabilities


@pytest.mark.parametrize("indoor_unit_source", ["hydronic", "Hydronic "])
def test_system_hvac_capabilities_treat_hydronic_indoor_source_as_heat(
    system_response: dict[str, Any],
    energy_response: dict[str, Any],
    indoor_unit_source: str,
) -> None:
    """Report heat for a fan coil heated by a hydronic source.

    Mirrors an ICP Ion System Control (SYST0101CW) profile: a fan coil with a
    hydronic heat source and a single-stage AC, with every heating energy flag
    hidden or disabled.

    Args:
        system_response: Parsed systems fixture.
        energy_response: Parsed energy fixture.
        indoor_unit_source: Indoor heat source to test.
    """
    raw_system = deepcopy(system_response["infinitySystems"][0])
    raw_system["profile"]["idutype"] = "fancoil"
    raw_system["profile"]["idusource"] = indoor_unit_source
    raw_system["profile"]["odutype"] = "ac1stg"
    raw_system["config"]["cfgfan"] = None
    raw_energy = deepcopy(energy_response["infinityEnergy"])
    for energy_config in raw_energy["energyConfig"].values():
        if isinstance(energy_config, dict):
            energy_config["display"] = False
            energy_config["enabled"] = False
    system = System(
        Profile(raw_system["profile"]),
        Status(raw_system["status"]),
        Config(raw_system["config"]),
        Energy(raw_energy),
    )

    assert system.supported_hvac_capabilities() == {
        "heat": True,
        "cool": True,
        "fan": True,
    }


def test_system_hvac_capabilities_do_not_let_activity_fan_override_cfgfan_off(
    systems: list[System],
) -> None:
    """Treat cfgfan as authoritative when Carrier provides that flag.

    Args:
        systems: Prepared system fixture models.
    """
    system = systems[0]
    system.config.fan_enabled = False
    system.energy.fan = True
    system.energy.fan_gas = True

    assert not system.supports_fan()
    assert not system.supported_hvac_capabilities()["fan"]


def test_system_hvac_capabilities_fall_back_to_energy_fan_flags(
    systems: list[System],
) -> None:
    """Use energy fan flags when cfgfan is absent.

    Args:
        systems: Prepared system fixture models.
    """
    system = systems[0]
    system.config.fan_enabled = None
    system.energy.fan = False
    system.energy.fan_gas = False

    assert not system.supports_fan()

    system.energy.fan = True

    assert system.supports_fan()
    assert system.supported_hvac_capabilities()["fan"]


def test_safely_get_json_value_handles_nested_lists_none_and_cast_failures() -> None:
    """Resolve nested JSON paths and return None for unsupported paths or casts."""
    payload = {"items": [{"value": "42"}, {"value": "none"}, {"value": "bad"}]}

    assert safely_get_json_value(payload, "items.0.value", int) == 42
    assert safely_get_json_value(payload, "items.1.value", int) is None
    assert safely_get_json_value(payload, "items.2.value", int) is None
    assert safely_get_json_value(payload, "items.9.value") is None
    assert safely_get_json_value([], "missing") is None


def test_safely_get_json_value_unwraps_single_value_objects() -> None:
    """Unwrap Carrier's ``{"_": value}`` and self-named single-value objects."""
    payload = {
        "blwrpm": {"_": "450"},
        "aclinecurrent": {"aclinecurrent": "2.1"},
        "opstat": {"_": "none"},
    }

    assert safely_get_json_value(payload, "blwrpm", int) == 450
    assert safely_get_json_value(payload, "blwrpm") == "450"
    assert safely_get_json_value(payload, "aclinecurrent", float) == 2.1
    assert safely_get_json_value(payload, "opstat") is None


@pytest.mark.parametrize(
    ("payload", "key", "cast", "expected"),
    [
        # Shapes seen in live diagnostic-device-info data from an Infinity heat pump.
        (
            {
                "dischargepressure": {
                    "attr": "unit",
                    "attr_value": "PSI",
                    "dischargepressure": "154",
                }
            },
            "dischargepressure",
            float,
            154.0,
        ),
        (
            {"outdoorfanrpm": {"attr": "unit", "attr_value": "RPM", "outdoorfanrpm": "0"}},
            "outdoorfanrpm",
            int,
            0,
        ),
        ({"dcbusvoltage": {"_": "335.2", "dcbusvoltage": "335.2"}}, "dcbusvoltage", float, 335.2),
        (
            {
                "ipmtemperature": {
                    "_": "41",
                    "ipmtemperature": "41",
                    "attr": "unit",
                    "attr_value": "F",
                }
            },
            "ipmtemperature",
            float,
            41.0,
        ),
        (
            {"outdoorfanrpm": {"_": "390", "attr": "unit", "attr_value": "RPM"}},
            "outdoorfanrpm",
            int,
            390,
        ),
        ({"inducerrpm": {"_": "2720", "attr": "unit"}}, "inducerrpm", int, 2720),
        (
            {"exvposvi": {"attr": "unit", "attr_value": "%", "exvposvi": "N/A"}},
            "exvposvi",
            None,
            "N/A",
        ),
        (
            {"odu": {"aclinecurrent": {"attr": "unit", "attr_value": "A", "aclinecurrent": "5.5"}}},
            "odu.aclinecurrent",
            float,
            5.5,
        ),
    ],
)
def test_safely_get_json_value_unwraps_attribute_tagged_values(
    payload: dict[str, Any], key: str, cast: Any, expected: Any
) -> None:
    """Unwrap a field's own key when it only sits next to wrapper metadata.

    Args:
        payload: Raw JSON fragment as Carrier sends it.
        key: Dot-separated lookup path.
        cast: Optional cast to apply.
        expected: The unwrapped (and cast) value.
    """
    assert safely_get_json_value(payload, key, cast) == expected


@pytest.mark.parametrize(
    "wrapped",
    [
        {"dischargepressure": "154", "other": "1"},
        {"attr": "unit", "attr_value": "PSI"},
        {"min": 400, "max": 600},
    ],
)
def test_safely_get_json_value_leaves_other_objects_alone(wrapped: dict[str, Any]) -> None:
    """Keep objects that are not a wrapped scalar of the requested field.

    Args:
        wrapped: An object that must be returned unchanged.
    """
    assert safely_get_json_value({"dischargepressure": wrapped}, "dischargepressure") == wrapped


def test_safely_get_json_value_returns_none_when_cast_raises_type_error() -> None:
    """Return None rather than raising when a value's type cannot be cast."""
    payload = {"cfm": {"min": 400, "max": 600}, "linevolt": ["249"]}

    assert safely_get_json_value(payload, "cfm", int) is None
    assert safely_get_json_value(payload, "linevolt", int) is None


def test_status_reads_wrapped_unit_values() -> None:
    """Build unit readings from wrapped values instead of failing the status."""
    status = Status(
        {
            "cfgem": "F",
            "utcTime": "2026-09-22T18:42:50.000Z",
            "zones": [],
            "idu": {"blwrpm": {"_": "450"}, "cfm": {"cfm": "400"}},
            "odu": {"linevolt": {"_": "249"}},
        }
    )

    assert status.blower_rpm == 450
    assert status.airflow_cfm == 400
    assert status.outdoor_unit is not None
    assert status.outdoor_unit.line_voltage == 249


def test_status_reads_underscore_values_tagged_with_units() -> None:
    """Unwrap ``_`` values that sit next to unit tags instead of logging cast errors."""
    status = Status(
        {
            "cfgem": "F",
            "utcTime": "2026-12-18T01:51:41.321Z",
            "zones": [],
            "idu": {"inducerrpm": {"_": "2720", "attr": "unit", "attr_value": "RPM"}},
            "odu": {
                "outdoorfanrpm": {"_": "390", "attr": "unit", "attr_value": "RPM"},
                "exvpos": {"_": "25", "attr": "unit", "attr_value": "%"},
            },
        }
    )

    assert status.indoor_unit is not None
    assert status.indoor_unit.inducer_rpm == 2720
    assert status.outdoor_unit is not None
    assert status.outdoor_unit.outdoor_fan_rpm == 390
    assert status.outdoor_unit.expansion_valve_position == 25


@pytest.mark.parametrize(
    "no_value",
    [
        # dahlb/ha_carrier#533: Carrier sends these when it has no reading.
        {},
        {"$": {"unit": "RPM"}},
        {"attr": "unit", "attr_value": "RPM"},
        "N/A",
        "n/a",
        # A unit that does not report a field can get an empty string from GraphQL.
        "",
        "  ",
    ],
)
def test_safely_get_json_value_reads_no_value_placeholders_as_none_without_logging(
    caplog: pytest.LogCaptureFixture, no_value: Any
) -> None:
    """Resolve Carrier's no-value placeholders to None instead of logging cast errors.

    Args:
        caplog: Pytest log capture fixture.
        no_value: A placeholder Carrier sends for a reading it does not have.
    """
    payload = {"odu": {"outdoorfanrpm": no_value}}

    with caplog.at_level(logging.DEBUG, logger="carrier_api.util"):
        assert safely_get_json_value(payload, "odu.outdoorfanrpm", int) is None

    assert "Unable to cast" not in caplog.text


@pytest.mark.parametrize(
    ("wrapped", "expected"),
    [
        ({"_": "390", "$": {"unit": "RPM"}}, 390),
        ({"outdoorfanrpm": "390", "$": {"unit": "RPM"}}, 390),
    ],
)
def test_safely_get_json_value_unwraps_values_with_a_dollar_unit_tag(
    wrapped: dict[str, Any], expected: int
) -> None:
    """Unwrap a value whose unit sits under ``$``.

    Args:
        wrapped: The wrapped reading.
        expected: The unwrapped, cast value.
    """
    assert safely_get_json_value({"outdoorfanrpm": wrapped}, "outdoorfanrpm", int) == expected


def test_safely_get_json_value_keeps_objects_when_no_cast_is_requested() -> None:
    """Return empty and tag-only objects unchanged when the caller reads an object."""
    payload = {"empty": {}, "tagged": {"$": {"unit": "RPM"}}}

    assert safely_get_json_value(payload, "empty") == {}
    assert safely_get_json_value(payload, "tagged") == {"$": {"unit": "RPM"}}


def test_outdoor_unit_reading_becomes_unavailable_when_carrier_sends_no_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Report no fan speed, quietly, when Carrier sends an empty or unit-only reading.

    Args:
        caplog: Pytest log capture fixture.
    """
    with caplog.at_level(logging.ERROR, logger="carrier_api.util"):
        empty = StatusUnit({"outdoorfanrpm": {}, "dischargesuperheat": {}, "dcbusvoltage": {}})
        unit_only = StatusUnit({"outdoorfanrpm": {"$": {"unit": "RPM"}}})

    assert empty.outdoor_fan_rpm is None
    assert empty.discharge_superheat is None
    assert empty.dc_bus_voltage is None
    assert unit_only.outdoor_fan_rpm is None
    assert caplog.text == ""


def test_blank_graphql_readings_are_no_value_without_logging(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Read blank strings from the GraphQL status as no reading, quietly.

    GraphQL returns these readings as strings; a unit that does not report one
    can return ``""``. Because ``Status`` is rebuilt from the stored payload on
    every websocket message, a logged cast error would repeat with each one.

    Args:
        caplog: Pytest log capture fixture.
    """
    with caplog.at_level(logging.ERROR, logger="carrier_api.util"):
        unit = StatusUnit(
            {"comprpm": "", "suctpress": "", "oducoiltmp": " ", "exvpos": "", "linevolt": ""}
        )

    assert unit.as_dict() == {}
    assert caplog.text == ""


def test_safely_get_json_value_logs_key_when_cast_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Name the field, cast and value when a value cannot be cast.

    Args:
        caplog: Pytest log capture fixture.
    """
    payload = {"odu": {"exvpos": {"min": 0, "max": 100}}}

    with caplog.at_level(logging.ERROR, logger="carrier_api.util"):
        assert safely_get_json_value(payload, "odu.exvpos", int) is None

    assert "Unable to cast JSON value for odu.exvpos with int: {'min': 0, 'max': 100}" in (
        caplog.text
    )


def test_activity_and_fan_string_representations() -> None:
    """Serialize standalone config activity values."""
    activity = ConfigZoneActivity(
        {
            "type": "home",
            "id": "activity-1",
            "fan": "med",
            "htsp": "70",
            "clsp": "76",
        }
    )

    assert activity.type == ActivityTypes.HOME
    assert activity.fan == FanModes.MED
    assert activity.as_dict() == {
        "api_id": "activity-1",
        "type": "home",
        "fan": "med",
        "heat_set_point": 70.0,
        "cool_set_point": 76.0,
    }
    assert repr(activity) == str(activity.as_dict())


def test_outdoor_unit_maps_diagnostic_refrigerant_and_electrical_readings(
    system_response: dict[str, Any],
) -> None:
    """Map the outdoor unit readings that arrive in diagnostic messages.

    Args:
        system_response: Parsed systems fixture.
    """
    raw_status = system_response["infinitySystems"][0]["status"]
    status = Status(
        {
            **raw_status,
            "odu": {
                **raw_status["odu"],
                "oducoiltmp": 76,
                "dischargetmp": 140,
                "suctpress": 193,
                "sucttemp": 78,
                "suctsupheat": 4.65234375,
                "linevolt": 246,
            },
        }
    )

    outdoor_unit = status.outdoor_unit
    assert outdoor_unit is not None
    assert outdoor_unit.outdoor_coil_temperature == 76
    assert outdoor_unit.discharge_temperature == 140
    assert outdoor_unit.suction_pressure == 193
    assert outdoor_unit.suction_temperature == 78
    assert outdoor_unit.suction_superheat == 4.65234375
    assert outdoor_unit.line_voltage == 246
    assert outdoor_unit.as_dict() == {
        "type": "ac2stgeverest",
        "operational_status": "off",
        "outdoor_coil_temperature": 76,
        "discharge_temperature": 140,
        "suction_pressure": 193,
        "suction_temperature": 78,
        "suction_superheat": 4.65234375,
        "line_voltage": 246,
        "lockout_active": False,
    }


def test_unit_readings_are_absent_until_a_diagnostic_message_supplies_them(
    system_response: dict[str, Any],
) -> None:
    """Omit the diagnostic readings while the payload does not carry them.

    Args:
        system_response: Parsed systems fixture.
    """
    status = Status(system_response["infinitySystems"][0]["status"])

    outdoor_unit = status.outdoor_unit
    assert outdoor_unit is not None
    assert outdoor_unit.suction_pressure is None
    assert outdoor_unit.line_voltage is None
    for key in (
        "outdoor_coil_temperature",
        "discharge_temperature",
        "suction_pressure",
        "suction_temperature",
        "suction_superheat",
        "line_voltage",
        "line_current",
        "discharge_pressure",
        "discharge_superheat",
        "outdoor_fan_rpm",
        "expansion_valve_position",
        "dc_bus_voltage",
        "inverter_temperature",
        "pfc_temperature",
        "operating_mode",
    ):
        assert key not in outdoor_unit.as_dict()


def test_unit_readings_are_cast_from_carrier_string_values(
    system_response: dict[str, Any],
) -> None:
    """Cast readings that Carrier reports as strings rather than numbers.

    Args:
        system_response: Parsed systems fixture.
    """
    raw_status = system_response["infinitySystems"][0]["status"]
    status = Status(
        {**raw_status, "odu": {**raw_status["odu"], "suctpress": "193", "linevolt": "246"}}
    )

    outdoor_unit = status.outdoor_unit
    assert outdoor_unit is not None
    assert outdoor_unit.suction_pressure == 193.0
    assert outdoor_unit.line_voltage == 246


def test_status_reads_unit_readings_and_damper_position_from_graphql_strings(
    system_response: dict[str, Any],
) -> None:
    """Parse the readings ``getInfinitySystems`` returns, all as strings.

    The GraphQL schema types every unit and zone reading as ``String``; the
    values are from a live response, except the blower rpm and static pressure.

    Args:
        system_response: Parsed systems fixture.
    """
    raw_status = system_response["infinitySystems"][0]["status"]
    status = Status(
        {
            **raw_status,
            "odu": {
                **raw_status["odu"],
                "opmode": "heating",
                "oducoiltmp": "35",
                "linevolt": "238",
                "comprpm": "2400",
                "suctpress": "100",
                "sucttemp": "34",
                "suctsupheat": "0",
                "dischargetmp": "102",
                "exvpos": "25",
                "blwrpm": "540",
                "statpress": "0.35",
            },
            "zones": [
                {**raw_status["zones"][0], "damperposition": "15"},
                # A second, enabled zone with its damper closed (0 must not read as missing).
                {**raw_status["zones"][1], "enabled": "on", "damperposition": "0"},
            ],
        }
    )

    outdoor_unit = status.outdoor_unit
    assert outdoor_unit is not None
    assert outdoor_unit.operating_mode == "heating"
    assert outdoor_unit.outdoor_coil_temperature == 35.0
    assert outdoor_unit.line_voltage == 238
    assert outdoor_unit.compressor_rpm == 2400
    assert outdoor_unit.suction_pressure == 100.0
    assert outdoor_unit.suction_temperature == 34.0
    assert outdoor_unit.suction_superheat == 0.0
    assert outdoor_unit.discharge_temperature == 102.0
    assert outdoor_unit.expansion_valve_position == 25
    assert outdoor_unit.blower_rpm == 540
    assert outdoor_unit.static_pressure == 0.35
    # The system-level readings stay those of the indoor unit.
    assert status.blower_rpm == 1224
    assert status.static_pressure == pytest.approx(1.4)
    assert [zone.damper_position for zone in status.zones] == [15, 0]


@pytest.mark.parametrize(
    ("zone_values", "expected"),
    [
        ({"occupancy": "occupied"}, True),
        ({"occupancy": "unoccupied"}, False),
        ({"occupancy": None}, None),
        ({"occupancy": "None"}, None),
        ({}, None),
    ],
)
def test_status_zone_reads_missing_occupancy_as_unknown(
    zone_values: dict[str, Any], expected: bool | None
) -> None:
    """Tell a zone without an occupancy reading from an unoccupied one.

    Args:
        zone_values: Raw zone fragment as Carrier may send it.
        expected: Expected occupancy.
    """
    zone = StatusZone({"id": "1", **zone_values})

    assert zone.occupancy is expected
    assert zone.as_dict()["occupancy"] is expected


@pytest.mark.parametrize(
    ("comprpm", "expected"),
    [
        (3150, 3150),
        ("3150", 3150),
        ({"_": "3150"}, 3150),
        (0, 0),
    ],
)
def test_outdoor_unit_reads_compressor_rpm(
    system_response: dict[str, Any], comprpm: Any, expected: int
) -> None:
    """Read the outdoor unit compressor speed from ``comprpm``.

    Args:
        system_response: Parsed systems fixture.
        comprpm: Raw ``comprpm`` value as Carrier may report it.
        expected: The integer compressor speed it should map to.
    """
    raw_status = system_response["infinitySystems"][0]["status"]
    status = Status({**raw_status, "odu": {**raw_status["odu"], "comprpm": comprpm}})

    outdoor_unit = status.outdoor_unit
    assert outdoor_unit is not None
    assert outdoor_unit.compressor_rpm == expected


def test_compressor_rpm_is_none_when_not_reported(system_response: dict[str, Any]) -> None:
    """Leave the compressor speed unset when the payload does not carry it.

    Args:
        system_response: Parsed systems fixture.
    """
    status = Status(system_response["infinitySystems"][0]["status"])

    assert status.outdoor_unit is not None
    assert status.outdoor_unit.compressor_rpm is None
    assert status.indoor_unit is not None
    assert status.indoor_unit.compressor_rpm is None


@pytest.mark.parametrize(
    ("ventlvl", "expected"),
    [
        (92, 92),
        ("92", 92),
        ({"_": "92"}, 92),
        (0, 0),
    ],
)
def test_status_reads_ventilator_level(
    system_response: dict[str, Any], ventlvl: Any, expected: int
) -> None:
    """Read the ventilator maintenance level (percent used) from ``ventlvl``.

    Args:
        system_response: Parsed systems fixture.
        ventlvl: Raw ``ventlvl`` value as Carrier may report it.
        expected: The integer level it should map to.
    """
    raw_status = system_response["infinitySystems"][0]["status"]
    status = Status({**raw_status, "ventlvl": ventlvl})

    assert status.ventilator_level == expected
    assert status.as_dict()["ventilator_level"] == expected


def test_ventilator_level_is_none_when_not_reported(system_response: dict[str, Any]) -> None:
    """Leave the ventilator level unset when the payload does not carry it.

    Args:
        system_response: Parsed systems fixture.
    """
    raw_status = system_response["infinitySystems"][0]["status"]
    status = Status({key: value for key, value in raw_status.items() if key != "ventlvl"})

    assert status.ventilator_level is None


@pytest.mark.parametrize(
    ("cfgvent", "expected"),
    [
        ("on", True),
        ("off", False),
        (None, False),
    ],
)
def test_config_reads_ventilator_enabled(
    system_response: dict[str, Any], cfgvent: str | None, expected: bool
) -> None:
    """Map ``cfgvent`` to ``ventilator_enabled`` like ``cfguv`` and ``cfghumid``.

    Args:
        system_response: Parsed systems fixture.
        cfgvent: Raw ``cfgvent`` value, or None to leave the key out.
        expected: The expected ``ventilator_enabled`` value.
    """
    raw_config = {
        key: value
        for key, value in system_response["infinitySystems"][0]["config"].items()
        if key != "cfgvent"
    }
    if cfgvent is not None:
        raw_config["cfgvent"] = cfgvent

    assert Config(raw_config).ventilator_enabled is expected


@pytest.mark.parametrize(
    ("profile_key", "attribute"),
    [
        ("humidityHome", "home_ventilation"),
        ("humidityAway", "away_ventilation"),
        ("humidityVacation", "vacation_ventilation"),
    ],
)
def test_config_reads_ventilation_settings_per_profile(
    system_response: dict[str, Any], profile_key: str, attribute: str
) -> None:
    """Read the ventilator mode and speed for each humidity profile.

    Args:
        system_response: Parsed systems fixture.
        profile_key: Raw config key of the humidity profile.
        attribute: Config attribute that exposes the profile's ventilator settings.
    """
    raw_config = deepcopy(system_response["infinitySystems"][0]["config"])
    raw_config[profile_key] = {
        **raw_config[profile_key],
        "venthtg": {"_": "auto"},
        "ventspdhtg": "low",
        "ventclg": "off",
        "ventspdclg": "high",
    }

    ventilation = getattr(Config(raw_config), attribute)

    assert isinstance(ventilation, ConfigVentilation)
    assert ventilation.as_dict() == {
        "heating": "auto",
        "heating_speed": "low",
        "cooling": "off",
        "cooling_speed": "high",
    }
    assert repr(ventilation) == str(ventilation.as_dict())
    assert str(ventilation) == repr(ventilation)


def test_config_ventilation_handles_missing_fields_and_profiles(
    system_response: dict[str, Any],
) -> None:
    """Leave ventilator settings unset when Carrier omits the fields or the profile.

    Args:
        system_response: Parsed systems fixture.
    """
    raw_config = system_response["infinitySystems"][0]["config"]
    config = Config(raw_config)

    # The fixture's Home profile carries no ventilator fields; its Vacation profile does.
    assert config.home_ventilation is not None
    assert config.home_ventilation.as_dict() == dict.fromkeys(
        ("heating", "heating_speed", "cooling", "cooling_speed")
    )
    assert config.vacation_ventilation is not None
    assert config.vacation_ventilation.heating == "off"
    assert config.vacation_ventilation.heating_speed == "high"
    without_away = {key: value for key, value in raw_config.items() if key != "humidityAway"}
    assert Config(without_away).away_ventilation is None


@pytest.mark.parametrize(
    ("odu", "attribute", "expected"),
    [
        ({"aclinecurrent": "4.3"}, "line_current", 4.3),
        (
            {"aclinecurrent": {"attr": "unit", "attr_value": "A", "aclinecurrent": "4.3"}},
            "line_current",
            4.3,
        ),
        ({"aclinecurrent": {"_": "6.9"}}, "line_current", 6.9),
        (
            {
                "dischargepressure": {
                    "attr": "unit",
                    "attr_value": "PSI",
                    "dischargepressure": "265",
                }
            },
            "discharge_pressure",
            265.0,
        ),
        ({"dischargesuperheat": {"dischargesuperheat": "13.32"}}, "discharge_superheat", 13.32),
        ({"outdoorfanrpm": {"_": "390"}}, "outdoor_fan_rpm", 390),
        ({"exvpos": 23}, "expansion_valve_position", 23),
        ({"dcbusvoltage": {"dcbusvoltage": "324.2"}}, "dc_bus_voltage", 324.2),
        (
            {"ipmtemperature": {"attr": "unit", "attr_value": "F", "ipmtemperature": "76.3"}},
            "inverter_temperature",
            76.3,
        ),
        ({"pfcmtemperature": {"_": "49.6"}}, "pfc_temperature", 49.6),
        ({"opmode": "heating"}, "operating_mode", "heating"),
    ],
)
def test_outdoor_unit_reads_inverter_and_discharge_readings(
    odu: dict[str, Any], attribute: str, expected: Any
) -> None:
    """Read each outdoor unit reading in the shapes Carrier sends it.

    Args:
        odu: Raw ``odu`` fragment, plain or wrapped as Carrier sends it.
        attribute: ``StatusUnit`` attribute under test.
        expected: The parsed value.
    """
    assert getattr(StatusUnit(odu), attribute) == expected


def test_outdoor_unit_as_dict_includes_inverter_and_discharge_readings() -> None:
    """Serialize the inverter and discharge readings alongside the others."""
    outdoor_unit = StatusUnit(
        {
            "opmode": "heating",
            "comprpm": 2580,
            "aclinecurrent": {"attr": "unit", "attr_value": "A", "aclinecurrent": "4.3"},
            "dischargepressure": {"_": "265"},
            "dischargesuperheat": {"dischargesuperheat": "13.32"},
            "outdoorfanrpm": {"outdoorfanrpm": "310"},
            "exvpos": 23,
            "dcbusvoltage": {"dcbusvoltage": "324.2"},
            "ipmtemperature": {"attr": "unit", "attr_value": "F", "ipmtemperature": "76.3"},
            "pfcmtemperature": {"pfcmtemperature": "45.6"},
        }
    )

    assert outdoor_unit.as_dict() == {
        "compressor_rpm": 2580,
        "line_current": 4.3,
        "discharge_pressure": 265.0,
        "discharge_superheat": 13.32,
        "outdoor_fan_rpm": 310,
        "expansion_valve_position": 23,
        "dc_bus_voltage": 324.2,
        "inverter_temperature": 76.3,
        "pfc_temperature": 45.6,
        "operating_mode": "heating",
    }


@pytest.mark.parametrize(
    ("idu", "gas_valve_open", "inducer_rpm", "burner_firing"),
    [
        ({"gasvalve": True, "inducerrpm": 2460}, True, 2460, True),
        ({"gasvalve": False, "inducerrpm": 2305}, False, 2305, False),
        ({"gasvalve": "on"}, True, None, True),
        ({"gasvalve": "off"}, False, None, False),
        ({"inducerrpm": 2720}, None, 2720, True),
        ({"inducerrpm": 0}, None, 0, False),
        # The GraphQL status query returns the inducer speed as text.
        ({"inducerrpm": "2720"}, None, 2720, True),
        ({"inducerrpm": "0"}, None, 0, False),
        ({"opstat": "off"}, None, None, None),
    ],
)
def test_indoor_unit_reads_burner_readings(
    idu: dict[str, Any],
    gas_valve_open: bool | None,
    inducer_rpm: int | None,
    burner_firing: bool | None,
) -> None:
    """Tell a firing furnace from its gas valve, else from its inducer.

    Args:
        idu: Raw ``idu`` fragment as Carrier sends it.
        gas_valve_open: Expected gas valve state.
        inducer_rpm: Expected inducer speed.
        burner_firing: Expected burner state.
    """
    indoor_unit = StatusUnit(idu)

    assert indoor_unit.gas_valve_open is gas_valve_open
    assert indoor_unit.inducer_rpm == inducer_rpm
    assert indoor_unit.burner_firing is burner_firing


def test_indoor_unit_as_dict_includes_burner_readings() -> None:
    """Serialize the gas valve and inducer readings when Carrier sends them."""
    assert StatusUnit({"opstat": "off", "gasvalve": True, "inducerrpm": 2460}).as_dict() == {
        "operational_status": "off",
        "inducer_rpm": 2460,
        "gas_valve_open": True,
    }
