"""Feed Carrier's no-value placeholders into every fixture field; models must survive them.

Carrier sends placeholders such as ``{}``, a unit-only object or ``"N/A"`` for a
reading it does not have (dahlb/ha_carrier#533), and ``null`` for settings it
leaves empty (dahlb/carrier_api#182). This test puts each placeholder, in turn,
into every field (values, objects and lists, in every list element that has it) of the stored systems fixture and requires each model to build,
serialize and log nothing at ERROR. Field paths and placeholders that do not cope
yet are listed in ``KNOWN_FAILURES`` and run as strict expected failures, so a
new field that breaks fails the suite, and so does fixing a listed one (remove it
from the list).
"""

from collections.abc import Iterator
from copy import deepcopy
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from carrier_api import Config, Profile, Status

FIXTURE_ROOT = Path(__file__).parent
FIXTURE: dict[str, Any] = json.loads((FIXTURE_ROOT / "graphql/systems.json").read_text())[
    "infinitySystems"
][0]
# The outdoor and indoor unit readings that only arrive over the websocket, in the
# wrapped form Carrier sends them, so they are fuzzed too (dahlb/ha_carrier#533).
for _unit_key, _unit_values in json.loads(
    (FIXTURE_ROOT / "messages/diagnostic_device_info_odu_readings.json").read_text()
)["value"].items():
    if isinstance(_unit_values, dict) and _unit_key in ("idu", "odu"):
        FIXTURE["status"][_unit_key] = {**FIXTURE["status"][_unit_key], **_unit_values}
MODELS: dict[str, type[Status | Config | Profile]] = {
    "status": Status,
    "config": Config,
    "profile": Profile,
}
PLACEHOLDERS: dict[str, Any] = {
    "null": None,
    "{}": {},
    "unit-only $": {"$": {"unit": "X"}},
    "attr-only": {"attr": "unit", "attr_value": "X"},
    "N/A": "N/A",
    "empty str": "",
    "unknown str": "zzz_unknown",
}
# Field path (list indexes as ``[]``) -> placeholders that still raise or log
# an ERROR. Shrink this as fields learn to cope; never grow it for new fields.
KNOWN_FAILURES: dict[str, frozenset[str]] = {
    "config.humidityHome.rhtg": frozenset({"unknown str"}),
    "config.vacfan": frozenset(
        {"N/A", "attr-only", "empty str", "unit-only $", "unknown str", "{}"}
    ),
    "config.vacmaxt": frozenset({"unknown str"}),
    "config.vacmint": frozenset({"unknown str"}),
    "config.zones": frozenset({"null"}),
    "config.zones.[].activities": frozenset(
        {"N/A", "attr-only", "null", "unit-only $", "unknown str"}
    ),
    "config.zones.[].activities.[]": frozenset(
        {"N/A", "attr-only", "empty str", "null", "unit-only $", "unknown str", "{}"}
    ),
    "config.zones.[].activities.[].clsp": frozenset({"unknown str"}),
    "config.zones.[].activities.[].fan": frozenset(
        {"N/A", "attr-only", "empty str", "null", "unit-only $", "unknown str", "{}"}
    ),
    "config.zones.[].activities.[].htsp": frozenset({"unknown str"}),
    "config.zones.[].activities.[].type": frozenset(
        {"N/A", "attr-only", "empty str", "null", "unit-only $", "unknown str", "{}"}
    ),
    "config.zones.[].holdActivity": frozenset({"unknown str"}),
    "config.zones.[].program": frozenset(
        {"N/A", "attr-only", "empty str", "null", "unit-only $", "unknown str", "{}"}
    ),
    "config.zones.[].program.day": frozenset(
        {"N/A", "attr-only", "empty str", "null", "unit-only $", "unknown str", "{}"}
    ),
    "config.zones.[].program.day.[]": frozenset(
        {"N/A", "attr-only", "empty str", "null", "unit-only $", "unknown str", "{}"}
    ),
    "config.zones.[].program.day.[].period": frozenset({"null"}),
    "config.zones.[].program.day.[].period.[].activity": frozenset({"unknown str"}),
    "config.zones.[].program.day.[].period.[].time": frozenset(
        {"N/A", "attr-only", "empty str", "null", "unit-only $", "unknown str", "{}"}
    ),
    "status.cfgem": frozenset(
        {"N/A", "attr-only", "empty str", "null", "unit-only $", "unknown str", "{}"}
    ),
    "status.filtrlvl": frozenset({"unknown str"}),
    "status.humlvl": frozenset({"unknown str"}),
    "status.idu.blwrpm": frozenset({"unknown str"}),
    "status.idu.cfm": frozenset({"unknown str"}),
    "status.idu.inducerrpm": frozenset({"unknown str"}),
    "status.idu.statpress": frozenset({"unknown str"}),
    "status.oat": frozenset({"unknown str"}),
    "status.odu.aclinecurrent": frozenset({"unknown str"}),
    "status.odu.aclinecurrent.aclinecurrent": frozenset({"unknown str"}),
    "status.odu.blwrpm": frozenset({"unknown str"}),
    "status.odu.comprpm": frozenset({"unknown str"}),
    "status.odu.dcbusvoltage": frozenset({"unknown str"}),
    "status.odu.dcbusvoltage.dcbusvoltage": frozenset({"unknown str"}),
    "status.odu.dischargepressure": frozenset({"unknown str"}),
    "status.odu.dischargepressure.dischargepressure": frozenset({"unknown str"}),
    "status.odu.dischargesuperheat": frozenset({"unknown str"}),
    "status.odu.dischargesuperheat.dischargesuperheat": frozenset({"unknown str"}),
    "status.odu.dischargetmp": frozenset({"unknown str"}),
    "status.odu.exvpos": frozenset({"unknown str"}),
    "status.odu.ipmtemperature": frozenset({"unknown str"}),
    "status.odu.ipmtemperature.ipmtemperature": frozenset({"unknown str"}),
    "status.odu.linevolt": frozenset({"unknown str"}),
    "status.odu.oducoiltmp": frozenset({"unknown str"}),
    "status.odu.outdoorfanrpm": frozenset({"unknown str"}),
    "status.odu.outdoorfanrpm.outdoorfanrpm": frozenset({"unknown str"}),
    "status.odu.pfcmtemperature": frozenset({"unknown str"}),
    "status.odu.pfcmtemperature.pfcmtemperature": frozenset({"unknown str"}),
    "status.odu.statpress": frozenset({"unknown str"}),
    "status.odu.suctpress": frozenset({"unknown str"}),
    "status.odu.suctsupheat": frozenset({"unknown str"}),
    "status.odu.sucttemp": frozenset({"unknown str"}),
    "status.utcTime": frozenset(
        {"N/A", "attr-only", "empty str", "null", "unit-only $", "unknown str", "{}"}
    ),
    "status.uvlvl": frozenset({"unknown str"}),
    "status.ventlvl": frozenset({"unknown str"}),
    "status.zones": frozenset({"null"}),
    "status.zones.[].clsp": frozenset({"unknown str"}),
    "status.zones.[].currentActivity": frozenset(
        {"N/A", "attr-only", "empty str", "null", "unit-only $", "unknown str", "{}"}
    ),
    "status.zones.[].fan": frozenset(
        {"N/A", "attr-only", "empty str", "null", "unit-only $", "unknown str", "{}"}
    ),
    "status.zones.[].htsp": frozenset({"unknown str"}),
    "status.zones.[].rh": frozenset({"unknown str"}),
    "status.zones.[].rt": frozenset({"unknown str"}),
}


def _field_paths(value: Any, path: tuple[str | int, ...] = ()) -> Iterator[tuple[str | int, ...]]:
    """Yield the path of every value in a JSON value: scalars, objects and lists.

    Whole objects are replaced too, because that is how Carrier's placeholders
    arrive: ``"outdoorfanrpm": {}`` instead of the usual wrapper object.

    Args:
        value: JSON object, list or scalar.
        path: Path to ``value``.

    Yields:
        The path of each value below ``value``.
    """
    if path:
        yield path
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _field_paths(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _field_paths(child, (*path, index))


def _generic(section: str, path: tuple[str | int, ...]) -> str:
    """Name a field path with list indexes collapsed, e.g. ``status.zones.[].rt``.

    Args:
        section: Fixture section the path is in.
        path: Path inside the section.

    Returns:
        The dotted path with ``[]`` for list indexes.
    """
    return ".".join([section, *("[]" if isinstance(part, int) else str(part) for part in path)])


def _paths_by_field(section: str) -> dict[str, list[tuple[str | int, ...]]]:
    """Group a section's value paths by field name (list indexes collapsed).

    Args:
        section: Fixture section.

    Returns:
        Field name -> every concrete path with that name, in fixture order.
    """
    paths: dict[str, list[tuple[str | int, ...]]] = {}
    for path in _field_paths(FIXTURE[section]):
        paths.setdefault(_generic(section, path), []).append(path)
    return paths


def _cases() -> Iterator[Any]:
    """Yield one test case per distinct field name and placeholder.

    Yields:
        ``pytest.param`` objects, marked as strict expected failures when known.
    """
    for section in MODELS:
        for name in _paths_by_field(section):
            for placeholder in PLACEHOLDERS:
                marks = (
                    [pytest.mark.xfail(strict=True, reason="known: see KNOWN_FAILURES")]
                    if placeholder in KNOWN_FAILURES.get(name, frozenset())
                    else []
                )
                yield pytest.param(
                    section, name, placeholder, id=f"{name}={placeholder}", marks=marks
                )


@pytest.mark.parametrize(("section", "name", "placeholder"), list(_cases()))
def test_models_survive_carrier_placeholders(
    caplog: pytest.LogCaptureFixture,
    section: str,
    name: str,
    placeholder: str,
) -> None:
    """Build and serialize a model with one field replaced by a placeholder.

    The placeholder replaces the field in every list element that has it (every
    zone, activity, schedule day, ...), so the result does not depend on which
    element the models read, such as today's schedule day.

    Args:
        caplog: Log capture fixture.
        section: Fixture section (status, config or profile).
        name: Field name with list indexes collapsed, e.g. ``status.zones.[].rt``.
        placeholder: Name of the placeholder put in its place.
    """
    raw = deepcopy(FIXTURE[section])
    # Deepest paths first; once an outer element has been replaced, the paths
    # below it no longer exist and are skipped.
    for path in sorted(_paths_by_field(section)[name], key=len, reverse=True):
        target: Any = raw
        try:
            for part in path[:-1]:
                target = target[part]
        except KeyError, IndexError, TypeError:
            continue
        target[path[-1]] = deepcopy(PLACEHOLDERS[placeholder])

    with caplog.at_level(logging.ERROR, logger="carrier_api"):
        MODELS[section](raw).as_dict()

    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


def test_known_failures_name_real_fields_and_placeholders() -> None:
    """Keep ``KNOWN_FAILURES`` in step with the fixture and placeholder list."""
    fields = {
        _generic(section, path) for section in MODELS for path in _field_paths(FIXTURE[section])
    }
    assert set(KNOWN_FAILURES) <= fields
    for placeholders in KNOWN_FAILURES.values():
        assert placeholders <= set(PLACEHOLDERS)
