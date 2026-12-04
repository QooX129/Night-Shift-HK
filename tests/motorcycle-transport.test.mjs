import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { SimulationError, TransportSimulation } from "../web/transport-simulation.mjs";

const fixture = JSON.parse(readFileSync(new URL("./fixtures/transport-motorcycle.json", import.meta.url), "utf8"));

test("unknown recovery clearance is rejected without advancing the bike", () => {
  const sim = new TransportSimulation([fixture.bike]), before = sim.snapshot();
  assert.throws(() => sim.stepExternalActor(fixture.player, {}, [], ["unknown"]), SimulationError);
  assert.deepEqual(sim.snapshot(), before);
});

test("contact, clearance, pause, replay and second impact", () => {
  const sim = new TransportSimulation([fixture.bike, fixture.car]), player = fixture.player;
  sim.stepExternalActor(player);
  const bike = sim.actors.get("bike"), car = sim.actors.get("car");
  assert.equal(bike.motorcycle_lifecycle.phase, "fallen");
  assert.equal(bike.vx, 0);
  assert.ok(sim.events.some(event => event.type === "contact"));
  assert.equal(sim.actors.size, 2);
  Object.assign(car, { x: bike.x - 2.2, y: bike.y, vx: 8, vy: 0 });
  sim.stepExternalActor(player, {}, [], ["bike"]);
  assert.equal(bike.motorcycle_lifecycle.elapsed, 0);
  assert.ok(sim.events.some(event => event.type === "contact"));
  assert.ok(sim.actors.has("bike"));
  Object.assign(car, { x: 30, y: 0, vx: 0, vy: 0 });
  const position = [bike.x, bike.y];
  sim.stepExternalActor(player, { bike: { throttle: 1 } });
  assert.deepEqual([bike.x, bike.y], position);
  assert.equal(bike.vx, 0);
  for (let i = 0; i < 65; i++) sim.stepExternalActor(player);
  assert.deepEqual([bike.motorcycle_lifecycle.phase, bike.motorcycle_lifecycle.elapsed], ["fallen", 60]);
  car.x = bike.x + 4;
  sim.stepExternalActor(player, {}, [], ["bike"]);
  assert.equal(bike.motorcycle_lifecycle.phase, "fallen");
  car.x = 30;
  sim.stepExternalActor(player, {}, [], ["bike"]);
  assert.equal(bike.motorcycle_lifecycle.phase, "getting_up");
  for (let i = 0; i < 30; i++) sim.stepExternalActor(player, {}, [], ["bike"]);
  sim.paused = true;
  const paused = sim.snapshot();
  sim.stepExternalActor(player, {}, [], ["bike"]);
  assert.deepEqual(sim.snapshot(), paused);
  sim.paused = false;
  const restored = TransportSimulation.fromSnapshot(sim.snapshot());
  for (const current of [sim, restored]) {
    const b = current.actors.get("bike"), c = current.actors.get("car");
    Object.assign(c, { x: b.x - 2.2, y: b.y, vx: 8, vy: 0 });
    current.stepExternalActor(player, {}, [], ["bike"]);
    assert.deepEqual([b.motorcycle_lifecycle.phase, b.motorcycle_lifecycle.elapsed], ["fallen", 0]);
  }
  assert.deepEqual(sim.snapshot(), restored.snapshot());
  Object.assign(car, { x: 30, y: 0, vx: 0, vy: 0 });
  for (let i = 0; i < 150; i++) sim.stepExternalActor(player, {}, [], ["bike"]);
  assert.deepEqual([bike.motorcycle_lifecycle.phase, bike.motorcycle_lifecycle.elapsed], ["remounting", 0]);
  car.x = bike.x + 4;
  sim.stepExternalActor(player, {}, [], ["bike"]);
  assert.equal(bike.motorcycle_lifecycle.elapsed, 0);
  Object.assign(car, { x: bike.x - 2.2, y: bike.y, vx: 8, vy: 0 });
  sim.stepExternalActor(player, {}, [], ["bike"]);
  assert.deepEqual([bike.motorcycle_lifecycle.phase, bike.motorcycle_lifecycle.elapsed], ["fallen", 0]);
  Object.assign(car, { x: 30, y: 0, vx: 0, vy: 0 });
  for (let i = 0; i < 210; i++) sim.stepExternalActor(player, {}, [], ["bike"]);
  assert.equal(bike.motorcycle_lifecycle.phase, "riding");
  assert.equal(bike.id, "bike");
});

test("subthreshold contact does not trigger a fall", () => {
  const sim = new TransportSimulation([fixture.bike, { ...fixture.car, speed: 5 }]);
  sim.stepExternalActor(fixture.player);
  assert.ok(sim.events.some(event => event.type === "contact"));
  assert.equal(sim.actors.get("bike").motorcycle_lifecycle.phase, "riding");
});

test("subthreshold push blocks recovery despite prior clearance", () => {
  const bike = { ...fixture.bike, motorcycle_lifecycle:
    { bike_id: "bike", bike_solid: true, phase: "fallen", elapsed: 60 } };
  const sim = new TransportSimulation([bike, { ...fixture.car, speed: 1 }]);
  sim.stepExternalActor(fixture.player, {}, [], ["bike"]);
  const actor = sim.actors.get("bike");
  assert.ok(sim.events.some(event => event.type === "contact"));
  assert.notDeepEqual([actor.x, actor.y], [0, 0]);
  assert.deepEqual([actor.motorcycle_lifecycle.phase, actor.motorcycle_lifecycle.elapsed], ["fallen", 60]);

  Object.assign(sim.actors.get("car"), { x: 30, y: 0, vx: 0, vy: 0 });
  sim.stepExternalActor(fixture.player, {}, [], ["bike"]);
  assert.equal(actor.motorcycle_lifecycle.phase, "getting_up");
});

test("lane bike stays solid and does not drive while fallen", () => {
  const bike = { ...fixture.bike, lane: { start: [-100, 0], end: [100, 0], speed: 5 } };
  const sim = new TransportSimulation([bike]);
  sim.stepExternalActor({ ...fixture.player, x: -2.2, speed: 8 });
  const actor = sim.actors.get("bike"), position = [actor.x, actor.y];
  assert.equal(actor.motorcycle_lifecycle.phase, "fallen");
  assert.ok(sim.events.some(event => event.type === "contact"));
  for (let i = 0; i < 10; i++) sim.stepExternalActor(fixture.player);
  assert.deepEqual([actor.x, actor.y], position);
  assert.equal(actor.vx, 0);
  assert.ok(actor.lane);
});

test("snapshot validation and duplicate commands", () => {
  const sim = new TransportSimulation([fixture.bike, fixture.car]), snapshot = sim.snapshot();
  delete snapshot.actors[0].motorcycle_lifecycle;
  assert.throws(() => TransportSimulation.fromSnapshot(snapshot), SimulationError);
  assert.throws(() => new TransportSimulation([{ ...fixture.bike, motorcycle_lifecycle:
    { bike_id: "wrong", bike_solid: true, phase: "fallen", elapsed: 0 } }]), SimulationError);
  const command = { seq: 1, ticks: [{}] }, result = sim.execute(command);
  assert.equal(result.actors[0].motorcycle_lifecycle.phase, "fallen");
  assert.deepEqual(sim.execute(command), result);
});
