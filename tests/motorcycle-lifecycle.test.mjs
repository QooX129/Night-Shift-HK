import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { motorcycleFall, newMotorcycleLifecycle, stepMotorcycleLifecycle } from "../web/motorcycle-lifecycle.mjs";

const fixture = JSON.parse(readFileSync(new URL("./fixtures/motorcycle-lifecycle.json", import.meta.url), "utf8"));

test("shared timeline retains the solid bike and replays snapshots", () => {
  let state = newMotorcycleLifecycle(fixture.bike_id);
  const commands = [];
  for (const step of fixture.steps) {
    for (let i = 0; i < (step.repeat ?? 1); i++) {
      commands.push(step.input);
      const previous = structuredClone(state);
      state = stepMotorcycleLifecycle(state, step.input);
      assert.equal(state.bike_id, previous.bike_id);
      assert.equal(state.bike_solid, true);
      if (step.input.paused) assert.deepEqual(state, previous);
    }
    assert.deepEqual([state.phase, state.elapsed], [step.phase, step.elapsed]);
  }
  state = newMotorcycleLifecycle(fixture.bike_id);
  for (const command of commands.slice(0, 105)) state = stepMotorcycleLifecycle(state, command);
  let snapshot = JSON.parse(JSON.stringify(state));
  for (const command of commands.slice(105)) {
    state = stepMotorcycleLifecycle(state, command);
    snapshot = stepMotorcycleLifecycle(snapshot, command);
    assert.deepEqual(snapshot, state);
  }
});

test("early clearance does not skip the fall duration", () => {
  let state = stepMotorcycleLifecycle(newMotorcycleLifecycle("bike"), { impact_speed: 6 });
  for (let i = 0; i < 59; i++) state = stepMotorcycleLifecycle(state, { clear: true });
  assert.deepEqual([state.phase, state.elapsed], ["fallen", 59]);
  assert.equal(stepMotorcycleLifecycle(state, { clear: true }).phase, "getting_up");
});

test("render tilt follows the snapshotted recovery phase", () => {
  const state = newMotorcycleLifecycle("bike");
  assert.equal(motorcycleFall(state), 0);
  assert.equal(motorcycleFall({ ...state, phase: "fallen", elapsed: 60 }), 1);
  assert.equal(motorcycleFall({ ...state, phase: "getting_up", elapsed: 45 }), .5);
  assert.equal(motorcycleFall({ ...state, phase: "remounting", elapsed: 0 }), 0);
});

test("reimpact interrupts recovery and replays", () => {
  for (const entry of fixture.reimpacts) {
    const initial = { ...newMotorcycleLifecycle(fixture.bike_id), phase: entry.phase, elapsed: entry.elapsed };
    const snapshot = JSON.parse(JSON.stringify(initial));
    let state = stepMotorcycleLifecycle(initial, entry.input);
    assert.deepEqual(state, stepMotorcycleLifecycle(snapshot, entry.input));
    assert.deepEqual([state.phase, state.elapsed], [entry.expected_phase, entry.expected_elapsed]);
    assert.equal(state.bike_id, initial.bike_id);
    assert.equal(state.bike_solid, true);
    if (state.phase === "fallen" && state.elapsed === 0) {
      for (let i = 0; i < 59; i++) state = stepMotorcycleLifecycle(state, { clear: true });
      assert.deepEqual([state.phase, state.elapsed], ["fallen", 59]);
      assert.equal(stepMotorcycleLifecycle(state, { clear: true }).phase, "getting_up");
    }
  }
});

test("invalid inputs and snapshots are rejected without mutating state", () => {
  const state = newMotorcycleLifecycle("bike");
  for (const bikeId of ["", "a\0b", null]) assert.throws(() => newMotorcycleLifecycle(bikeId));
  for (const change of [{ bike_solid: false }, { phase: "unknown" }, { phase: "getting_up", elapsed: 90 },
    { elapsed: true }, { elapsed: -1 }, { elapsed: NaN }, { extra: 1 }])
    assert.throws(() => stepMotorcycleLifecycle({ ...state, ...change }));
  for (const options of [{ impact_speed: -1 }, { impact_speed: Infinity }, { impact_speed: true },
    { impact_speed: "6" }, { clear: null }, { paused: 1 }])
    assert.throws(() => stepMotorcycleLifecycle(state, options));
  const result = stepMotorcycleLifecycle(state, { impact_speed: 6 });
  assert.equal(state.phase, "riding");
  assert.equal(result.phase, "fallen");
});
