import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { decideJunction, quadraticSweepRadius } from "../web/junction-conflicts.mjs";

const fixture = JSON.parse(readFileSync(
  new URL("./fixtures/junction-reservations.json", import.meta.url), "utf8",
));

for (const scenario of fixture.cases) {
  test(`shared junction fixture: ${scenario.name}`, () => {
    const result = decideJunction(
      scenario.requests,
      fixture.movements,
      fixture.conflict_distance_m,
      scenario.active_reservations ?? [],
    );
    assert.deepEqual(result.movement_conflicts, fixture.expected_movement_conflicts);
    assert.deepEqual(result.decisions, scenario.expected_decisions);
    assert.equal(result.live_integration, false);
    assert.equal(result.signal_phases, "not_modeled_or_inferred");
  });
}

test("reversing fixture request insertion order preserves tick/actor decisions", () => {
  const scenario = fixture.cases.find(
    item => item.name === "same-movement-contention-and-stable-actor-order",
  );
  const forward = decideJunction(
    scenario.requests, fixture.movements, fixture.conflict_distance_m,
  );
  const reversed = decideJunction(
    [...scenario.requests].reverse(), fixture.movements, fixture.conflict_distance_m,
  );
  assert.deepEqual(reversed, forward);
});

test("release requires fresh full-body proof and retries retain the reservation", () => {
  const movements = Object.fromEntries(["east_west", "north_south"].map(id => [id, fixture.movements[id]]));
  const request = { actor_id: "next", movement_id: "north_south", tick: 20,
    duration_ticks: 2, receiving_space_available: true, occupancy_proven: true, body: { length: 4, width: 2 } };
  const active = [{ actor_id: "incumbent", movement_id: "east_west", start_tick: 1, release_tick: 4,
    body: { length: 4, width: 2 } }];
  const evidence = { tick: 20, x: 16, y: 0, length: 4, width: 2, deck_proven: true, sweep_proven: true };
  for (const change of [null, { tick: 19 }, { x: 12 }, { deck_proven: false }, { sweep_proven: false }]) {
    const held = structuredClone(active);
    if (change) held[0].occupancy = { ...evidence, ...change };
    const result = decideJunction([request], movements, 1, held);
    assert.equal(result.decisions[0].status, "yield");
    assert.deepEqual(result.reservations, held);
  }
  const held = [{ ...active[0], occupancy: evidence }];
  const released = decideJunction([request], movements, 1, held);
  assert.equal(released.decisions[0].status, "reserved");
  assert.deepEqual(released.reservations.map(item => item.actor_id), ["next"]);
  const retry = decideJunction([request], movements, 1, released.reservations);
  assert.equal(retry.decisions[0].status, "already_reserved");
  assert.deepEqual(retry.reservations, released.reservations);
  const { occupancy_proven, ...unproven } = request;
  const unknown = decideJunction([unproven], movements, 1, held);
  assert.equal(unknown.decisions[0].reason, "occupancy_evidence_unavailable");
  assert.deepEqual(unknown.reservations, held);
  const unknownMovement = structuredClone(movements);
  delete unknownMovement.east_west.deck_proven;
  const denied = decideJunction([request], unknownMovement, 1, held);
  assert.equal(denied.decisions[0].reason, "movement_evidence_unavailable");
  assert.deepEqual(denied.reservations, held);
  const future = [{ actor_id: "future", movement_id: "east_west", start_tick: 40, release_tick: 42,
    body: { length: 4, width: 2 } }];
  assert.equal(decideJunction([request], movements, 1, future).decisions[0].status, "yield");
  assert.throws(() => decideJunction([request], movements, 1, [
    ...active, { actor_id: "other", movement_id: "north_south", start_tick: 40, release_tick: 42,
      body: { length: 4, width: 2 } },
  ]), /Conflicting active reservations/);
});

test("swept-body conflicts and reserved dimensions fail closed", () => {
  const movement = fixture.movements.east_west;
  const movements = {
    lower: { ...movement, path: [[-10, 0], [10, 0]] },
    upper: { ...movement, path: [[-10, 1.5], [10, 1.5]] },
  };
  const requests = ["lower", "upper"].map(key => ({
    actor_id: key, movement_id: key, tick: 1, duration_ticks: 1,
    receiving_space_available: true, occupancy_proven: true, body: { length: 4, width: 2 },
  }));
  let result = decideJunction(requests, movements, 1);
  assert.ok(result.movement_conflicts.some(pair => pair.join() === "lower,upper"));
  assert.deepEqual(result.decisions.map(decision => decision.status), ["reserved", "yield"]);
  movements.upper.path = [[-10, 8], [10, 8]];
  result = decideJunction(requests, movements, 1);
  assert.deepEqual(result.decisions.map(decision => decision.status), ["reserved", "reserved"]);
  delete movements.upper.sweep_radius_m;
  result = decideJunction(requests, movements, 1);
  assert.ok(result.decisions.every(decision => decision.reason === "movement_evidence_unavailable"));
  movements.upper.sweep_radius_m = 2.5;
  const tooLarge = { ...requests[0], body: { length: 6, width: 2 } };
  assert.equal(decideJunction([tooLarge], movements, 1).decisions[0].reason, "actor_sweep_evidence_unavailable");
  const { body, ...noBody } = requests[0];
  assert.equal(decideJunction([noBody], movements, 1).decisions[0].reason, "actor_sweep_evidence_unavailable");
  const incumbent = { actor_id: "lower", movement_id: "lower", start_tick: 1, release_tick: 2,
    body: { length: 4, width: 2 },
    occupancy: { tick: 20, x: 16, y: 0, length: 1, width: 1, deck_proven: true, sweep_proven: true } };
  const retry = { ...requests[0], tick: 20, body: { length: 4.1, width: 2 } };
  const mismatch = decideJunction([retry], movements, 1, [incumbent]);
  assert.equal(mismatch.decisions[0].reason, "actor_body_mismatch");
  assert.deepEqual(mismatch.reservations, [incumbent]);
  const { body: originalBody, ...legacy } = incumbent;
  const unknown = decideJunction([{ ...requests[1], tick: 20 }], movements, 1, [legacy]);
  assert.equal(unknown.decisions[0].reason, "movement_evidence_unavailable");
  assert.deepEqual(unknown.reservations, [legacy]);
  movements.upper.path = [[0, 0], [1e-200, 0]];
  assert.throws(() => decideJunction(requests, movements, 1), /unresolvable segment/);
  movements.upper.path = [[0, 0], [1e100, 0]];
  assert.throws(() => decideJunction(requests, movements, 1), /in bounds/);
});

test("quadratic sweep bound accounts for curve deviation", () => {
  const body = { length: 4, width: 2 };
  const radius = quadraticSweepRadius([0, 0], [5, 4], [10, 0], body);
  assert.ok(Math.abs(radius - (2 + Math.sqrt(5) + 1e-8)) < 1e-12);
  for (let i = 0; i <= 100; i++) {
    const progress = i / 100;
    assert.ok(8 * progress * (1 - progress) + Math.sqrt(5) <= radius);
  }
  const movements = {
    curve: { ...fixture.movements.east_west, path: [[0, 0], [10, 0]], sweep_radius_m: radius },
    parallel: { ...fixture.movements.east_west, path: [[0, 6], [10, 6]] },
  };
  const requests = ["curve", "parallel"].map(key => ({ actor_id: key, movement_id: key, tick: 1,
    duration_ticks: 1, receiving_space_available: true, occupancy_proven: true, body }));
  const result = decideJunction(requests, movements, 1);
  assert.ok(result.movement_conflicts.some(pair => pair.join() === "curve,parallel"));
  assert.deepEqual(result.decisions.map(item => item.status), ["reserved", "yield"]);
});
