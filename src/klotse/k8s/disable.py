"""Disable a Deployment or DaemonSet, and change an autoscaler's min/max, each with a way back (pure).

Disable adds a node selector no node is expected to match. A Deployment also goes to 0 replicas: with only the selector its
rolling update would stall and keep the old pods running. What was there before is kept in an annotation on the object."""
import json
import re

DISABLED_ANNOTATION = "klotse.io/before-disable"
HPA_ANNOTATION = "klotse.io/previous-replicas"
DEFAULT_KEY, DEFAULT_VALUE = "KlotseDisable", "true"
DISABLEABLE = {"Deployment", "DaemonSet"}

_NAME = r"[A-Za-z0-9]([A-Za-z0-9_.-]{0,61}[A-Za-z0-9])?"
_PREFIX = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*"


def check_selector(key, value):
    """Raise ValueError unless `key=value` is a valid node label."""
    prefix, slash, name = key.rpartition("/")
    if not re.fullmatch(_NAME, name) or (slash and (len(prefix) > 253 or not re.fullmatch(_PREFIX, prefix))):
        raise ValueError(f"{key!r} is not a valid label key")
    if value and not re.fullmatch(_NAME, value):
        raise ValueError(f"{value!r} is not a valid label value")


def _annotations(obj):
    return (obj.get("metadata") or {}).get("annotations") or {}


def _saved(obj, annotation):
    try:
        saved = json.loads(_annotations(obj)[annotation])
    except (KeyError, ValueError, TypeError):
        saved = None
    if not isinstance(saved, dict):
        raise ValueError(f"The annotation {annotation} is missing or not readable, so there is nothing to restore")
    return saved


def _selector(obj):
    return (((obj.get("spec") or {}).get("template") or {}).get("spec") or {}).get("nodeSelector") or {}


def is_disabled(obj, key, value):
    """Disabled here, or by hand: the object already has the disable selector."""
    return DISABLED_ANNOTATION in _annotations(obj) or _selector(obj).get(key) == value


def disable_patch(kind, obj, key, value):
    if kind not in DISABLEABLE:
        raise ValueError(f"Disabling {kind} is not supported")
    check_selector(key, value)
    if is_disabled(obj, key, value):
        raise ValueError(f"This {kind} is already disabled")
    spec = obj.get("spec") or {}
    saved = {"key": key, "value": _selector(obj).get(key)}
    patch = {"spec": {"template": {"spec": {"nodeSelector": {key: value}}}}}
    if kind == "Deployment":
        saved["replicas"] = spec.get("replicas", 1)
        patch["spec"]["replicas"] = 0
    patch["metadata"] = {"annotations": {DISABLED_ANNOTATION: json.dumps(saved)}}
    return patch


def enable_patch(kind, obj, key, value):
    """Put back what Disable saved. Without that annotation, remove the selector `key=value`; a Deployment at 0 goes to 1."""
    if kind not in DISABLEABLE:
        raise ValueError(f"Enabling {kind} is not supported")
    if DISABLED_ANNOTATION not in _annotations(obj) and is_disabled(obj, key, value):
        patch = {"spec": {"template": {"spec": {"nodeSelector": {key: None}}}}}
        if kind == "Deployment" and (obj.get("spec") or {}).get("replicas") == 0:
            patch["spec"]["replicas"] = 1
        return patch
    saved = _saved(obj, DISABLED_ANNOTATION)
    key, value, replicas = saved.get("key"), saved.get("value"), saved.get("replicas")
    if not isinstance(key, str) or not isinstance(value, (str, type(None))):
        raise ValueError(f"The annotation {DISABLED_ANNOTATION} is not readable")
    check_selector(key, value or "")
    patch = {"metadata": {"annotations": {DISABLED_ANNOTATION: None}},
             "spec": {"template": {"spec": {"nodeSelector": {key: value}}}}}  # None removes the key
    if kind == "Deployment":
        if type(replicas) is not int or replicas < 0:
            raise ValueError(f"The annotation {DISABLED_ANNOTATION} has no usable replica count")
        patch["spec"]["replicas"] = replicas
    return patch


def check_bounds(minimum, maximum):
    if type(minimum) is not int or type(maximum) is not int or not 1 <= minimum <= maximum:
        raise ValueError("Minimum replicas must be at least 1 and not above the maximum")


def previous_bounds(obj):
    """(min, max) from before the first change made here, or None."""
    try:
        saved = _saved(obj, HPA_ANNOTATION)
        bounds = saved.get("min"), saved.get("max")
        check_bounds(*bounds)
    except ValueError:
        return None
    return bounds


def bounds_patch(obj, minimum, maximum):
    check_bounds(minimum, maximum)
    patch = {"spec": {"minReplicas": minimum, "maxReplicas": maximum}}
    if previous_bounds(obj) is None:  # a second change keeps the original values
        spec = obj.get("spec") or {}
        saved = {"min": spec.get("minReplicas", 1), "max": spec.get("maxReplicas")}
        patch["metadata"] = {"annotations": {HPA_ANNOTATION: json.dumps(saved)}}
    return patch


def restore_bounds_patch(obj):
    bounds = previous_bounds(obj)
    if bounds is None:
        raise ValueError(f"The annotation {HPA_ANNOTATION} is missing or not readable, so there is nothing to restore")
    return {"metadata": {"annotations": {HPA_ANNOTATION: None}},
            "spec": {"minReplicas": bounds[0], "maxReplicas": bounds[1]}}
