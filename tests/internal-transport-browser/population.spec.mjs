import { test, expect } from "@playwright/test";

const unsafe = process.env.INTERNAL_POPULATION_UNSAFE === "1";
for (const mode of ["2d", "3d"]) {
  test(`autonomous curved population ${unsafe ? "suppresses an unsafe birth" : "traverses the road pair"} in ${mode}`, async ({ page }) => {
    test.setTimeout(240000);
    await page.addInitScript(view => localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
      defaultView: view, reducedMotion: true,
    })), mode);
    let first, second, duplicate, paused, map, multiFailed, multiDuplicate, multiPaused;
    const admissions = [];
    await page.route("**/api/map?**", async route => {
      const response = await route.fetch();
      map = await response.json();
      await route.fulfill({ response });
    });
    await page.route("**/commands", async route => {
      const request = route.request().postDataJSON();
      const response = await route.fetch();
      const body = await response.json();
      if (request.command.action === "move") {
        admissions.push(...(body.transport.admissions ?? []));
        if (!first) {
          first = { request, body };
          await page.waitForTimeout(500);
        } else if (!second) {
          second = { request, body };
          await page.waitForTimeout(500);
          return route.abort("failed");
        } else if (request.seq === second.request.seq) duplicate = { request, body };
        else if (!unsafe && !multiFailed && body.transport.actors.length >= 2) {
          multiFailed = { request, body };
          return route.abort("failed");
        } else if (multiFailed && request.seq === multiFailed.request.seq) multiDuplicate = { request, body };
      } else if (second && request.command.action === "pause" && request.command.paused) {
        if (multiDuplicate) multiPaused = body;
        else paused = body;
      }
      await route.fulfill({ response });
    });
    await page.goto("/");
    await expect(page.locator("#start")).toBeEnabled({ timeout: 90000 });
    expect(map.transport_simulation.enabled).toBe(false);
    await page.evaluate(async () => {
      window.__populationFrames = [];
      const { MapView } = await import("/map.mjs?v=traffic-footprint-1");
      const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
      for (const [view, prototype] of [["2d", MapView.prototype], ["3d", Map3DView.prototype]]) {
        const render = prototype.render;
        prototype.render = function(car, state, ...args) {
          const result = render.call(this, car, state, ...args);
          if (state?.internal_transport && (view === "3d" || !this.compact))
            window.__populationFrames.push({ view, tick: state.transport.tick,
              vehicles: (state.transport.vehicles ?? []).map(vehicle => ({
                id: vehicle.id, kind: vehicle.kind, edge: vehicle.edge, point: vehicle.point,
              })) });
          return result;
        };
      }
    });
    await page.locator("#start").click();
    const skip = page.getByRole("button", { name: "Skip story" });
    if (await skip.isVisible()) await skip.click();
    await expect(page.locator("#retry")).toBeVisible({ timeout: 45000 });

    const pending = first.body.transport.pending_birth;
    const edgeId = pending.actor.lane.road.edge_id;
    const nextEdgeId = pending.actor.lane.transition.edge_id;
    expect(first.body.internal_transport).toBe(true);
    expect(first.body.transport.actors).toEqual([]);
    expect(pending.tick).toBe(first.body.input_ack.tick_end + 1);
    expect(pending.actor.id).toBe("internal-road-1");
    expect(pending.actor.kind).toBe("taxi");
    expect(edgeId).toBeTruthy();
    expect(nextEdgeId).toBeTruthy();
    expect(edgeId).not.toBe(nextEdgeId);
    expect(pending.actor.lane.curve).toBeTruthy();
    expect(second.body.transport.admissions).toEqual([{
      type: "admission", actors: ["internal-road-1"], outcome: unsafe ? "safety" : "admitted",
    }]);
    expect(second.body.transport.actors.map(actor => actor.id)).toEqual(unsafe ? [] : ["internal-road-1"]);
    expect(second.body.input_ack.tick_start).toBe(first.body.input_ack.tick_end);
    if (!unsafe) {
      expect(second.body.transport.actors[0].reserved).toBe(true);
      const frames = await page.evaluate(() => window.__populationFrames);
      expect(frames.some(frame => frame.view === mode && frame.tick >= pending.tick
        && frame.vehicles.some(vehicle => vehicle.id === "internal-road-1"))).toBe(true);
    }
    await page.locator("#retry").click();
    await expect(page.locator("#pause-dialog")).toBeVisible();
    expect(duplicate).toEqual(second);
    expect(paused.transport.tick).toBe(second.body.transport.tick);
    expect(paused.transport.actors).toEqual(second.body.transport.actors);
    if (!unsafe) {
      await page.locator("#resume").click();
      await expect(page.locator("#retry")).toBeVisible({ timeout: 120000 });
      expect(multiFailed).toBeTruthy();
      await page.locator("#retry").click();
      await expect(page.locator("#pause-dialog")).toBeVisible();
      expect(multiDuplicate).toEqual(multiFailed);
      expect(multiPaused.transport.tick).toBe(multiFailed.body.transport.tick);
      expect(multiPaused.transport.actors).toEqual(multiFailed.body.transport.actors);
      const state = multiPaused, [firstActor, secondActor] = state.transport.actors;
      expect(firstActor.id).toBe("internal-road-1");
      expect(["hatchback", "sedan", "van", "bus", "green_minibus", "red_minibus", "motorcycle"])
        .toContain(secondActor.kind);
      expect(secondActor.lane.road.edge_id).not.toBe(firstActor.lane.road.edge_id);
      expect(admissions.filter(event => event.outcome === "admitted").length).toBeGreaterThanOrEqual(2);
      await page.locator("#resume").click();
      await expect.poll(async () => (await page.evaluate(() => window.__populationFrames))
        .some(frame => frame.view === mode && frame.tick > state.transport.tick
          && [firstActor.id, secondActor.id].every(id => frame.vehicles.some(vehicle => vehicle.id === id))),
      { timeout: 30000 }).toBe(true);
      const frame = await page.evaluate(({ mode, tick, ids }) => window.__populationFrames.find(frame =>
        frame.view === mode && frame.tick > tick && ids.every(id => frame.vehicles.some(vehicle => vehicle.id === id))),
      { mode, tick: state.transport.tick, ids: [firstActor.id, secondActor.id] });
      expect(frame.vehicles.find(vehicle => vehicle.id === secondActor.id).kind).toBe(secondActor.kind);
      const replay = await page.evaluate(async ({ state, tick }) => {
        const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
        const simulation = TransportSimulation.fromSnapshot(state.transport);
        simulation.paused = false;
        const player = { id: "__player__", kind: "taxi", x: state.x, y: state.y,
          heading: state.heading, speed: state.speed, length: 2.61, width: 1.35, mass: 1500 };
        while (simulation.tick < tick) simulation.stepExternalActor(player, {}, state.closed);
        return simulation.snapshot().actors;
      }, { state, tick: frame.tick });
      for (const actor of replay) {
        const rendered = frame.vehicles.find(vehicle => vehicle.id === actor.id);
        expect(rendered.point[0]).toBeCloseTo(actor.x, 6);
        expect(rendered.point[1]).toBeCloseTo(actor.y, 6);
      }
    }
    await page.unrouteAll({ behavior: "wait" });
  });
}
