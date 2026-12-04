import { FALL_TICKS, GET_UP_TICKS, REMOUNT_TICKS } from "./motorcycle-lifecycle.mjs?v=1";

const clamp = value => Math.max(0, Math.min(1, value));

export function motorcyclePose(lifecycle) {
  if (!lifecycle) return { phase: "riding", progress: 1, bikeLean: 0 };
  const { phase, elapsed } = lifecycle;
  if (!Number.isSafeInteger(elapsed) || elapsed < 0)
    throw new TypeError("Invalid motorcycle lifecycle pose");
  if (phase === "riding" && elapsed === 0)
    return { phase, progress: 1, bikeLean: 0 };
  if (phase === "fallen" && elapsed <= FALL_TICKS) {
    const progress = clamp(elapsed / FALL_TICKS);
    return { phase, progress, bikeLean: progress };
  }
  if (phase === "getting_up" && elapsed < GET_UP_TICKS) {
    const progress = clamp(elapsed / GET_UP_TICKS);
    return { phase, progress, bikeLean: 1 - progress };
  }
  if (phase === "remounting" && elapsed < REMOUNT_TICKS)
    return { phase, progress: clamp(elapsed / REMOUNT_TICKS), bikeLean: 0 };
  throw new TypeError("Invalid motorcycle lifecycle pose");
}
