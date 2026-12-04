import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  SimulationError, TransportSimulation, TRANSPORT_SIMULATION_VERSION,
} from "../web/transport-simulation.mjs";
import { RoadNetwork } from "../web/physics.mjs";

const load = name => JSON.parse(readFileSync(new URL(`./fixtures/${name}`, import.meta.url), "utf8"));
const close = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1e-8, `${actual} != ${expected}`);

test("disjoint straight and curved roads move and replay", () => {
  const fixture = load("transport-real-curve.json"), lane = fixture.actor.lane;
  const curved = { ...fixture.actor, x: lane.start[0], y: lane.start[1],
    heading: lane.curve.headings[0], speed: 0, curve_progress: 0 };
  const straight = { id: "straight", kind: "car", x: 1002, y: 1000, heading: 0, speed: 0,
    length: 2.61, width: 1.35, mass: 1200, lane: {
      start: [1000, 1000], end: [1100, 1000], speed: 5,
      road: { edge_id: "separate", way: 999, width: 3, offset: 1.5, estimated: true },
    } };
  const simulation = new TransportSimulation([curved, straight]);
  const replay = TransportSimulation.fromSnapshot(simulation.snapshot());
  for (let i = 0; i < 101; i++) {
    simulation.stepExternalActor(fixture.player);
    replay.stepExternalActor(fixture.player);
    assert.deepEqual(simulation.snapshot(), replay.snapshot());
    assert.ok(!simulation.events.some(event => ["contact", "blocked"].includes(event.type)));
  }
  assert.ok(simulation.actors.get("straight").x > straight.x);
  for (const key of ["x", "y", "heading", "curve_progress"])
    close(simulation.actors.get(curved.id)[key], fixture.after_100_ticks[key]);
  for (const [existing, birth] of [[curved, straight], [straight, curved]]) {
    const pending = new TransportSimulation([existing]);
    const { id, kind, length, width, mass, lane: birthLane } = birth;
    pending.scheduleExternalBirth({ id, kind, length, width, mass, lane: birthLane });
    pending.stepExternalActor(fixture.player);
    assert.equal(pending.events[0].outcome, "admitted");
  }
  const unsafe = structuredClone(straight);
  Object.assign(unsafe, { x: 152, y: -870 });
  unsafe.lane.start = [150, -870];
  unsafe.lane.end = [200, -870];
  assert.throws(() => new TransportSimulation([curved, unsafe]), /not independently disjoint/);
  const offLane = { ...structuredClone(straight), x: 170, y: -870 };
  assert.throws(() => new TransportSimulation([curved, offLane]), /not independently disjoint/);
  const unbounded = structuredClone(straight);
  delete unbounded.lane.road;
  assert.throws(() => new TransportSimulation([curved, unbounded]), /not independently disjoint/);
});

test("player road observation is tick-bound and deck remains unknown", () => {
  const player = { id: "__player__", kind: "taxi", x: 10, y: 10, heading: 0,
    speed: 0, length: 4.8, width: 1.8, mass: 1200 };
  const simulation = new TransportSimulation();
  simulation.stepExternalActor({ ...player, road_edge: "lower" });
  const first = simulation.snapshot();
  assert.deepEqual(first.player_road, { tick: 1, edge_id: "lower", deck: null });
  const replay = TransportSimulation.fromSnapshot(first);
  assert.deepEqual(TransportSimulation.fromSnapshot({ ...first, version: 14 }).snapshot().player_road,
    first.player_road);
  assert.deepEqual(TransportSimulation.fromSnapshot({ ...first, version: 15 }).snapshot().player_road,
    first.player_road);
  assert.deepEqual(TransportSimulation.fromSnapshot({ ...first, version: 16 }).snapshot().player_road,
    first.player_road);
  assert.deepEqual(TransportSimulation.fromSnapshot({ ...first, version: 17 }).snapshot().player_road,
    first.player_road);
  assert.deepEqual(TransportSimulation.fromSnapshot({ ...first, version: 18 }).snapshot().player_road,
    first.player_road);
  assert.deepEqual(TransportSimulation.fromSnapshot({ ...first, version: 19 }).snapshot().player_road,
    first.player_road);
  assert.deepEqual(TransportSimulation.fromSnapshot({ ...first, version: 20 }).snapshot().player_road,
    first.player_road);
  for (const timeline of [simulation, replay]) timeline.stepExternalActor({ ...player, road_edge: "upper" });
  assert.deepEqual(simulation.snapshot(), replay.snapshot());
  assert.deepEqual(simulation.snapshot().player_road, { tick: 2, edge_id: "upper", deck: null });
  const command = { seq: 1, paused: true, ticks: [{}] }, paused = simulation.execute(command);
  simulation.stepExternalActor({ ...player, road_edge: "lower" });
  assert.deepEqual(simulation.snapshot().player_road, paused.player_road);
  assert.deepEqual(simulation.execute(command), paused);
  simulation.execute({ seq: 2, paused: false, ticks: [{}] });
  assert.equal(simulation.snapshot().player_road, undefined);
  simulation.stepExternalActor(player);
  assert.equal(simulation.snapshot().player_road.edge_id, null);
  const invalid = simulation.snapshot();
  invalid.player_road.deck = "ground";
  assert.throws(() => TransportSimulation.fromSnapshot(invalid), /Invalid player road/);
  const before = simulation.snapshot();
  assert.throws(() => simulation.stepExternalActor({ ...player, road_edge: "" }), /Invalid external player road/);
  assert.deepEqual(simulation.snapshot(), before);
  const legacy = { ...first, version: 13 };
  delete legacy.player_road;
  assert.equal(TransportSimulation.fromSnapshot(legacy).snapshot().player_road, undefined);
});

test("player observation follows selected overlapping edge and road transition", () => {
  const nodes = { a: [0, 0], b: [40, 0], c: [80, 0], x: [0, 0], y: [40, 0] };
  const edges = [
    { id: "ab", a: "a", b: "b", way: 1, kind: "residential", layer: "0", bridge: "no", tunnel: "no" },
    { id: "bc", a: "b", b: "c", way: 2, kind: "residential", layer: "0", bridge: "no", tunnel: "no" },
    { id: "xy", a: "x", b: "y", way: 9, kind: "residential", layer: "1", bridge: "yes", tunnel: "no" },
  ];
  const roads = new RoadNetwork({ nodes, edges, bounds: [-10, -10, 200, 200], branch_levels: {},
    driving: { taxi_length: 2.61, taxi_width: 1.35, taxi_radius: 2.5, widths: { residential: 10 } } });
  const simulation = new TransportSimulation();
  const player = { id: "__player__", kind: "taxi", x: 20, y: 0, heading: 0,
    speed: 0, length: 2.61, width: 1.35, mass: 1500 };
  for (const selected of ["ab", "xy"]) {
    const result = roads.constrain({ x: 19, y: 0 }, { x: 20, y: 0 }, 0, roads.edges.get(selected), new Set());
    assert.equal(result.edge, selected);
    simulation.stepExternalActor({ ...player, x: result.x, y: result.y, road_edge: result.edge });
    assert.equal(simulation.snapshot().player_road.edge_id, selected);
    assert.equal(simulation.snapshot().player_road.deck, null);
  }
  const result = roads.constrain({ x: 39.9, y: 0 }, { x: 40.2, y: 0 }, 0, roads.edges.get("ab"), new Set());
  assert.equal(result.edge, "bc");
  simulation.stepExternalActor({ ...player, x: result.x, y: result.y, road_edge: result.edge });
  assert.equal(simulation.snapshot().player_road.edge_id, "bc");
});

test("curve reservation requires full-body clearance and an observer", () => {
  const fixture = load("transport-rotation-sweep.json"), actor = structuredClone(fixture.actor);
  Object.assign(actor, { x: 95, y: 0, heading: Math.PI / 2, curve_progress: 1,
    reserved: true, reservation_observer: "__player__" });
  actor.lane.curve.seam = .98;
  let simulation = new TransportSimulation([actor]);
  for (let i = 0; i < 120; i++) simulation.stepExternalActor(fixture.player);
  assert.equal(simulation.actors.get("turning").reserved, true);
  const snapshot = simulation.snapshot(), legacy = { ...snapshot, version: 12 };
  delete legacy.player_road;
  const { player_road, ...withoutPlayerRoad } = snapshot;
  assert.deepEqual(TransportSimulation.fromSnapshot(legacy).snapshot(), withoutPlayerRoad);
  const unsafeLegacy = structuredClone(legacy);
  delete unsafeLegacy.actors[0].reserved;
  delete unsafeLegacy.actors[0].reservation_observer;
  assert.throws(() => TransportSimulation.fromSnapshot(unsafeLegacy), /Invalid curve actor pose/);
  simulation = TransportSimulation.fromSnapshot(snapshot);
  const command = { seq: 1, paused: true, ticks: [{}] }, paused = simulation.execute(command);
  assert.deepEqual(simulation.execute(command), paused);
  assert.equal(paused.actors[0].reserved, true);
  const unreserved = structuredClone(actor);
  delete unreserved.reserved;
  delete unreserved.reservation_observer;
  assert.throws(() => new TransportSimulation([unreserved]), /Invalid curve actor pose/);
  actor.lane.curve.seam = .5;
  const clear = new TransportSimulation([actor]);
  clear.execute({ seq: 1, ticks: [{}] });
  assert.equal(clear.actors.get("turning").reserved, true);
  clear.stepExternalActor(fixture.player, {}, [2]);
  assert.equal(clear.actors.get("turning").reserved, true);
  clear.stepExternalActor(fixture.player);
  assert.equal(clear.actors.get("turning").reserved, undefined);
});

test("curve queue advances safely toward a stopped leader", () => {
  const fixture = load("transport-real-curve.json"), lane = fixture.actor.lane;
  const rear = { ...fixture.actor, id: "rear", x: lane.start[0], y: lane.start[1],
    heading: lane.curve.headings[0], speed: 0, curve_progress: 0 };
  const front = { ...fixture.actor, id: "front", x: lane.end[0], y: lane.end[1],
    heading: lane.curve.headings[1], speed: 0, curve_progress: 1 };
  const simulation = new TransportSimulation([rear, front]);
  const replay = TransportSimulation.fromSnapshot(simulation.snapshot());
  const minimumGap = Math.hypot(rear.length, rear.width) + 45 / 60;
  for (let i = 0; i < 1600; i++) {
    simulation.stepExternalActor(fixture.player);
    replay.stepExternalActor(fixture.player);
    assert.deepEqual(simulation.snapshot(), replay.snapshot());
    assert.ok(!simulation.events.some(event => ["contact", "blocked"].includes(event.type)));
    const a = simulation.actors.get("rear"), b = simulation.actors.get("front");
    assert.ok(Math.hypot(a.x - b.x, a.y - b.y) >= minimumGap - 1e-8);
    if (i === 599 || i === 1599) {
      for (const [key, value] of Object.entries(fixture[`queue_after_${i + 1}_ticks`])) close(a[key], value);
    }
  }
  assert.ok(simulation.actors.get("rear").curve_progress > .8);
  assert.equal(simulation.actors.get("front").curve_progress, 1);
  assert.equal(simulation.actors.get("rear").reserved, true);
  assert.equal(Math.hypot(simulation.actors.get("rear").vx, simulation.actors.get("rear").vy), 0);
});

test("reserved curve leader moves while follower waits", () => {
  const fixture = load("transport-real-curve.json"), lane = fixture.actor.lane, curve = lane.curve;
  const progress = .4;
  const point = [0, 1].map(i => (1 - progress) ** 2 * lane.start[i]
    + 2 * progress * (1 - progress) * curve.control[i] + progress ** 2 * lane.end[i]);
  const rear = { ...fixture.actor, id: "rear", x: lane.start[0], y: lane.start[1],
    heading: curve.headings[0], speed: 0, curve_progress: 0 };
  const front = { ...fixture.actor, id: "front", x: point[0], y: point[1],
    heading: curve.headings[0] + progress * (curve.headings[1] - curve.headings[0]),
    speed: 0, curve_progress: progress, reserved: true, reservation_observer: "__player__" };
  const simulation = new TransportSimulation([rear, front]);
  for (let i = 0; i < 60; i++) {
    simulation.stepExternalActor(fixture.player);
    assert.ok(!simulation.events.some(event => ["contact", "blocked"].includes(event.type)));
  }
  assert.ok(simulation.actors.get("front").curve_progress > progress);
  assert.equal(simulation.actors.get("rear").curve_progress, 0);
  assert.equal(simulation.actors.get("rear").reserved, undefined);
});

test("mixed-size curve queue keeps an exclusive reservation", () => {
  const fixture = load("transport-connected-queue.json"), front = fixture.mixed_front, rear = fixture.actors[1];
  const simulation = new TransportSimulation([front, rear]);
  const replay = TransportSimulation.fromSnapshot(simulation.snapshot());
  const minimumGap = (Math.hypot(front.length, front.width) + Math.hypot(rear.length, rear.width)) / 2 + 45 / 60;
  for (let i = 0; i < 600; i++) {
    simulation.stepExternalActor(fixture.player);
    replay.stepExternalActor(fixture.player);
    assert.deepEqual(simulation.snapshot(), replay.snapshot());
    assert.ok(!simulation.events.some(event => ["contact", "blocked"].includes(event.type)));
    const a = simulation.actors.get("front"), b = simulation.actors.get("rear");
    assert.ok(Math.hypot(a.x - b.x, a.y - b.y) >= minimumGap - 1e-8);
  }
  for (const [key, value] of Object.entries(fixture.mixed_after_600_ticks)) close(simulation.actors.get("rear")[key], value);
  assert.equal(simulation.actors.get("rear").reserved, true);
  const { lane } = front, { curve } = lane, progress = .4;
  const point = [0, 1].map(i => (1 - progress) ** 2 * lane.start[i]
    + 2 * progress * (1 - progress) * curve.control[i] + progress ** 2 * lane.end[i]);
  const moving = { ...front, x: point[0], y: point[1],
    heading: curve.headings[0] + progress * (curve.headings[1] - curve.headings[0]),
    curve_progress: progress, reserved: true, reservation_observer: "__player__" };
  const movingQueue = new TransportSimulation([moving, rear]);
  for (let i = 0; i < 60; i++) {
    movingQueue.stepExternalActor(fixture.player);
    assert.ok(!movingQueue.events.some(event => ["contact", "blocked"].includes(event.type)));
  }
  assert.ok(movingQueue.actors.get("front").curve_progress > progress);
  assert.equal(movingQueue.actors.get("rear").curve_progress, 0);
  assert.equal(movingQueue.actors.get("rear").reserved, undefined);
  assert.throws(() => new TransportSimulation([
    { ...front, reserved: true, reservation_observer: "__player__" },
    { ...rear, reserved: true, reservation_observer: "__player__" },
  ]), /reservation already held/);
  const mismatch = structuredClone(front);
  mismatch.lane.curve.corridors[0].start[0] += .000001;
  assert.throws(() => new TransportSimulation([mismatch, rear]), /not independently disjoint/);
});

test("connected curves keep follower separated and reject mismatches", () => {
  const fixture = load("transport-connected-queue.json");
  const simulation = new TransportSimulation(fixture.actors);
  const replay = TransportSimulation.fromSnapshot(simulation.snapshot());
  const minimumGap = Math.hypot(2.61, 1.35) + 45 / 60;
  for (let i = 0; i < 600; i++) {
    simulation.stepExternalActor(fixture.player);
    replay.stepExternalActor(fixture.player);
    assert.deepEqual(simulation.snapshot(), replay.snapshot());
    assert.ok(!simulation.events.some(event => ["contact", "blocked"].includes(event.type)));
    const front = simulation.actors.get("front"), rear = simulation.actors.get("rear");
    assert.ok(Math.hypot(front.x - rear.x, front.y - rear.y) >= minimumGap - 1e-8);
  }
  for (const [id, expected] of Object.entries(fixture.after_600_ticks))
    for (const [key, value] of Object.entries(expected)) close(simulation.actors.get(id)[key], value);
  for (const mismatch of ["way", "corridor", "offset"]) {
    const actors = structuredClone(fixture.actors), lane = actors[0].lane;
    if (mismatch === "way") lane.road.way++;
    else if (mismatch === "corridor") lane.curve.corridors[0].start[0] += .000001;
    else lane.road.offset += .01;
    assert.throws(() => new TransportSimulation(actors), /not independently disjoint/);
  }
});

test("disjoint curve births reserve independently and reject conflicts", () => {
  const fixture = load("transport-rotation-sweep.json"), first = fixture.actor;
  const second = structuredClone(first);
  second.id = "other";
  second.y += 500;
  const lane = second.lane;
  for (const point of [lane.start, lane.end, lane.curve.control,
    ...lane.curve.corridors.flatMap(corridor => [corridor.start, corridor.end])]) point[1] += 500;
  Object.assign(lane.road, { edge_id: "other-in", way: 3 });
  Object.assign(lane.transition, { edge_id: "other-out", way: 4 });
  const player = { ...fixture.player, y: -500 };
  const birth = source => Object.fromEntries(Object.entries(source)
    .filter(([key]) => !["x", "y", "heading", "speed"].includes(key)));
  let simulation = new TransportSimulation();
  simulation.scheduleExternalBirth(birth(first));
  simulation.stepExternalActor(player);
  simulation.scheduleExternalBirth(birth(second));
  const pending = simulation.snapshot();
  assert.equal(pending.pending_birth.tick, pending.tick + 1);
  const closed = TransportSimulation.fromSnapshot(pending);
  closed.stepExternalActor(player, {}, [4]);
  assert.equal(closed.events[0].outcome, "closure");
  assert.deepEqual([...closed.actors.keys()], ["turning"]);
  const unsafe = TransportSimulation.fromSnapshot(pending);
  unsafe.stepExternalActor({ ...player, x: second.x, y: second.y });
  assert.equal(unsafe.events[0].outcome, "safety");
  assert.deepEqual([...unsafe.actors.keys()], ["turning"]);
  simulation = TransportSimulation.fromSnapshot(pending);
  simulation.stepExternalActor(player);
  assert.equal(simulation.events[0].outcome, "admitted");
  for (let i = 0; i < 98; i++) simulation.stepExternalActor(player);
  const bodies = Object.fromEntries(simulation.snapshot().actors.map(body => [body.id, body]));
  assert.ok(Object.values(bodies).every(body => body.reserved));
  for (const [key, value] of Object.entries(fixture.after_100_ticks)) close(bodies.turning[key], value);
  for (const [key, value] of Object.entries(fixture.second_after_99_ticks)) close(bodies.other[key], value);
  const replay = TransportSimulation.fromSnapshot(simulation.snapshot());
  simulation.stepExternalActor(player, {}, [2]);
  replay.stepExternalActor(player, {}, [2]);
  assert.deepEqual(simulation.snapshot(), replay.snapshot());
  assert.equal(simulation.actors.get("turning").curve_progress, bodies.turning.curve_progress);
  assert.ok(simulation.actors.get("other").curve_progress > bodies.other.curve_progress);
  const command = { seq: 1, paused: true, ticks: [{}] }, paused = simulation.execute(command);
  assert.deepEqual(simulation.execute(command), paused);
  assert.deepEqual(paused.actors, simulation.snapshot().actors);
  const collision = TransportSimulation.fromSnapshot(replay.snapshot()), target = collision.actors.get("other");
  collision.stepExternalActor({ ...player, x: target.x, y: target.y });
  assert.equal(collision.actors.get("other").blocked, true);
  assert.equal(collision.actors.size, 2);

  const conflict = structuredClone(first);
  conflict.id = "conflict";
  conflict.lane.road.edge_id = "conflict-in";
  conflict.lane.transition.edge_id = "conflict-out";
  for (const point of [conflict.lane.start, conflict.lane.end, conflict.lane.curve.control,
    ...conflict.lane.curve.corridors.flatMap(corridor => [corridor.start, corridor.end])]) point[1] += 1;
  conflict.y += 1;
  assert.throws(() => new TransportSimulation([first, conflict]), /not independently disjoint/);
  const sharedEdge = structuredClone(second);
  sharedEdge.lane.road.edge_id = first.lane.road.edge_id;
  assert.throws(() => new TransportSimulation([first, sharedEdge]), /not independently disjoint/);
});

test("curved sweep gate, reservation, closure, contact and replay", () => {
  const { actor, player, after_100_ticks: expected } = load("transport-rotation-sweep.json");
  const simulation = new TransportSimulation([actor]);
  for (let i = 0; i < 100; i++) simulation.stepExternalActor(player);
  const first = simulation.snapshot(), vehicle = first.actors[0];
  for (const [key, value] of Object.entries(expected)) close(vehicle[key], value);
  assert.equal(vehicle.reserved, true);
  assert.equal(vehicle.reservation_observer, "__player__");
  const restored = TransportSimulation.fromSnapshot(first);
  const blind = TransportSimulation.fromSnapshot(first);
  blind.execute({ seq: 1, ticks: [{}] });
  assert.equal(blind.snapshot().actors[0].curve_progress, vehicle.curve_progress);
  assert.equal(blind.snapshot().actors[0].reserved, true);
  simulation.stepExternalActor(player, {}, [2]);
  restored.stepExternalActor(player, {}, [2]);
  assert.deepEqual(simulation.snapshot(), restored.snapshot());
  assert.equal(simulation.snapshot().actors[0].curve_progress, vehicle.curve_progress);
  simulation.stepExternalActor({ ...player, x: 80 });
  assert.equal(simulation.snapshot().actors[0].curve_progress, vehicle.curve_progress);
  const command = { seq: 1, paused: true, ticks: [{}] }, paused = simulation.execute(command);
  assert.deepEqual(simulation.execute(structuredClone(command)), paused);
  assert.equal(paused.actors[0].curve_progress, vehicle.curve_progress);
  simulation.paused = false;
  simulation.stepExternalActor(player);
  assert.ok(simulation.snapshot().actors[0].curve_progress > vehicle.curve_progress);
  for (let i = 0; i < 1500; i++) simulation.stepExternalActor(player);
  const finished = simulation.snapshot().actors[0];
  assert.equal(finished.curve_progress, 1);
  assert.equal(finished.reserved, undefined);
  assert.deepEqual([finished.x, finished.y, finished.heading], [95, 0, Math.PI / 2]);
  assert.deepEqual(TransportSimulation.fromSnapshot(simulation.snapshot()).snapshot(), simulation.snapshot());
  const contact = TransportSimulation.fromSnapshot(first);
  contact.stepExternalActor({ ...player, x: vehicle.x, y: vehicle.y });
  const stopped = contact.snapshot().actors[0];
  assert.equal(stopped.blocked, true);
  assert.equal(stopped.curve_progress, vehicle.curve_progress);
  assert.deepEqual([stopped.x, stopped.y, stopped.heading], [vehicle.x, vehicle.y, vehicle.heading]);
  assert.equal(stopped.reserved, true);
  assert.deepEqual(TransportSimulation.fromSnapshot(contact.snapshot()).snapshot(), contact.snapshot());
  const narrow = structuredClone(actor);
  narrow.lane.road.width = 5;
  for (const corridor of narrow.lane.curve.corridors) corridor.width = 5;
  assert.throws(() => new TransportSimulation([narrow]), /swept envelope/);
  const outside = structuredClone(actor);
  outside.lane.curve.control[1] = 4;
  assert.throws(() => new TransportSimulation([outside]), /swept envelope/);
  const gap = structuredClone(actor);
  gap.lane.curve.corridors[1].start[0] += 10;
  assert.throws(() => new TransportSimulation([gap]), /swept envelope/);
  const invalid = structuredClone(first);
  delete invalid.actors[0].reserved;
  delete invalid.actors[0].reservation_observer;
  assert.throws(() => TransportSimulation.fromSnapshot(invalid), /curve actor pose/);
  const { x, y, heading, speed, ...birth } = actor;
  let suppressed = new TransportSimulation();
  suppressed.scheduleExternalBirth(birth);
  suppressed = TransportSimulation.fromSnapshot(suppressed.snapshot());
  suppressed.stepExternalActor(player, {}, [2]);
  assert.equal(suppressed.events[0].outcome, "closure");
  assert.deepEqual(suppressed.snapshot().actors, []);
});

test("rectangular sweep accepts scaled vehicles on narrow real curve but rejects rotation", () => {
  const fixture = load("transport-real-curve.json");
  for (const [kind, length, width] of [["sedan", 4.920, 1.840], ["bus", 11.300, 2.550],
    ["green_minibus", 6.990, 2.080], ["red_minibus", 6.990, 2.080], ["van", 5.265, 1.950]]) {
    const actor = structuredClone(fixture.actor);
    Object.assign(actor, { kind, length: length * 2.61 / 4.4, width: width * 1.35 / 1.695 });
    assert.ok(Math.hypot(actor.length, actor.width) > actor.lane.road.width);
    const simulation = new TransportSimulation();
    simulation.scheduleExternalBirth(actor);
    simulation.stepExternalActor(fixture.player);
    assert.equal(simulation.events[0].outcome, "admitted");
    for (let i = 0; i < 100; i++) simulation.stepExternalActor(fixture.player);
    const checkpoint = simulation.snapshot();
    for (const [key, expected] of Object.entries(fixture.after_100_ticks)) close(checkpoint.actors[0][key], expected);
    assert.deepEqual(TransportSimulation.fromSnapshot(checkpoint).snapshot(), checkpoint);
    for (let i = 0; i < 1400; i++) simulation.stepExternalActor(fixture.player);
    assert.equal(simulation.snapshot().actors[0].curve_progress, 1);
    actor.lane.curve.headings[1] = actor.lane.curve.headings[0] + Math.PI;
    assert.throws(() => new TransportSimulation().scheduleExternalBirth(actor), /swept envelope/);
  }
});

test("real van bend crosses without losing speed", () => {
  const fixture = load("transport-real-van-bend.json"), { actor, player } = fixture;
  const simulation = new TransportSimulation();
  simulation.scheduleExternalBirth(actor);
  simulation.stepExternalActor(player);
  assert.equal(simulation.events[0].outcome, "admitted");
  for (let tick = 1; tick <= 300; tick++) {
    simulation.stepExternalActor(player);
    const snapshot = simulation.snapshot(), body = snapshot.actors[0];
    assert.ok(body.speed <= actor.lane.speed + 1e-8);
    if (tick === 100 || tick === 200) {
      for (const [key, expected] of Object.entries(fixture[`after_${tick}_ticks`]))
        close(body[key], expected);
      assert.deepEqual(TransportSimulation.fromSnapshot(snapshot).snapshot(), snapshot);
      const closed = TransportSimulation.fromSnapshot(snapshot);
      closed.stepExternalActor(player, {}, [actor.lane.transition.way]);
      assert.equal(closed.snapshot().actors[0].curve_progress, body.curve_progress);
    }
  }
  assert.equal(simulation.snapshot().actors[0].curve_progress, 1);
  assert.equal(simulation.snapshot().actors[0].reserved, undefined);
});

test("real graph curve birth and checkpoint match Python", () => {
  const fixture = load("transport-real-curve.json"), simulation = new TransportSimulation();
  simulation.scheduleExternalBirth(fixture.actor);
  simulation.stepExternalActor(fixture.player);
  assert.equal(simulation.events[0].outcome, "admitted");
  for (let i = 0; i < 100; i++) simulation.stepExternalActor(fixture.player);
  const body = simulation.snapshot().actors[0];
  for (const [key, value] of Object.entries(fixture.after_100_ticks)) close(body[key], value);
  assert.equal(body.reserved, true);
  assert.deepEqual(TransportSimulation.fromSnapshot(simulation.snapshot()).snapshot(), simulation.snapshot());
  let closedAtSeam = false;
  for (let i = 0; i < 600; i++) {
    simulation.stepExternalActor(fixture.player);
    const body = simulation.snapshot().actors[0];
    if (!closedAtSeam && body.curve_progress >= body.lane.curve.seam) {
      const branch = TransportSimulation.fromSnapshot(simulation.snapshot());
      branch.stepExternalActor(fixture.player, {}, [body.lane.transition.way]);
      assert.equal(branch.snapshot().actors[0].curve_progress, body.curve_progress);
      assert.equal(branch.snapshot().actors[0].reserved, true);
      closedAtSeam = true;
    }
  }
  assert.equal(closedAtSeam, true);
  const crossing = simulation.snapshot().actors[0];
  for (const [key, value] of Object.entries(fixture.after_700_ticks)) close(crossing[key], value);
  assert.ok(crossing.curve_progress > crossing.lane.curve.seam);
  assert.equal(crossing.reserved, true);
  for (let i = 0; i < 800; i++) simulation.stepExternalActor(fixture.player);
  const arrived = simulation.snapshot().actors[0];
  assert.equal(arrived.curve_progress, 1);
  assert.equal(arrived.reserved, undefined);
});

test("rotation endpoints can fit while swept body escapes", () => {
  const fixture = load("transport-rotation-blocker.json");
  const { length, width } = fixture.vehicle;
  const span = heading => length * Math.abs(Math.sin(heading)) + width * Math.abs(Math.cos(heading));
  assert.ok(span(fixture.start_heading) <= fixture.corridor_width);
  assert.ok(span(fixture.end_heading) <= fixture.corridor_width);
  assert.ok(span(Math.atan2(length, width)) > fixture.corridor_width);
  const source = { id: "turning", x: 5, y: 0, length, width, mass: 1200,
    lane: { start: [0, 0], end: [100, 0], speed: 5,
      curve: { start_heading: fixture.start_heading, end_heading: fixture.end_heading } } };
  assert.throws(() => new TransportSimulation([source]), /Unsupported lane geometry/);
});

test("incoming corridor bounds contact, pause, replay and infeasible overlap", () => {
  const fixture = load("transport-bend-contact.json");
  const actor = structuredClone(fixture.actor), player = fixture.player;
  actor.lane.corridor = fixture.incoming_corridor;
  const extent = (actor.length * Math.abs(Math.sin(actor.heading))
    + actor.width * Math.abs(Math.cos(actor.heading))) / 2;
  const simulation = new TransportSimulation([actor]);
  simulation.stepExternalActor(player, {}, [2]);
  let vehicle = simulation.snapshot().actors[0];
  close(vehicle.x, fixture.expected.bounded_x);
  close(vehicle.y, fixture.expected.bounded_y);
  assert.ok(vehicle.y + extent <= fixture.incoming_bounds.half_width);
  assert.equal(vehicle.heading, actor.heading);
  assert.equal(vehicle.reserved, undefined);
  assert.deepEqual(simulation.events, [{ type: "contact", actors: ["__player__", "road-1"] }]);
  const before = simulation.snapshot(), command = { seq: 1, paused: true, ticks: [{}] };
  const paused = simulation.execute(command);
  assert.deepEqual(simulation.execute(structuredClone(command)), paused);
  assert.deepEqual(paused.actors, before.actors);
  const restored = TransportSimulation.fromSnapshot(paused);
  simulation.paused = restored.paused = false;
  for (let i = 0; i < 300; i++) {
    const closed = i < 150 ? [2] : [];
    simulation.stepExternalActor({ ...player, x: -100 }, {}, closed);
    restored.stepExternalActor({ ...player, x: -100 }, {}, closed);
    vehicle = simulation.snapshot().actors[0];
    assert.ok(Math.abs(vehicle.y) + extent <= fixture.incoming_bounds.half_width);
    assert.equal(vehicle.heading, actor.heading);
    assert.equal(vehicle.reserved, undefined);
  }
  assert.deepEqual(simulation.snapshot(), restored.snapshot());
  assert.equal(vehicle.speed, 0);
  const infeasible = new TransportSimulation([actor]);
  infeasible.stepExternalActor({ ...player, x: actor.x, y: actor.y, speed: 0 }, {}, [2]);
  vehicle = infeasible.snapshot().actors[0];
  assert.equal(vehicle.blocked, true);
  assert.ok(Math.abs(vehicle.y) + extent <= fixture.incoming_bounds.half_width);
  assert.ok(infeasible.events.some(event => event.type === "blocked"
    && event.reason === "unresolved_contact"));
  for (const corridor of [{ start: [0, 0], end: [0, 0], width: 3 },
    { start: [-10, 0], end: [20, 0], width: 1 },
    { start: [-1e308, 0], end: [1e308, 0], width: 3 }]) {
    const invalid = structuredClone(actor);
    invalid.lane.corridor = corridor;
    assert.throws(() => new TransportSimulation([invalid]), SimulationError);
  }
  assert.throws(() => new TransportSimulation([{ ...actor, reserved: true }]), SimulationError);
});

test("rotated corridor contact remains replayable", () => {
  const fixture = load("transport-bend-contact.json");
  const actor = structuredClone(fixture.actor), player = structuredClone(fixture.player);
  actor.lane.corridor = fixture.incoming_corridor;
  const angle = Math.PI / 180, cosine = Math.cos(angle), sine = Math.sin(angle);
  const rotate = ([x, y]) => [x * cosine - y * sine, x * sine + y * cosine];
  for (const body of [actor, player]) {
    [body.x, body.y] = rotate([body.x, body.y]);
    body.heading += angle;
  }
  for (const geometry of [actor.lane, actor.lane.corridor]) {
    for (const key of ["start", "end"]) geometry[key] = rotate(geometry[key]);
  }
  const simulation = new TransportSimulation([actor]);
  simulation.stepExternalActor(player, {}, [2]);
  const restored = TransportSimulation.fromSnapshot(simulation.snapshot());
  assert.deepEqual(restored.snapshot(), simulation.snapshot());
  const body = restored.snapshot().actors[0];
  const side = -body.x * sine + body.y * cosine;
  const extent = (actor.length * Math.sin(Math.PI / 12) + actor.width * Math.cos(Math.PI / 12)) / 2;
  assert.ok(side + extent <= fixture.incoming_bounds.half_width);
});

test("naive bend chord contact escapes the incoming lane", () => {
  const { actor, player, incoming_bounds: bounds, expected } = load("transport-bend-contact.json");
  const yExtent = body => (body.length * Math.abs(Math.sin(body.heading))
    + body.width * Math.abs(Math.cos(body.heading))) / 2;
  for (const body of [actor, player]) {
    const xExtent = (body.length * Math.abs(Math.cos(body.heading))
      + body.width * Math.abs(Math.sin(body.heading))) / 2;
    assert.ok(body.x - xExtent >= bounds.left);
    assert.ok(body.x + xExtent <= bounds.right);
    assert.ok(Math.abs(body.y) + yExtent(body) <= bounds.half_width);
  }
  const simulation = new TransportSimulation([actor]);
  simulation.stepExternalActor(player, {}, [2]);
  const vehicle = simulation.snapshot().actors[0];
  assert.deepEqual(simulation.events, [{ type: "contact", actors: ["__player__", "road-1"] }]);
  assert.equal(vehicle.blocked, undefined);
  close(actor.y + yExtent(actor), expected.before_outer);
  close(vehicle.x, expected.actor_x);
  close(vehicle.y, expected.actor_y);
  close(vehicle.y + yExtent(vehicle), expected.after_outer);
  assert.ok(vehicle.y + yExtent(vehicle) > bounds.half_width);
  const restored = TransportSimulation.fromSnapshot(simulation.snapshot());
  restored.paused = true;
  restored.stepExternalActor(player, {}, [2]);
  assert.deepEqual(restored.snapshot().actors, simulation.snapshot().actors);
  restored.paused = false;
  simulation.stepExternalActor(player, {}, [2]);
  restored.stepExternalActor(player, {}, [2]);
  assert.deepEqual(restored.snapshot(), simulation.snapshot());
  const unsupported = structuredClone(actor);
  unsupported.lane.transition.curve = [[20, 0]];
  assert.throws(() => new TransportSimulation([unsupported]), SimulationError);
  const misplacedCurve = structuredClone(actor);
  misplacedCurve.lane.curve = { control: [20, 0], end: actor.lane.end };
  assert.throws(() => new TransportSimulation([misplacedCurve]), /Unsupported lane geometry/);
  const { x, y, heading, speed, ...birth } = misplacedCurve;
  assert.throws(() => new TransportSimulation().scheduleExternalBirth(birth), /Unsupported lane geometry/);
});

test("transition reservation survives replay and waits for receiving space", () => {
  const { actor, player, expected } = load("transport-transition.json");
  let simulation = new TransportSimulation([actor]);
  simulation.stepExternalActor(player);
  const first = simulation.snapshot();
  assert.equal(first.actors[0].reserved, true);
  assert.equal(first.actors[0].reservation_observer, "__player__");
  assert.ok(Math.abs(first.actors[0].x - expected.reservation_x_after_tick) < 1e-8);
  const withoutPlayer = TransportSimulation.fromSnapshot(first);
  withoutPlayer.execute({ seq: 1, ticks: [{}] });
  assert.equal(withoutPlayer.snapshot().actors[0].x, first.actors[0].x);
  assert.equal(withoutPlayer.snapshot().actors[0].reserved, true);
  withoutPlayer.stepExternalActor(player);
  assert.ok(withoutPlayer.snapshot().actors[0].x > first.actors[0].x);
  const interrupted = TransportSimulation.fromSnapshot(first);
  for (let i = 0; i < 10; i++) interrupted.stepExternalActor({ ...player, x: 54 });
  assert.equal(interrupted.snapshot().actors[0].x, first.actors[0].x);
  assert.equal(interrupted.snapshot().actors[0].reserved, true);
  const command = { seq: 1, paused: true, ticks: [{}] }, paused = simulation.execute(command);
  assert.deepEqual(simulation.execute(structuredClone(command)), paused);
  simulation = TransportSimulation.fromSnapshot(paused);
  simulation.stepExternalActor(player);
  assert.deepEqual(simulation.snapshot().actors, first.actors);
  simulation.paused = false;
  for (let i = 0; i < 120; i++) simulation.stepExternalActor(player);
  const arrived = simulation.snapshot().actors[0];
  assert.ok(Math.abs(arrived.x - expected.clear_x_after_121_ticks) < 1e-8);
  assert.equal(arrived.reserved, undefined);
  for (let i = 0; i < 800; i++) simulation.stepExternalActor(player, {}, [1]);
  const end = simulation.snapshot().actors[0];
  assert.ok(Math.abs(end.x - (100 - actor.length / 2)) < 1e-8);
  assert.ok(end.speed < 1e-8);

  const blocked = new TransportSimulation([actor]);
  for (let i = 0; i < 300; i++) blocked.stepExternalActor({ ...player, x: 54 });
  const stopped = blocked.snapshot().actors[0];
  assert.ok(Math.abs(stopped.x - expected.blocked_receiver_x) < 1e-8);
  assert.equal(stopped.speed, 0);
  assert.equal(stopped.reserved, undefined);
  blocked.stepExternalActor(player);
  assert.equal(blocked.snapshot().actors[0].reserved, true);
  const blind = new TransportSimulation([actor]);
  for (let seq = 1; seq <= 20; seq++) blind.execute({ seq, ticks: Array.from({ length: 18 }, () => ({})) });
  assert.ok(blind.snapshot().actors[0].x + actor.length / 2 <= 50);
  assert.equal(blind.snapshot().actors[0].reserved, undefined);
  const roundingEdge = new TransportSimulation([{ ...actor, x: 48.6950000001 }]);
  roundingEdge.execute({ seq: 1, ticks: [{}] });
  assert.equal(roundingEdge.snapshot().actors[0].x, 48.6950000001);
});

test("closed receiving seam contains contact before and during crossing", () => {
  const { actor, player, expected } = load("transport-transition.json");
  for (const [x, reserved, expectedX] of [[48.69, false, expected.closed_contact_x],
    [49.5, true, expected.straddling_closure_x]]) {
    const source = { ...actor, x };
    if (reserved) Object.assign(source, { reserved: true, reservation_observer: "__player__" });
    const simulation = new TransportSimulation([source]);
    simulation.stepExternalActor({ ...player, x: x - 2 }, {}, [2]);
    const current = simulation.snapshot().actors[0];
    assert.ok(Math.abs(current.x - expectedX) < 1e-8);
    assert.equal(current.blocked, true);
    assert.equal(Boolean(current.reserved), reserved);
    assert.ok(simulation.events.some(event => event.type === "blocked"
      && event.reason === "unresolved_contact"));
    const restored = TransportSimulation.fromSnapshot(simulation.snapshot());
    restored.paused = true;
    restored.stepExternalActor(player, {}, [2]);
    assert.deepEqual(restored.snapshot().actors[0], current);
    restored.paused = false;
    restored.stepExternalActor(player, {}, [2]);
    assert.ok(Math.abs(restored.snapshot().actors[0].x - expectedX) < 1e-8);
  }
  const simulation = new TransportSimulation([
    { ...actor, x: 50.5, reserved: true, reservation_observer: "__player__" },
  ]);
  simulation.stepExternalActor({ ...player, x: 52.5 }, {}, [1]);
  assert.equal(simulation.snapshot().actors[0].x, 50.5);
  assert.equal(simulation.snapshot().actors[0].blocked, true);
});

test("transition reservations are exclusive and validated", () => {
  const { actor, player } = load("transport-transition.json");
  const trailing = { ...actor, id: "road-2", x: 42 };
  const simulation = new TransportSimulation([actor, trailing]);
  simulation.stepExternalActor(player);
  assert.deepEqual(simulation.snapshot().actors.filter(a => a.reserved).map(a => a.id), ["road-1"]);
  for (let i = 0; i < 500; i++) {
    simulation.stepExternalActor(player);
    assert.ok(simulation.snapshot().actors.filter(a => a.reserved).length <= 1);
  }
  assert.ok(simulation.snapshot().actors.every(a => a.x - a.length / 2 >= 50));
  assert.throws(() => new TransportSimulation([
    { ...actor, reserved: true, reservation_observer: "__player__" },
    { ...trailing, reserved: true, reservation_observer: "__player__" },
  ]));
  for (const change of [{ at: -1 }, { edge_id: "incoming" }, { way: true }]) {
    const invalid = structuredClone(actor);
    Object.assign(invalid.lane.transition, change);
    assert.throws(() => new TransportSimulation([invalid]), SimulationError);
  }
  for (const invalid of [{ ...actor, x: 50 }, { ...actor, heading: .1 },
    { ...actor, reservation_observer: "__player__" }])
    assert.throws(() => new TransportSimulation([invalid]), SimulationError);
});

test("closed-road contact cannot push a vehicle past its endpoint", () => {
  const { actor, player } = load("transport-road-lane.json"), lane = actor.lane;
  let dx = lane.end[0] - lane.start[0], dy = lane.end[1] - lane.start[1];
  const distance = Math.hypot(dx, dy);
  dx /= distance;
  dy /= distance;
  const x = lane.end[0] - dx * (actor.length / 2 + .01), y = lane.end[1] - dy * (actor.length / 2 + .01);
  const heading = Math.atan2(dy, dx), simulation = new TransportSimulation([{ ...actor, x, y, heading }]);
  const external = { ...player, x: x - dx * 2, y: y - dy * 2, heading };
  const corrected = simulation.stepExternalActor(external, {}, [lane.road.way]);
  const vehicle = simulation.snapshot().actors[0];
  const progress = (vehicle.x - lane.start[0]) * dx + (vehicle.y - lane.start[1]) * dy;
  assert.ok(progress <= distance - actor.length / 2 + 1e-8);
  assert.ok(Math.hypot(external.x - corrected.x, external.y - corrected.y) <= .5 + 1e-8);
  assert.equal(vehicle.blocked, true);
  assert.deepEqual(simulation.events.find(event => event.type === "blocked"),
    { type: "blocked", actors: ["__player__", "road-1"], reason: "unresolved_contact" });
  const restored = TransportSimulation.fromSnapshot(simulation.snapshot());
  const withoutPlayer = restored.execute({ seq: 1, ticks: [{}] });
  assert.equal(withoutPlayer.actors[0].blocked, true);
  assert.deepEqual(withoutPlayer.actors[0].blocked_by, ["__player__"]);
  restored.paused = true;
  restored.stepExternalActor(external, {}, [lane.road.way]);
  assert.equal(restored.snapshot().actors[0].blocked, true);
  restored.paused = false;
  restored.stepExternalActor(player, {}, [lane.road.way]);
  assert.equal(restored.snapshot().actors[0].blocked, undefined);
});

test("feasible contact redistributes correction and preserves impulse", () => {
  const { actor, player } = load("transport-road-lane.json"), lane = actor.lane;
  let dx = lane.end[0] - lane.start[0], dy = lane.end[1] - lane.start[1];
  const distance = Math.hypot(dx, dy);
  dx /= distance;
  dy /= distance;
  const x = lane.end[0] - dx * (actor.length / 2 + .01), y = lane.end[1] - dy * (actor.length / 2 + .01);
  const heading = Math.atan2(dy, dx), simulation = new TransportSimulation([{ ...actor, x, y, heading }]);
  const external = { ...player, x: x - dx * 2.45, y: y - dy * 2.45, heading, speed: 5 };
  const corrected = simulation.stepExternalActor(external, {}, [lane.road.way]);
  const vehicle = simulation.snapshot().actors[0];
  const progress = (vehicle.x - lane.start[0]) * dx + (vehicle.y - lane.start[1]) * dy;
  assert.ok(progress <= distance - actor.length / 2 + 1e-8);
  assert.equal(vehicle.blocked, undefined);
  assert.ok(Math.hypot(vehicle.x - corrected.x, vehicle.y - corrected.y) >= actor.length - 1e-8);
  assert.ok(corrected.vx * dx + corrected.vy * dy < 5);
  assert.ok(simulation.events.some(event => event.type === "contact"));
  simulation.refreshExternalBlocks(external);
  assert.equal(simulation.snapshot().actors[0].blocked, true);
  simulation.refreshExternalBlocks(player);
  assert.equal(simulation.snapshot().actors[0].blocked, undefined);
});

test("infeasible road contact stays blocked through replay and pause", () => {
  const lane = { start: [0, 0], end: [4.5, 0], speed: 5,
    road: { edge_id: "test", way: 1, width: 2.5, offset: 0, estimated: true } };
  const actors = ["a", "b"].map(id => ({
    id, x: 2.25, y: 0, heading: 0, speed: 0, length: 4, width: 2, mass: 1200, lane,
  }));
  const simulation = new TransportSimulation(actors), command = { seq: 1, ticks: [{}] };
  const result = simulation.execute(command);
  assert.deepEqual(simulation.execute(structuredClone(command)), result);
  assert.deepEqual(result.events.find(event => event.type === "blocked"),
    { type: "blocked", actors: ["a", "b"], reason: "unresolved_contact" });
  for (const actor of result.actors) {
    assert.equal(actor.blocked, true);
    assert.ok(actor.x >= 2 && actor.x <= 2.5);
    assert.ok(Math.abs(actor.y) <= .25 + 1e-8);
  }
  const paused = simulation.execute({ seq: 2, paused: true, ticks: [{}] });
  assert.ok(paused.actors.every(actor => actor.blocked));
  assert.deepEqual(TransportSimulation.fromSnapshot(paused).snapshot(), simulation.snapshot());
});

test("shared graph lane fixture follows, stops at endpoint and respects player", () => {
  const fixture = load("transport-road-lane.json"), { actor, player } = fixture, lane = actor.lane;
  let dx = lane.end[0] - lane.start[0], dy = lane.end[1] - lane.start[1];
  const distance = Math.hypot(dx, dy);
  dx /= distance;
  dy /= distance;
  let simulation = new TransportSimulation();
  simulation.scheduleExternalBirth(actor);
  simulation = TransportSimulation.fromSnapshot(simulation.snapshot());
  simulation.stepExternalActor(player);
  assert.equal(simulation.events[0].outcome, "admitted");
  for (let i = 0; i < 900; i++) {
    simulation.stepExternalActor(player);
    assert.deepEqual(simulation.events, []);
  }
  let vehicle = simulation.snapshot().actors[0];
  let progress = (vehicle.x - lane.start[0]) * dx + (vehicle.y - lane.start[1]) * dy;
  close(progress, distance - actor.length / 2);
  close(vehicle.speed, 0);
  assert.deepEqual(vehicle.lane.road, lane.road);

  simulation = new TransportSimulation();
  simulation.scheduleExternalBirth(actor);
  simulation.stepExternalActor(player);
  const obstacle = { ...player, x: lane.start[0] + dx * 18, y: lane.start[1] + dy * 18,
    heading: Math.atan2(dy, dx) };
  for (let i = 0; i < 400; i++) {
    simulation.stepExternalActor(obstacle);
    assert.deepEqual(simulation.events, []);
  }
  vehicle = simulation.snapshot().actors[0];
  progress = (vehicle.x - lane.start[0]) * dx + (vehicle.y - lane.start[1]) * dy;
  assert.ok(progress <= 18 - actor.length / 2 - player.length / 2 - 2 + 1e-8);
  close(vehicle.speed, 0);
});

test("graph lane closure suppresses birth and stops an existing actor", () => {
  const { actor, player } = load("transport-road-lane.json"), closed = [actor.lane.road.way];
  const simulation = new TransportSimulation();
  simulation.scheduleExternalBirth(actor);
  simulation.stepExternalActor(player, {}, closed);
  assert.equal(simulation.events[0].outcome, "closure");
  assert.deepEqual(simulation.snapshot().actors, []);
  simulation.scheduleExternalBirth(actor);
  simulation.stepExternalActor(player);
  const before = simulation.snapshot().actors[0];
  simulation.stepExternalActor(player, {}, closed);
  const stopped = simulation.snapshot().actors[0];
  assert.equal(stopped.x, before.x);
  assert.equal(stopped.y, before.y);
  assert.equal(stopped.speed, 0);
  simulation.stepExternalActor(player);
  assert.ok(simulation.snapshot().actors[0].speed > 0);
});

test("graph lane validates estimated metadata and stops if displaced", () => {
  const { actor, player } = load("transport-road-lane.json");
  for (const [field, value] of [["estimated", false], ["width", 1.5], ["way", true], ["offset", -1]]) {
    const invalid = structuredClone(actor);
    invalid.lane.road[field] = value;
    assert.throws(() => new TransportSimulation().scheduleExternalBirth(invalid), SimulationError);
  }
  const simulation = new TransportSimulation();
  simulation.scheduleExternalBirth(actor);
  simulation.stepExternalActor(player);
  const lane = actor.lane, dx = lane.end[0] - lane.start[0], dy = lane.end[1] - lane.start[1];
  const distance = Math.hypot(dx, dy), vehicle = simulation.actors.get(actor.id);
  vehicle.x -= dy / distance * 2;
  vehicle.y += dx / distance * 2;
  const before = simulation.snapshot().actors[0];
  simulation.stepExternalActor(player);
  const after = simulation.snapshot().actors[0];
  assert.equal(after.x, before.x);
  assert.equal(after.y, before.y);
  assert.equal(after.speed, 0);
});

test("external admission requires the current player pose and survives snapshot and pause", () => {
  const fixture = load("transport-admission.json");
  let simulation = new TransportSimulation();
  simulation.scheduleExternalBirth(fixture.commands[0].birth.actor);
  const pending = simulation.snapshot();
  simulation = TransportSimulation.fromSnapshot(pending);
  assert.throws(() => simulation.execute({ seq: 1, paused: false, ticks: [{}] }), /External player pose required/);
  assert.deepEqual(simulation.snapshot(), pending);
  const external = { ...fixture.actors[0], id: "__player__" };
  assert.throws(() => simulation.stepExternalActor({ ...external, id: "other" }), /External player pose required/);
  assert.deepEqual(simulation.snapshot(), pending);
  assert.throws(() => simulation.stepExternalActor(external, { a: { throttle: 2 } }), /between -1 and 1/);
  assert.deepEqual(simulation.snapshot(), pending);
  simulation.paused = true;
  simulation.stepExternalActor(external);
  assert.equal(simulation.tick, 0);
  simulation.paused = false;
  simulation.stepExternalActor(external);
  assert.equal(simulation.events[0].outcome, "admitted");
  assert.deepEqual([...simulation.actors.keys()], ["a"]);
  close(simulation.actors.get("a").x, 2.0008680555555554);

  const blocked = new TransportSimulation();
  blocked.scheduleExternalBirth(fixture.commands[0].birth.actor);
  blocked.stepExternalActor({ ...external, x: 2 });
  assert.equal(blocked.events[0].outcome, "safety");
  assert.equal(blocked.actors.size, 0);
});

test("external player is additional to the 72 traffic actor cap", () => {
  const fixture = load("transport-admission.json");
  for (const [size, outcome] of [[71, "admitted"], [72, "capacity"]]) {
    const actors = Array.from({ length: size }, (_, i) => ({
      ...fixture.actors[0], id: String(i), x: 1000 + i * 20, y: 1000,
    }));
    const simulation = new TransportSimulation(actors);
    simulation.scheduleExternalBirth(fixture.commands[0].birth.actor);
    simulation.stepExternalActor({ ...fixture.actors[0], id: "__player__" });
    assert.equal(simulation.events[0].outcome, outcome);
    assert.equal(simulation.actors.size, 72);
    assert.equal(simulation.actors.has("__player__"), false);
  }
});

test("cache-busted module exposes the same protocol version", async () => {
  const module = await import("../web/transport-simulation.mjs?v=transport-21");
  assert.equal(TRANSPORT_SIMULATION_VERSION, 21);
  assert.equal(module.TRANSPORT_SIMULATION_VERSION, TRANSPORT_SIMULATION_VERSION);
  assert.equal(module.TransportSimulation.fromSnapshot(new TransportSimulation().snapshot()).tick, 0);
  assert.throws(() => module.TransportSimulation.fromSnapshot({ version: 9 }), /version mismatch/);
});

test("existing timeline fixture remains matched", () => {
  const fixture = load("transport-timeline.json");
  const simulation = new TransportSimulation(fixture.actors);
  for (const [index, command] of fixture.commands.entries()) {
    const result = simulation.execute(command), expected = fixture.expected[index];
    assert.equal(result.version, expected.version);
    assert.equal(result.tick, expected.tick);
    assert.deepEqual(result.ack, expected.ack);
    assert.deepEqual(result.events, expected.events);
    for (const [i, vehicle] of result.actors.entries())
      for (const field of ["x", "y", "heading", "vx", "vy"])
        close(vehicle[field], expected.actors[i][field]);
  }
});

test("long shared replay stays within the Python drift bound", () => {
  const fixture = load("transport-drift.json");
  const timeline = load(fixture.timeline_fixture);
  const simulation = new TransportSimulation(timeline.actors);
  let seq = 0;
  for (let repeat = 0; repeat < fixture.repeats; repeat++)
    for (const command of timeline.commands)
      simulation.execute({ ...command, seq: ++seq });

  const result = simulation.snapshot();
  assert.equal(result.tick, fixture.expected.tick);
  assert.equal(result.seq, fixture.expected.seq);
  let maxError = 0;
  for (const [index, actor] of result.actors.entries()) {
    assert.equal(actor.id, fixture.expected.actors[index].id);
    for (const field of ["x", "y", "heading", "vx", "vy"])
      maxError = Math.max(maxError, Math.abs(actor[field] - fixture.expected.actors[index][field]));
  }
  assert.ok(maxError <= fixture.tolerance, `max drift ${maxError} exceeds ${fixture.tolerance}`);
});

test("shared admission fixture acknowledges births before tick admission and replays", () => {
  const fixture = load("transport-admission.json");
  let simulation = new TransportSimulation(fixture.actors);
  for (const [index, command] of fixture.commands.entries()) {
    const result = simulation.execute(command), expected = fixture.expected[index];
    assert.deepEqual(simulation.execute(structuredClone(command)), result);
    assert.equal(result.tick, expected.tick);
    assert.deepEqual(result.actors.map(vehicle => vehicle.id), expected.ids);
    assert.deepEqual(result.admissions, expected.admissions);
    assert.equal(result.pending_birth?.tick, expected.pending_tick);
    if (expected.a) {
      close(result.actors[0].x, expected.a[0]);
      close(result.actors[0].vx, expected.a[1]);
    }
    simulation = TransportSimulation.fromSnapshot(result);
  }
});

test("full capacity suppresses upstream births without removing actors", () => {
  const fixture = load("transport-admission.json");
  const actors = [...fixture.actors, ...Array.from({ length: 71 }, (_, i) => ({
    id: String(i), x: 1000 + i * 20, y: 1000, heading: 0, speed: 0,
    length: 4.8, width: 1.8, mass: 1200,
  }))];
  const simulation = new TransportSimulation(actors), before = simulation.snapshot().actors;
  simulation.execute(fixture.commands[0]);
  const result = simulation.execute({ seq: 2, ticks: [{}, {}] });
  assert.equal(result.admissions[0].outcome, "capacity");
  assert.equal(result.actors.length, 72);
  assert.deepEqual(result.actors, before);
});

test("admission rechecks the player's latest pose", () => {
  const fixture = load("transport-admission.json");
  const simulation = new TransportSimulation([{ ...fixture.actors[0], x: 470, speed: -45 }]);
  const scheduled = simulation.execute({ ...fixture.commands[0], ticks: Array.from({ length: 18 }, () => ({})) });
  assert.equal(scheduled.pending_birth.tick, 19);
  assert.ok(scheduled.actors[0].x < 460);
  const result = simulation.execute({ seq: 2, ticks: [{}] });
  assert.equal(result.admissions[0].outcome, "safety");
  assert.deepEqual(result.actors.map(vehicle => vehicle.id), ["player"]);
});

test("invalid or duplicate pending births fail without timeline changes", () => {
  const fixture = load("transport-admission.json");
  const simulation = new TransportSimulation(fixture.actors), before = simulation.snapshot();
  const original = fixture.commands[0].birth;
  for (const birth of [null, {}, { player_id: "missing", actor: {} },
    { ...original, actor: { id: "a", x: 1 } },
    { ...original, actor: { ...original.actor, mass: true } },
    { ...original, actor: { ...original.actor, id: "player" } }]) {
    assert.throws(() => simulation.execute({ seq: 1, paused: false, ticks: [{}], birth }), SimulationError);
    assert.deepEqual(simulation.snapshot(), before);
  }
  assert.throws(() => simulation.execute({ ...fixture.commands[0], paused: true }), /while paused/);
  const scheduled = simulation.execute(fixture.commands[0]);
  for (const tick of [0, true]) {
    const invalid = structuredClone(scheduled);
    invalid.pending_birth.tick = tick;
    assert.throws(() => TransportSimulation.fromSnapshot(invalid), SimulationError);
  }
  const invalid = structuredClone(scheduled);
  invalid.pending_birth.actor.x = 600;
  assert.throws(() => TransportSimulation.fromSnapshot(invalid), /pose/);
  assert.throws(() => simulation.execute({ ...fixture.commands[0], seq: 2 }), /already pending/);
});

test("birth enters at the upstream end of a rotated lane", () => {
  const fixture = load("transport-admission.json");
  const simulation = new TransportSimulation([{ ...fixture.actors[0], x: 0, y: 500 }]);
  const command = structuredClone(fixture.commands[0]);
  command.birth.actor.lane = { start: [0, -100], end: [0, 1100], speed: 10 };
  const scheduled = simulation.execute(command), pending = scheduled.pending_birth.actor;
  close(pending.x, 0);
  close(pending.y, -98);
  const result = simulation.execute({ seq: 2, ticks: [{}] });
  assert.equal(result.admissions[0].outcome, "admitted");
  assert.ok(result.actors[0].y > -98);
});

test("shared lane fixture queues behind the player and resumes", () => {
  const fixture = load("transport-lane.json");
  const simulation = new TransportSimulation(fixture.actors);
  let seq = 0;
  for (const phase of fixture.phases) {
    let actors;
    for (let i = 0; i < phase.commands * phase.ticks; i++) {
      const result = simulation.execute({ seq: ++seq, ticks: [phase.controls] });
      actors = Object.fromEntries(result.actors.map(vehicle => [vehicle.id, vehicle]));
      assert.deepEqual(result.events, []);
      assert.ok(actors.front.x - actors.rear.x >= 6 - 1e-8);
      assert.ok(actors.player.x - actors.front.x >= 6 - 1e-8);
    }
    for (const [id, [x, speed]] of Object.entries(phase.expected)) {
      close(actors[id].x, x);
      close(actors[id].speed, speed);
    }
  }
});

test("lane state survives pause, replay and rebase; invalid inputs are atomic", () => {
  const fixture = load("transport-lane.json");
  const simulation = new TransportSimulation(fixture.actors);
  const paused = simulation.execute({ seq: 1, paused: true, ticks: [{}] });
  assert.equal(paused.tick, 0);
  const command = { seq: 2, paused: false, ticks: Array.from({ length: 18 }, () => ({})) };
  const result = simulation.execute(command);
  assert.deepEqual(simulation.execute(structuredClone(command)), result);
  const restored = TransportSimulation.fromSnapshot(result);
  assert.throws(() => TransportSimulation.fromSnapshot({ ...result, version: 1 }), /version mismatch/);
  const next = { seq: 3, ticks: Array.from({ length: 18 }, () => ({})) };
  assert.deepEqual(restored.execute(next), simulation.execute(next));
  const before = simulation.snapshot();
  assert.throws(() => simulation.execute({ seq: 4, paused: true, ticks: [{}, { front: {} }] }),
    /cannot receive controls/);
  assert.deepEqual(simulation.snapshot(), before);
  for (const lane of [null, { start: [0, 0], end: [0, 0], speed: 1 },
    { start: [0, 0], end: [1, 0], speed: true }, { start: [0, 0], end: [10001, 0], speed: 1 }]) {
    assert.throws(() => new TransportSimulation([{ ...fixture.actors[0], lane }]), SimulationError);
  }
  const other = structuredClone(fixture.actors);
  other[1].lane.end = [101, 0];
  assert.throws(() => new TransportSimulation(other), /not independently disjoint/);
});

test("following handles proven disjoint straight lanes", () => {
  const horizontal = { start: [0, 0], end: [200, 0], speed: 10 };
  const vertical = { start: [100, 100], end: [100, 300], speed: 10 };
  const makeVehicle = (id, x, y, heading, lane) => ({
    id, kind: "car", x, y, heading, speed: 5, length: 4, width: 2, mass: 1200, lane,
  });
  const simulation = new TransportSimulation([
    makeVehicle("h-front", 40, 0, 0, horizontal),
    makeVehicle("h-rear", 20, 0, 0, horizontal),
    makeVehicle("v-front", 100, 140, Math.PI / 2, vertical),
    makeVehicle("v-rear", 100, 120, Math.PI / 2, vertical),
  ]);
  for (let seq = 1; seq <= 60; seq++) simulation.execute({ seq, ticks: [{}] });
  const actors = simulation.actors;
  assert.ok(actors.get("h-front").x > 40);
  close(actors.get("h-front").y, 0);
  assert.ok(actors.get("v-front").y > 140);
  close(actors.get("v-front").x, 100);
  assert.ok(actors.get("h-front").x - actors.get("h-rear").x >= 6 - 1e-8);
  assert.ok(actors.get("v-front").y - actors.get("v-rear").y >= 6 - 1e-8);

  const crossing = makeVehicle("crossing", 100, -20, Math.PI / 2,
    { start: [100, -100], end: [100, 100], speed: 10 });
  const horizontalActor = makeVehicle("horizontal", 0, 0, 0, horizontal);
  assert.throws(() => new TransportSimulation([horizontalActor, crossing]),
    /not independently disjoint/);
});

test("rotated lane ignores an off-lane obstruction and stops for a crossing player", () => {
  const fixture = load("transport-lane.json");
  const npc = { ...fixture.actors[0], x: 0, y: 0, heading: Math.PI / 2,
    lane: { start: [0, 0], end: [0, 100], speed: 10 } };
  const player = { ...fixture.actors[2], x: 10, y: 12 };
  const simulation = new TransportSimulation([npc, player]);
  for (let seq = 1; seq <= 240; seq++) simulation.execute({ seq, ticks: [{}] });
  assert.ok(simulation.actors.get("front").y > 12);
  player.x = 0;
  const blocked = new TransportSimulation([npc, player]);
  for (let seq = 1; seq <= 240; seq++) {
    const result = blocked.execute({ seq, ticks: [{}] });
    assert.deepEqual(result.events, []);
  }
  close(blocked.actors.get("front").y, 7);
});

test("fast mixed-size traffic contact is detected after a separated start", () => {
  const first = { id: "a", kind: "car", x: -4.25, y: 0, heading: 0, speed: 45,
    length: 4.8, width: 1.8, mass: 1200 };
  const bus = { id: "bus", kind: "bus", x: 4.25, y: 0, heading: Math.PI, speed: 45,
    length: 10, width: 2.5, mass: 9000 };
  assert.ok(bus.x - first.x > (first.length + bus.length) / 2);
  const simulation = new TransportSimulation([first, bus]);
  const result = simulation.execute({ seq: 1, ticks: [{}] });
  assert.deepEqual(result.events, [{ type: "contact", actors: ["a", "bus"] }]);
  const [a, second] = result.actors;
  assert.ok(second.x - a.x >= (a.length + second.length) / 2 - .01);
  assert.ok(a.speed < 45);
  assert.ok(second.speed < 45);
});

test("steering rotation causes contact from a separated start", () => {
  const vehicles = () => [
    { id: "a", x: 0, y: 0, heading: 0, speed: 45, length: 4.8, width: 1.8, mass: 1200 },
    { id: "b", x: 0, y: 1.83, heading: 0, speed: 0, length: 4.8, width: 1.8, mass: 1200 },
  ];
  assert.ok(1.83 > (1.8 + 1.8) / 2);

  const straight = new TransportSimulation(vehicles()).execute({ seq: 1, ticks: [{}] });
  assert.deepEqual(straight.events, []);

  const turning = new TransportSimulation(vehicles()).execute({
    seq: 1, ticks: [{ a: { steer: 1 } }],
  });
  assert.deepEqual(turning.events, [{ type: "contact", actors: ["a", "b"] }]);
  assert.ok(turning.actors[0].heading > 0);
});