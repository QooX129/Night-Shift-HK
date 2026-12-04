import { test, expect } from "@playwright/test";

for (const mode of ["2d", "3d"]) {
  test(`continues an acknowledged real-road actor in ${mode}`, async ({ page }) => {
    test.setTimeout(180000);
    await page.addInitScript(view => localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
      defaultView: view, reducedMotion: true,
    })), mode);
    let firstMove, duplicate;
    await page.route("**/commands", async route => {
      const request = route.request().postDataJSON();
      const response = await route.fetch();
      if (request.command.action === "move") {
        const body = await response.json();
        if (!firstMove) {
          firstMove = { request, body };
          return route.abort("failed");
        }
        if (request.seq === firstMove.request.seq) duplicate = { request, body };
      }
      return route.fulfill({ response });
    });
    await page.goto("/");
    await expect(page.locator("#start")).toBeEnabled({ timeout: 90000 });
    await page.evaluate(async () => {
      window.__continuationFrames = [];
      const { MapView } = await import("/map.mjs?v=traffic-footprint-1");
      const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
      for (const [view, prototype] of [["2d", MapView.prototype], ["3d", Map3DView.prototype]]) {
        const render = prototype.render;
        prototype.render = function(car, state, ...args) {
          const result = render.call(this, car, state, ...args);
          const vehicle = state?.transport?.vehicles?.[0];
          if (vehicle && (view === "3d" || !this.compact))
            window.__continuationFrames.push({ view, tick: state.transport.tick, vehicle });
          return result;
        };
      }
    });
    await page.locator("#start").click();
    const skip = page.getByRole("button", { name: "Skip story" });
    if (await skip.isVisible()) await skip.click();
    await expect(page.locator("#retry")).toBeVisible({ timeout: 45000 });
    const body = firstMove.body.transport.actors[0];
    expect(body.id).toBe("continuing-taxi");
    expect(body.lane.road.edge_id).toBe("101205484:1:332244341");
    expect(body.lane.transition.edge_id).toBe("101205484:2:274243083");
    expect(body.curve_progress).toBe(0);
    await page.locator("#retry").click();
    await expect(page.locator("#pause-dialog")).toBeVisible();
    expect(duplicate).toEqual(firstMove);
    await page.locator("#resume").click();
    await expect.poll(async () => (await page.evaluate(() => window.__continuationFrames))
      .some(frame => frame.view === mode && frame.tick > firstMove.body.transport.tick
        && frame.vehicle.id === body.id && frame.vehicle.edge === body.lane.road.edge_id
        && Math.hypot(frame.vehicle.point[0] - body.x, frame.vehicle.point[1] - body.y) > .01),
    { timeout: 45000 }).toBe(true);
    const frame = await page.evaluate(({ mode, tick, id, x, y }) => window.__continuationFrames.find(item =>
      item.view === mode && item.tick > tick && item.vehicle.id === id
      && Math.hypot(item.vehicle.point[0] - x, item.vehicle.point[1] - y) > .01),
    { mode, tick: firstMove.body.transport.tick, id: body.id, x: body.x, y: body.y });
    const predicted = await page.evaluate(async ({ state, tick }) => {
      const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
      const simulation = TransportSimulation.fromSnapshot(state.transport);
      const player = { id: "__player__", kind: "taxi", x: state.x, y: state.y,
        heading: state.heading, speed: state.speed, length: 2.61, width: 1.35, mass: 1500 };
      while (simulation.tick < tick) simulation.stepExternalActor(player, {}, state.closed);
      return simulation.snapshot().actors[0];
    }, { state: firstMove.body, tick: frame.tick });
    expect(frame.vehicle.point[0]).toBeCloseTo(predicted.x, 6);
    expect(frame.vehicle.point[1]).toBeCloseTo(predicted.y, 6);
    await page.unrouteAll({ behavior: "wait" });
  });
}
