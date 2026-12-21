"""Tests for configuration schedule behavior."""

from datetime import datetime, tzinfo
import logging
from typing import Any, Self

import pytest

from carrier_api import config as config_module
from carrier_api.config import ConfigZone
from carrier_api.const import ActivityTypes


class FixedDateTime(datetime):
    """Fixed datetime provider for schedule boundary tests."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> Self:
        """Return a stable local schedule time.

        Args:
            tz: Optional timezone requested by production code.

        Returns:
            A fixed datetime whose local wall-clock time is 08:30 after
            production converts it through ``astimezone()``.
        """
        timestamp = datetime(2026, 5, 26, 8, 30).astimezone().timestamp()
        return cls.fromtimestamp(timestamp, tz)


def build_zone_with_periods(periods: list[dict[str, str]]) -> ConfigZone:
    """Build a config zone with the same periods on every schedule day.

    Args:
        periods: Schedule periods to repeat across all seven days.

    Returns:
        A config zone using the supplied schedule periods.
    """
    return ConfigZone(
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
            "program": {"day": [{"period": periods} for _ in range(7)]},
        },
        vacation_json={
            "type": "vacation",
            "fan": None,
            "htsp": None,
            "clsp": None,
        },
    )


def test_current_scheduled_activity_returns_none_when_no_periods_are_active() -> None:
    """Return no scheduled activity when today and yesterday have no active periods."""
    zone = build_zone_with_periods(
        [
            {
                "enabled": "off",
                "time": "00:00",
                "activity": "home",
            }
        ]
    )

    assert zone.current_scheduled_activity() is None


def test_current_scheduled_activity_includes_period_start_minute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use the starting activity when the current time equals a period time."""
    monkeypatch.setattr(config_module, "datetime", FixedDateTime)
    zone = build_zone_with_periods(
        [
            {
                "enabled": "on",
                "time": "08:30",
                "activity": "home",
            }
        ]
    )

    current_scheduled_activity = zone.current_scheduled_activity()

    assert current_scheduled_activity is not None
    assert current_scheduled_activity.type == ActivityTypes.HOME


def build_zone(program: Any, activities: Any = None) -> ConfigZone:
    """Build a config zone around a raw program and activity list.

    Args:
        program: Raw ``program`` value, possibly ``null`` or a placeholder.
        activities: Raw ``activities`` value; defaults to home and sleep activities.

    Returns:
        A config zone using the supplied program and activities.
    """
    if activities is None:
        activities = [
            {"type": "home", "id": "1", "fan": "low", "htsp": "68", "clsp": "72"},
            {"type": "sleep", "id": "2", "fan": "off", "htsp": "64", "clsp": "76"},
        ]
    return ConfigZone(
        zone_json={
            "id": "1",
            "name": "Zone 1",
            "holdActivity": "home",
            "hold": "off",
            "otmr": None,
            "occEnabled": "off",
            "activities": activities,
            "program": program,
        },
        vacation_json={"type": "vacation", "fan": None, "htsp": None, "clsp": None},
    )


@pytest.mark.parametrize(
    "program",
    [
        None,
        {},
        "N/A",
        {"day": None},
        {"day": "N/A"},
        {"day": []},
        {"day": [None] * 7},
        {"day": [{}] * 7},
        {"day": [{"period": None}] * 7},
        {"day": [{"period": "N/A"}] * 7},
        {"day": [{"period": [None, "N/A", {}]}] * 7},
    ],
)
def test_zone_without_a_readable_program_has_no_schedule(
    monkeypatch: pytest.MonkeyPatch, program: Any
) -> None:
    """A missing or malformed program, day or period list reads as no scheduled periods.

    Args:
        monkeypatch: Pins the schedule clock.
        program: Raw ``program`` value Carrier might send.
    """
    monkeypatch.setattr(config_module, "datetime", FixedDateTime)

    zone = build_zone(program)

    assert zone.today_active_periods() == []
    assert zone.yesterday_active_periods() == []
    assert zone.current_scheduled_activity() is None
    assert zone.next_activity_time() is None
    assert zone.as_dict()["current_activity"]["from_schedule"] is None
    assert zone.program_json == (program if isinstance(program, dict) else None)


@pytest.mark.parametrize("bad_time", [None, "N/A", "", "8.30", "morning", {}])
def test_periods_without_a_readable_start_time_are_skipped(
    monkeypatch: pytest.MonkeyPatch, bad_time: Any
) -> None:
    """A period whose time can't be read is skipped; the readable periods still apply.

    Args:
        monkeypatch: Pins the schedule clock to 08:30.
        bad_time: Raw ``time`` value of the unreadable period.
    """
    monkeypatch.setattr(config_module, "datetime", FixedDateTime)
    periods = [
        {"enabled": "on", "time": "06:00", "activity": "home"},
        {"enabled": "on", "time": bad_time, "activity": "sleep"},
        {"enabled": "on", "time": "22:00", "activity": "sleep"},
    ]

    zone = build_zone({"day": [{"period": periods} for _ in range(7)]})

    current = zone.current_scheduled_activity()
    assert current is not None
    assert current.type == ActivityTypes.HOME
    assert zone.next_activity_time() == "22:00"


def test_period_with_an_unknown_activity_is_no_activity(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An activity name the enum doesn't know resolves to no activity, with a warning, not an error.

    Args:
        monkeypatch: Pins the schedule clock to 08:30.
        caplog: Captures log records.
    """
    monkeypatch.setattr(config_module, "datetime", FixedDateTime)
    periods = [{"enabled": "on", "time": "06:00", "activity": "siesta"}]

    zone = build_zone({"day": [{"period": periods} for _ in range(7)]})
    with caplog.at_level(logging.WARNING):
        current = zone.current_scheduled_activity()

    assert current is None
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.mark.parametrize("activities", [None, {}, "N/A"])
def test_zone_without_an_activity_list_has_no_activities(activities: Any) -> None:
    """An ``activities`` value that isn't a list reads as no activities.

    Args:
        activities: Raw ``activities`` value Carrier might send (``None`` here
            means the JSON ``null``).
    """
    zone = ConfigZone(
        zone_json={
            "id": "1",
            "name": "Zone 1",
            "hold": "off",
            "activities": activities,
            "program": None,
        },
        vacation_json={"type": "vacation", "fan": None, "htsp": None, "clsp": None},
    )

    assert zone.activities == []
    assert zone.find_activity(ActivityTypes.HOME) is None


@pytest.mark.parametrize(
    ("first_time", "expected"), [("06:00", "06:00"), ("N/A", "07:15"), (None, "07:15")]
)
def test_next_activity_time_falls_back_to_tomorrows_first_readable_period(
    monkeypatch: pytest.MonkeyPatch, first_time: Any, expected: str
) -> None:
    """After today's last period, the next start is tomorrow's first readable period.

    Args:
        monkeypatch: Pins the schedule clock to 08:30.
        first_time: Raw ``time`` of tomorrow's first period.
        expected: The start time ``next_activity_time`` should return.
    """
    monkeypatch.setattr(config_module, "datetime", FixedDateTime)
    periods = [
        {"enabled": "on", "time": first_time, "activity": "home"},
        {"enabled": "on", "time": "07:15", "activity": "sleep"},
    ]

    zone = build_zone({"day": [{"period": periods} for _ in range(7)]})

    assert zone.next_activity_time() == expected


def test_before_todays_first_period_the_zone_keeps_yesterdays_last_activity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before today's first period, fall back to yesterday's last period, not tomorrow's.

    Args:
        monkeypatch: Pins the schedule clock to Tuesday 08:30.
    """
    monkeypatch.setattr(config_module, "datetime", FixedDateTime)
    last_activity_by_day = ["home", "sleep", "home", "away", "home", "home", "home"]
    zone = ConfigZone(
        zone_json={
            "id": "1",
            "name": "Zone 1",
            "hold": "off",
            "activities": [
                {"type": activity, "id": str(index), "fan": "off", "htsp": "68", "clsp": "74"}
                for index, activity in enumerate(["home", "sleep", "away"])
            ],
            "program": {
                "day": [
                    {
                        "id": str(day),
                        "period": [
                            {"enabled": "on", "time": "09:00", "activity": "home"},
                            {"enabled": "on", "time": "21:00", "activity": last_activity},
                        ],
                    }
                    for day, last_activity in enumerate(last_activity_by_day)
                ]
            },
        },
        vacation_json={"type": "vacation", "fan": None, "htsp": None, "clsp": None},
    )

    yesterday_periods = zone.yesterday_active_periods()
    current = zone.current_scheduled_activity()

    assert [period["activity"] for period in yesterday_periods] == ["home", "sleep"]
    assert current is not None
    assert current.type == ActivityTypes.SLEEP
