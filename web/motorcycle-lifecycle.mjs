// Internal fixed-tick recovery; live traffic is not enabled.
// Persist snapshots and replay each unacknowledged tick once; the caller must
// supply an estimated impact speed in m/s and explicit clearance each tick.
// bike_solid is a caller contract, not an actual collider implementation.
// Qualifying impacts restart the fall; supply a fresh estimate per tick.

// shortcut: provisional gameplay estimates, calibrate against contact and playtesting.
export const FALL_IMPACT_SPEED = 6;
export const FALL_TICKS = 60;
export const GET_UP_TICKS = 90;
export const REMOUNT_TICKS = 60;

function validateState(state) {
  if (!state || typeof state !== "object" || Array.isArray(state)
      || Object.keys(state).sort().join(",") !== "bike_id,bike_solid,elapsed,phase"
      || typeof state.bike_id !== "string" || !state.bike_id || state.bike_id.includes("\0")
      || state.bike_solid !== true || typeof state.phase !== "string" || !Number.isSafeInteger(state.elapsed)) {
    throw new TypeError("Invalid motorcycle lifecycle state");
  }
  const limits = { riding: 0, fallen: FALL_TICKS, getting_up: GET_UP_TICKS - 1, remounting: REMOUNT_TICKS - 1 };
  if (!Object.hasOwn(limits, state.phase) || state.elapsed < 0 || state.elapsed > limits[state.phase]) {
    throw new TypeError("Invalid motorcycle lifecycle state");
  }
}

export function newMotorcycleLifecycle(bikeId) {
  const state = { bike_id: bikeId, bike_solid: true, phase: "riding", elapsed: 0 };
  validateState(state);
  return state;
}

export function motorcycleFall(state) {
  validateState(state);
  if (state.phase === "fallen") return 1;
  if (state.phase === "getting_up") return 1 - state.elapsed / GET_UP_TICKS;
  return 0;
}

export function stepMotorcycleLifecycle(state, options = {}) {
  validateState(state);
  if (!options || typeof options !== "object" || Array.isArray(options)
      || Object.keys(options).some(key => !["impact_speed", "clear", "paused"].includes(key))) {
    throw new TypeError("Invalid motorcycle lifecycle options");
  }
  const { impact_speed = null, clear = false, paused = false } = options;
  if (typeof clear !== "boolean" || typeof paused !== "boolean") {
    throw new TypeError("Clearance and pause must be booleans");
  }
  if (impact_speed !== null && (typeof impact_speed !== "number"
      || !Number.isFinite(impact_speed) || impact_speed < 0)) {
    throw new TypeError("Impact speed must be a non-negative finite number");
  }
  const result = { ...state };
  if (paused) return result;
  const { phase } = state;
  let { elapsed } = state;
  if (impact_speed !== null && impact_speed >= FALL_IMPACT_SPEED) {
    Object.assign(result, { phase: "fallen", elapsed: 0 });
  } else if (phase === "fallen") {
    elapsed = Math.min(elapsed + 1, FALL_TICKS);
    if (elapsed === FALL_TICKS && clear) Object.assign(result, { phase: "getting_up", elapsed: 0 });
    else result.elapsed = elapsed;
  } else if (phase !== "riding" && clear) {
    elapsed += 1;
    const limit = phase === "getting_up" ? GET_UP_TICKS : REMOUNT_TICKS;
    if (elapsed === limit) Object.assign(result, { phase: phase === "getting_up" ? "remounting" : "riding", elapsed: 0 });
    else result.elapsed = elapsed;
  }
  return result;
}
