"""Fail-closed mode agreement for the legacy Planner create paths."""

import importlib
import os


class LegacyPlannerCreateDisabled(RuntimeError):
    pass


def local_queue_enabled():
    value = os.getenv("PLANNER_QUEUE_ENABLED", "false").strip().lower()
    if value not in {"true", "false"}:
        raise LegacyPlannerCreateDisabled("PLANNER_QUEUE_CONFIG_INVALID")
    return value == "true"


def require_legacy_create_allowed():
    if local_queue_enabled():
        raise LegacyPlannerCreateDisabled("PLANNER_QUEUE_REQUIRED")
    client = importlib.import_module("11_sync_webapp_to_planner")
    try:
        mode = client.webapp_post("get_planner_queue_mode", {})
    except Exception:
        raise LegacyPlannerCreateDisabled("PLANNER_QUEUE_MODE_UNVERIFIED") from None
    if (not isinstance(mode, dict) or mode.get("queue_enabled") is not False
            or mode.get("legacy_create_allowed") is not True):
        raise LegacyPlannerCreateDisabled("PLANNER_QUEUE_MODE_UNVERIFIED")
