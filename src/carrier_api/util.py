"""Utility helpers shared by Carrier API model parsers."""

from collections.abc import Callable, Mapping
from enum import Enum
from logging import getLogger
from typing import Any

from .const import NO_VALUE_TEXTS, VALUE_WRAPPER_METADATA_KEYS, VALUE_WRAPPER_TAG_KEYS

_LOGGER = getLogger(__name__)

# (enum name, value) pairs already reported, so an unknown value is logged once
# per process instead of with every status or config update.
_REPORTED_UNKNOWN_ENUM_VALUES: set[tuple[str, str]] = set()
# Payload fields already reported as missing their list, logged once per process.
_REPORTED_MISSING_LISTS: set[str] = set()


def unwrap_json_value(value: Any, field_name: str) -> Any:
    """Return the scalar inside a Carrier value wrapper, or the value unchanged.

    Carrier sometimes wraps a scalar in a single-key object, either
    ``{"_": value}`` or one keyed by the field's own name. The field's own key is
    also unwrapped when it only sits next to wrapper metadata (``_``, ``attr``,
    ``attr_value``), as in
    ``{"attr": "unit", "attr_value": "PSI", "dischargepressure": "154"}``. When
    the field's own key is absent, ``_`` is unwrapped the same way, as in
    ``{"_": "390", "attr": "unit", "attr_value": "RPM"}`` or
    ``{"_": "390", "$": {"unit": "RPM"}}``. Any other object is returned as is.

    Args:
        value: Raw JSON value of the field.
        field_name: The field's own key, which a wrapper may repeat.

    Returns:
        The wrapped scalar, or ``value`` when it is not a recognized wrapper.
    """
    if isinstance(value, Mapping):
        if len(value) == 1:
            ((wrapper_key, wrapped_value),) = value.items()
            if wrapper_key in ("_", field_name):
                return wrapped_value
        elif field_name in value and set(value) - {field_name} <= VALUE_WRAPPER_METADATA_KEYS:
            return value[field_name]
        elif "_" in value and set(value) <= VALUE_WRAPPER_METADATA_KEYS:
            return value["_"]
    return value


def holds_no_value(value: Any) -> bool:
    """Return whether a reading is one of Carrier's placeholders for "no value".

    Carrier sends ``{}``, only a unit tag (``{"$": {"unit": "RPM"}}`` or
    ``{"attr": "unit", "attr_value": "RPM"}``), ``"N/A"`` or an empty string for
    a reading it does not have at the moment.

    Args:
        value: Raw JSON value of a field, after unwrapping.

    Returns:
        True for an empty object, one holding only unit tags, ``"N/A"`` or a
        blank string.
    """
    if isinstance(value, str):
        return value.strip().lower() in NO_VALUE_TEXTS
    return isinstance(value, Mapping) and set(value) <= VALUE_WRAPPER_TAG_KEYS


def safely_get_json_value(
    json: Mapping[str, Any] | list[Any],
    key: str,
    callable_to_cast: Callable[[Any], Any] | None = None,
) -> Any:
    """Safely read and optionally cast a nested JSON value.

    Dot-separated key segments traverse dictionaries and lists. Missing keys,
    invalid indexes, and incompatible container types resolve to ``None`` so
    model constructors can tolerate partial Carrier payloads. Carrier sometimes
    wraps a scalar in a single-key object, either ``{"_": value}`` or one keyed
    by the field's own name, so those are unwrapped to the inner value. The
    field's own key is also unwrapped when it only sits next to wrapper
    metadata (``_``, ``attr``, ``attr_value``), as in
    ``{"attr": "unit", "attr_value": "PSI", "dischargepressure": "154"}``, and
    ``_`` is unwrapped next to that metadata when the field's own key is absent,
    as in ``{"_": "390", "attr": "unit", "attr_value": "RPM"}``. String
    values of ``"none"`` are normalized to ``None`` before optional casting.
    When a cast is requested, Carrier's no-value placeholders (``{}``, an
    object holding only a unit tag, ``"N/A"`` or a blank string) also resolve to ``None``,
    without logging a cast error; without a cast they are returned as they are.

    Args:
        json: Mapping or list to traverse.
        key: Dot-separated lookup path, with numeric segments allowed for lists.
        callable_to_cast: Optional callable used to convert the resolved value.

    Returns:
        The resolved and optionally cast value, or ``None`` when the path cannot
        be resolved or casting fails.
    """
    value: Any = json
    for x in key.split("."):
        if value is not None:
            try:
                value = value[x]
            except TypeError, KeyError:
                try:
                    value = value[int(x)]
                except TypeError, KeyError, ValueError, IndexError:
                    value = None

    value = unwrap_json_value(value, key.rsplit(".", maxsplit=1)[-1])

    try:
        if value.lower() == "none":
            value = None
    except AttributeError:
        pass

    if callable_to_cast is not None and holds_no_value(value):
        value = None

    if callable_to_cast is not None and value is not None:
        try:
            value = callable_to_cast(value)
        except TypeError, ValueError:
            _LOGGER.exception(
                "Unable to cast JSON value for %s with %s: %r",
                key,
                getattr(callable_to_cast, "__name__", callable_to_cast),
                value,
            )
            value = None
    return value


def list_or_warn_once(value: Any, field: str) -> list[Any]:
    """Return a list field's items, warning once when Carrier sent no list.

    Args:
        value: Raw value of the field, possibly ``null`` or a placeholder.
        field: Field name for the warning, such as ``status.zones``.

    Returns:
        The value when it is a list, otherwise an empty list. The first time a
        field arrives without a list, that is logged as a warning, so a system
        whose zones disappear says why without repeating it on every update.
    """
    if isinstance(value, list):
        return value
    if field not in _REPORTED_MISSING_LISTS:
        _REPORTED_MISSING_LISTS.add(field)
        _LOGGER.warning("Carrier sent %s without a list (%.80r); reading it as empty", field, value)
    return []


def safely_get_enum[EnumT: Enum](
    json: Mapping[str, Any] | list[Any], key: str, enum_type: type[EnumT]
) -> EnumT | None:
    """Read a value as a member of ``enum_type``, tolerating values Carrier adds or omits.

    A missing value or one of Carrier's no-value placeholders resolves to
    ``None``. A value the enum does not know (for example a fan speed added in
    later firmware) also resolves to ``None``, and is logged as a warning once
    per distinct value, so one unexpected value never fails the whole model.

    Args:
        json: Mapping or list to read from.
        key: Dot-separated lookup path, as for ``safely_get_json_value``.
        enum_type: Enum to convert the value to.

    Returns:
        The enum member, or ``None`` when the value is missing or unknown.
    """
    value = safely_get_json_value(json, key)
    if value is None or holds_no_value(value):
        return None
    try:
        return enum_type(value)
    except ValueError, TypeError:
        reported = (enum_type.__name__, repr(value))
        if reported not in _REPORTED_UNKNOWN_ENUM_VALUES:
            _REPORTED_UNKNOWN_ENUM_VALUES.add(reported)
            _LOGGER.warning(
                "Unknown %s value %r for %s; treating it as missing", enum_type.__name__, value, key
            )
        return None
