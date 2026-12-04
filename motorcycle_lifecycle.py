"""Internal fixed-tick motorcycle recovery.

The caller supplies an estimated impact speed in m/s and an explicit clearance
decision on every tick. Persist the returned state in snapshots and replay each
unacknowledged tick once; paused calls leave it unchanged. The module never
creates or removes a bike; bike_solid is a contract for the caller, not a
collider implementation. A qualifying impact restarts the fall even during
recovery; supply a fresh impact estimate per tick, not a retained value.
Rider poses are represented only by the phase.
"""

from __future__ import annotations

import math
from typing import Any

# shortcut: provisional gameplay estimates, calibrate against contact and playtesting.
FALL_IMPACT_SPEED = 6.0
FALL_TICKS = 60
GET_UP_TICKS = 90
REMOUNT_TICKS = 60


def new_motorcycle_lifecycle(bike_id: str) -> dict[str, Any]:
    state = {"bike_id": bike_id, "bike_solid": True, "phase": "riding", "elapsed": 0}
    _validate_state(state)
    return state


def _validate_state(state: Any) -> None:
    if not isinstance(state, dict) or set(state) != {"bike_id", "bike_solid", "phase", "elapsed"}:
        raise ValueError("Invalid motorcycle lifecycle state")
    bike_id, phase, elapsed = state["bike_id"], state["phase"], state["elapsed"]
    if (not isinstance(bike_id, str) or not bike_id or "\0" in bike_id
            or state["bike_solid"] is not True or not isinstance(phase, str)
            or isinstance(elapsed, bool) or not isinstance(elapsed, (int, float))
            or elapsed % 1 != 0):
        raise ValueError("Invalid motorcycle lifecycle state")
    limits = {"riding": 0, "fallen": FALL_TICKS, "getting_up": GET_UP_TICKS - 1,
              "remounting": REMOUNT_TICKS - 1}
    if phase not in limits or not 0 <= elapsed <= limits[phase]:
        raise ValueError("Invalid motorcycle lifecycle state")


def step_motorcycle_lifecycle(
    state: dict[str, Any], *, impact_speed: float | None = None,
    clear: bool = False, paused: bool = False,
) -> dict[str, Any]:
    """Return one deterministic tick; clearance must be true throughout recovery."""
    _validate_state(state)
    if type(clear) is not bool or type(paused) is not bool:
        raise ValueError("Clearance and pause must be booleans")
    if impact_speed is not None:
        if isinstance(impact_speed, bool) or not isinstance(impact_speed, (int, float)):
            raise ValueError("Impact speed must be a non-negative finite number")
        try:
            finite = math.isfinite(impact_speed)
        except OverflowError:
            finite = False
        if not finite or impact_speed < 0:
            raise ValueError("Impact speed must be a non-negative finite number")

    result = state.copy()
    if paused:
        return result
    phase, elapsed = state["phase"], state["elapsed"]
    if impact_speed is not None and impact_speed >= FALL_IMPACT_SPEED:
        result.update(phase="fallen", elapsed=0)
    elif phase == "fallen":
        elapsed = min(elapsed + 1, FALL_TICKS)
        if elapsed == FALL_TICKS and clear:
            result.update(phase="getting_up", elapsed=0)
        else:
            result["elapsed"] = elapsed
    elif phase != "riding" and clear:
        elapsed += 1
        limit = GET_UP_TICKS if phase == "getting_up" else REMOUNT_TICKS
        if elapsed == limit:
            result.update(phase="remounting" if phase == "getting_up" else "riding", elapsed=0)
        else:
            result["elapsed"] = elapsed
    return result
