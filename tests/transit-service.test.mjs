import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { webcrypto } from "node:crypto";
import {
  MAX_TICKS_PER_ADVANCE,
  TransitService,
} from "../web/transit-service.mjs";

if (!globalThis.crypto) globalThis.crypto = webcrypto;

const fixtureURL = name => new URL(`./fixtures/${name}`, import.meta.url);
const packageText = readFileSync(fixtureURL("transit-service-package.json"), "utf8");
const timeline = JSON.parse(readFileSync(fixtureURL("transit-service-timeline.json"), "utf8"));

function observe(snapshot) {
  const events = snapshot.events.map(event => {
    if (event.type === "stop_arrival")
      return `stop:${event.stop_id}@${event.tick}`;
    if (event.type === "passenger_exchange")
      return `exchange:${event.vehicle_id}:${event.stop_id}:` +
        `+${event.estimated_boarded}/-${event.estimated_alighted}` +
        `=${event.estimated_onboard_passengers}@${event.tick}`;
    if (event.type === "portal")
      return `${event.portal}:${event.distance_m}@${event.tick}`;
    if (event.type === "trip_complete") return `complete@${event.tick}`;
    return event.type;
  });
  return {
    tick: snapshot.tick,
    paused: snapshot.paused,
    vehicles: snapshot.vehicles.map(vehicle => [
      vehicle.id,
      Number(vehicle.distance_m.toFixed(6)),
      vehicle.status,
      vehicle.dwell_ticks_remaining,
      vehicle.in_district,
      vehicle.estimated_onboard_passengers,
      vehicle.estimated_passenger_capacity,
    ]),
    events,
  };
}

test("shared cross-runtime fixture matches stops, portals, pause, and lifecycle", async () => {
  const service = await TransitService.fromJSON(packageText, timeline.route_keys);
  for (const step of timeline.steps) {
    let snapshot;
    if (step.action === "snapshot") snapshot = service.snapshot();
    else if (step.action === "advance") snapshot = service.advance(step.ticks);
    else snapshot = service[step.action]();
    assert.deepEqual(observe(snapshot), step.expect);
    if (step.action === "snapshot")
      assert.deepEqual(snapshot.estimates, timeline.estimates);
  }
});

test("estimated passenger exchange is bounded and replay-stable", async () => {
  const capacityURL = fixtureURL("transit-service-capacity-package.json");
  const packageText = readFileSync(capacityURL, "utf8");
  const key = ["gmb", 8, 1];
  const service = await TransitService.fromJSON(packageText, [key]);
  const initial = service.snapshot();
  const vehicleId = initial.vehicles[0].id;
  assert.equal(initial.vehicles[0].estimated_onboard_passengers, 0);
  assert.equal(initial.vehicles[0].estimated_passenger_capacity, 16);
  assert.equal(initial.estimates.passenger_model,
    "deterministic_game_estimate_not_observed_demand");

  const finished = service.advance(8_000);
  const exchanges = finished.events.filter(event => event.type === "passenger_exchange");
  assert.deepEqual(exchanges.map(event => [
    event.stop_sequence,
    event.estimated_boarded,
    event.estimated_alighted,
    event.estimated_onboard_passengers,
  ]), [
    [1, 8, 0, 8],
    [2, 8, 3, 13],
    [3, 8, 5, 16],
    [4, 6, 6, 16],
    [5, 0, 16, 0],
  ]);
  assert.ok(exchanges.every(event => event.vehicle_id === vehicleId));
  assert.ok(exchanges.every(event =>
    event.estimated_onboard_passengers >= 0 &&
    event.estimated_onboard_passengers <= event.estimated_passenger_capacity &&
    event.estimated_passenger_capacity === 16));
  assert.deepEqual(finished.vehicles, []);

  const replay = await TransitService.fromJSON(packageText, [key]);
  assert.deepEqual(replay.advance(8_000), finished);
});

test("altered route data, scope, and missing hash are rejected", async () => {
  const alteredRoute = JSON.parse(packageText);
  alteredRoute.routes[0].path[1][0] = 21;
  await assert.rejects(
    TransitService.fromJSON(JSON.stringify(alteredRoute), timeline.route_keys),
    /version hash mismatch/,
  );

  const alteredScope = JSON.parse(packageText);
  alteredScope.route_scope.selected_routes[0].route_id = 8;
  await assert.rejects(
    TransitService.fromJSON(JSON.stringify(alteredScope), timeline.route_keys),
    /version hash mismatch/,
  );

  const missingHash = JSON.parse(packageText);
  delete missingHash.version;
  await assert.rejects(
    TransitService.fromJSON(JSON.stringify(missingHash), timeline.route_keys),
    /missing its version hash/,
  );
});

test("service bounds reject oversized advances", async () => {
  const service = await TransitService.fromJSON(packageText, timeline.route_keys);
  assert.throws(() => service.advance(MAX_TICKS_PER_ADVANCE + 1), /Advance ticks/);
  assert.throws(() => service.advance(true), /Advance ticks/);
});

test("current builder-produced district package hash is accepted", async () => {
  const realPackage = readFileSync(new URL("../data/route-package-validated-routes.json", import.meta.url), "utf8");
  const service = await TransitService.fromJSON(realPackage, [["bus", 1000492, 1]]);
  assert.equal(service.snapshot().vehicles.length, 1);
  assert.equal(service.snapshot().events[0].type, "departure");

  const packageData = JSON.parse(realPackage);
  const longRoutes = packageData.routes.map(route => ({
    route,
    length: route.path.slice(1).reduce((total, point, index) =>
      total + Math.hypot(point[0] - route.path[index][0], point[1] - route.path[index][1]), 0),
  })).filter(item => item.length > 15_000)
    .sort((a, b) => b.length - a.length).slice(0, 8);
  assert.equal(longRoutes.length, 8);
  const capacity = await TransitService.fromJSON(
    realPackage,
    longRoutes.map(({ route }) => [route.mode, route.route_id, route.direction]),
  );
  capacity.advance(100_000);
  const capped = capacity.advance(8_000);
  assert.equal(capped.vehicles.length, 16);
  assert.equal(capped.events.filter(event => event.type === "departure_skipped").length, 8);
  assert.deepEqual(new Set(capped.next_departure_ticks.map(item => item.tick)), new Set([162_000]));
  const departuresBefore = capped.events.filter(event => event.type === "departure").length;
  assert.equal(capacity.advance(1).events.filter(event => event.type === "departure").length,
    departuresBefore);
  await assert.rejects(TransitService.fromJSON(
    realPackage,
    packageData.routes.slice(0, 9).map(route => [route.mode, route.route_id, route.direction]),
  ), /Select between 1 and 8 routes/);
});
