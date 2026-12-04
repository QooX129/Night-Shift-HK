import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";

test("browser transport timeline matches the shared server fixture", async ({ page }) => {
  const fixture = JSON.parse(readFileSync(
    new URL("../fixtures/transport-timeline.json", import.meta.url), "utf8",
  ));
  await page.goto("/api/health");
  const results = await page.evaluate(async fixtureData => {
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const simulation = new TransportSimulation(fixtureData.actors);
    return fixtureData.commands.map(command => simulation.execute(command));
  }, fixture);

  for (const [index, expected] of fixture.expected.entries()) {
    const actual = results[index];
    expect(actual.version).toBe(expected.version);
    expect(actual.tick).toBe(expected.tick);
    expect(actual.seq).toBe(expected.seq);
    expect(actual.ack).toEqual(expected.ack);
    expect(actual.events).toEqual(expected.events);
    for (const [actorIndex, expectedActor] of expected.actors.entries()) {
      expect(actual.actors[actorIndex].id).toBe(expectedActor.id);
      for (const field of ["x", "y", "heading", "vx", "vy"])
        expect(actual.actors[actorIndex][field]).toBeCloseTo(expectedActor[field], 7);
    }
  }
});

test("browser command replay and pause do not advance simulation twice", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async () => {
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const actors = [{
      id: "player", x: 0, y: 0, heading: 0, speed: 0, length: 4.8, width: 1.8, mass: 1200,
    }];
    const simulation = new TransportSimulation(actors);
    const paused = simulation.execute({
      seq: 1, paused: true, ticks: [{ player: { throttle: 1 } }],
    });
    const duplicate = simulation.execute({
      seq: 1, paused: true, ticks: [{ player: { throttle: 1 } }],
    });
    const resumed = simulation.execute({
      seq: 2, paused: false, ticks: [{ player: { throttle: 1 } }],
    });
    const predicted = new TransportSimulation(actors);
    const server = new TransportSimulation(actors);
    const first = { seq: 1, ticks: Array.from({ length: 6 }, () => ({ player: { throttle: 1 } })) };
    const second = { seq: 2, ticks: Array.from({ length: 6 }, () => ({ player: { steer: .2 } })) };
    predicted.execute(first);
    const prediction = predicted.execute(second);
    const acknowledged = server.execute(first);
    const rebased = TransportSimulation.fromSnapshot(acknowledged);
    const corrected = rebased.execute(second);
    const sparse = new TransportSimulation(Array.from({ length: 72 }, (_, index) => ({
      id: String(index), x: index * 20, y: 0, heading: 0, speed: 0,
      length: 4.8, width: 1.8, mass: 1200,
    })));
    const sparseResult = sparse.execute({ seq: 1, ticks: [{}] });
    return { paused, duplicate, resumed, prediction, corrected, sparseResult };
  });
  expect(result.paused.tick).toBe(0);
  expect(result.paused.actors[0].x).toBe(0);
  expect(result.duplicate).toEqual(result.paused);
  expect(result.resumed.tick).toBe(1);
  expect(result.resumed.actors[0].x).toBeGreaterThan(0);
  expect(result.corrected).toEqual(result.prediction);
  expect(result.sparseResult.actors).toHaveLength(72);
  expect(result.sparseResult.events).toEqual([]);
});

test("browser replays disjoint straight and curved traffic together", async ({ page }) => {
  const fixture = JSON.parse(readFileSync(
    new URL("../fixtures/transport-real-curve.json", import.meta.url), "utf8",
  ));
  await page.goto("/api/health");
  const result = await page.evaluate(async ({ actor, player }) => {
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const lane = actor.lane;
    const curved = { ...actor, x: lane.start[0], y: lane.start[1],
      heading: lane.curve.headings[0], speed: 0, curve_progress: 0 };
    const straight = { id: "straight", kind: "car", x: 1002, y: 1000, heading: 0, speed: 0,
      length: 2.61, width: 1.35, mass: 1200, lane: {
        start: [1000, 1000], end: [1100, 1000], speed: 5,
        road: { edge_id: "separate", way: 999, width: 3, offset: 1.5, estimated: true },
      } };
    const simulation = new TransportSimulation([curved, straight]);
    for (let tick = 0; tick < 101; tick++) simulation.stepExternalActor(player);
    const checkpoint = simulation.snapshot();
    const replay = TransportSimulation.fromSnapshot(checkpoint);
    for (let tick = 0; tick < 10; tick++) {
      simulation.stepExternalActor(player, {}, [lane.road.way]);
      replay.stepExternalActor(player, {}, [lane.road.way]);
    }
    return { checkpoint, final: simulation.snapshot(), replay: replay.snapshot() };
  }, fixture);
  const curve = result.checkpoint.actors.find(actor => actor.id === fixture.actor.id);
  const after = result.final.actors.find(actor => actor.id === fixture.actor.id);
  for (const key of ["x", "y", "heading", "curve_progress"]) {
    expect(curve[key]).toBeCloseTo(fixture.after_100_ticks[key], 7);
    expect(after[key]).toBe(curve[key]);
  }
  expect(result.final.actors.find(actor => actor.id === "straight").x)
    .toBeGreaterThan(result.checkpoint.actors.find(actor => actor.id === "straight").x);
  expect(result.final).toEqual(result.replay);
});

test("browser curved queue matches server checkpoints and replay", async ({ page }) => {
  const fixture = JSON.parse(readFileSync(
    new URL("../fixtures/transport-real-curve.json", import.meta.url), "utf8",
  ));
  await page.goto("/api/health");
  const result = await page.evaluate(async ({ actor, player }) => {
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const lane = actor.lane;
    const rear = { ...actor, id: "rear", x: lane.start[0], y: lane.start[1],
      heading: lane.curve.headings[0], speed: 0, curve_progress: 0 };
    const front = { ...actor, id: "front", x: lane.end[0], y: lane.end[1],
      heading: lane.curve.headings[1], speed: 0, curve_progress: 1 };
    const simulation = new TransportSimulation([rear, front]);
    let restored, checkpoint, contacts = 0;
    for (let tick = 1; tick <= 1600; tick++) {
      simulation.stepExternalActor(player);
      contacts += simulation.events.filter(event => ["contact", "blocked"].includes(event.type)).length;
      if (tick === 600) {
        checkpoint = simulation.snapshot();
        restored = TransportSimulation.fromSnapshot(checkpoint);
      } else if (restored) restored.stepExternalActor(player);
    }
    return { checkpoint, final: simulation.snapshot(), replay: restored.snapshot(), contacts };
  }, fixture);
  for (const [snapshot, expected] of [[result.checkpoint, fixture.queue_after_600_ticks],
    [result.final, fixture.queue_after_1600_ticks]]) {
    const rear = snapshot.actors.find(actor => actor.id === "rear");
    for (const [key, value] of Object.entries(expected)) expect(rear[key]).toBeCloseTo(value, 7);
  }
  expect(result.final).toEqual(result.replay);
  expect(result.contacts).toBe(0);
});

test("browser mixed-size queue follows the shared server checkpoint", async ({ page }) => {
  const fixture = JSON.parse(readFileSync(
    new URL("../fixtures/transport-connected-queue.json", import.meta.url), "utf8",
  ));
  await page.goto("/api/health");
  const result = await page.evaluate(async ({ mixed_front, actors, player }) => {
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const simulation = new TransportSimulation([mixed_front, actors[1]]);
    const replay = TransportSimulation.fromSnapshot(simulation.snapshot());
    let contacts = 0;
    for (let tick = 0; tick < 600; tick++) {
      simulation.stepExternalActor(player);
      replay.stepExternalActor(player);
      contacts += simulation.events.filter(event => ["contact", "blocked"].includes(event.type)).length;
    }
    return { final: simulation.snapshot(), replay: replay.snapshot(), contacts };
  }, fixture);
  const rear = result.final.actors.find(actor => actor.id === "rear");
  for (const [key, value] of Object.entries(fixture.mixed_after_600_ticks)) expect(rear[key]).toBeCloseTo(value, 7);
  expect(result.final).toEqual(result.replay);
  expect(result.contacts).toBe(0);
});

test("browser connected curves follow the shared server checkpoint", async ({ page }) => {
  const fixture = JSON.parse(readFileSync(
    new URL("../fixtures/transport-connected-queue.json", import.meta.url), "utf8",
  ));
  await page.goto("/api/health");
  const result = await page.evaluate(async ({ actors, player }) => {
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const simulation = new TransportSimulation(actors);
    const replay = TransportSimulation.fromSnapshot(simulation.snapshot());
    let contacts = 0;
    for (let tick = 0; tick < 600; tick++) {
      simulation.stepExternalActor(player);
      replay.stepExternalActor(player);
      contacts += simulation.events.filter(event => ["contact", "blocked"].includes(event.type)).length;
    }
    return { final: simulation.snapshot(), replay: replay.snapshot(), contacts };
  }, fixture);
  for (const [id, expected] of Object.entries(fixture.after_600_ticks)) {
    const actor = result.final.actors.find(item => item.id === id);
    for (const [key, value] of Object.entries(expected)) expect(actor[key]).toBeCloseTo(value, 7);
  }
  expect(result.final).toEqual(result.replay);
  expect(result.contacts).toBe(0);
});

test("browser transition reserves space and contains closed-seam contact", async ({ page }) => {
  const fixture = JSON.parse(readFileSync(
    new URL("../fixtures/transport-transition.json", import.meta.url), "utf8",
  ));
  await page.goto("/api/health");
  const result = await page.evaluate(async ({ actor, player }) => {
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const simulation = new TransportSimulation([actor]);
    simulation.stepExternalActor(player);
    const reserved = simulation.snapshot();
    const paused = simulation.execute({ seq: 1, paused: true, ticks: [{}] });
    const restored = TransportSimulation.fromSnapshot(paused);
    restored.stepExternalActor(player);
    const stillPaused = restored.snapshot();
    const closed = new TransportSimulation([{ ...actor, x: 48.69 }]);
    closed.stepExternalActor({ ...player, x: 46.69 }, {}, [2]);
    return { reserved, paused, stillPaused, closed: closed.snapshot() };
  }, fixture);
  expect(result.reserved.actors[0].x).toBeCloseTo(fixture.expected.reservation_x_after_tick, 8);
  expect(result.reserved.actors[0].reserved).toBe(true);
  expect(result.stillPaused.actors).toEqual(result.reserved.actors);
  expect(result.closed.actors[0].x).toBeCloseTo(fixture.expected.closed_contact_x, 8);
  expect(result.closed.actors[0].blocked).toBe(true);
});
