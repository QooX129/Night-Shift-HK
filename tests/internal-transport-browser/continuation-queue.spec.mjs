import { test, expect } from "@playwright/test";

test("queued real-road actors hand off and replay from the acknowledgement", async ({ page }) => {
  test.setTimeout(180000);
  await page.addInitScript(() => localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
    defaultView: "2d", reducedMotion: true,
  })));
  let first, later;
  await page.route("**/commands", async route => {
    const request = route.request().postDataJSON();
    const response = await route.fetch();
    if (request.command.action === "move") {
      const state = await response.json();
      if (!first) first = state;
      else if (!later && state.transport.tick >= first.transport.tick + 10) later = state;
    }
    return route.fulfill({ response });
  });
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled({ timeout: 90000 });
  await page.locator("#start").click();
  const skip = page.getByRole("button", { name: "Skip story" });
  if (await skip.isVisible()) await skip.click();
  await expect.poll(() => Boolean(later), { timeout: 45000 }).toBe(true);

  const lead = first.transport.actors.find(actor => actor.id === "continuing-taxi");
  const rear = first.transport.actors.find(actor => actor.id === "queued-taxi");
  expect(lead.kind).toBe(process.env.INTERNAL_POPULATION_MIXED_QUEUE === "1" ? "van" : "taxi");
  expect(rear.kind).toBe("taxi");
  expect(lead.lane.road.edge_id).toBe("101205484:1:332244341");
  expect(lead.lane.transition.edge_id).toBe("101205484:2:274243083");
  expect(rear.lane.transition.edge_id).toBe(lead.lane.road.edge_id);
  expect(lead.curve_progress).toBe(0);
  const predicted = await page.evaluate(async ({ state, tick }) => {
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const simulation = TransportSimulation.fromSnapshot(state.transport);
    const player = { id: "__player__", kind: "taxi", x: state.x, y: state.y,
      heading: state.heading, speed: state.speed, length: 2.61, width: 1.35, mass: 1500 };
    while (simulation.tick < tick) simulation.stepExternalActor(player, {}, state.closed);
    return simulation.snapshot().actors;
  }, { state: first, tick: later.transport.tick });
  for (const actor of predicted) {
    const actual = later.transport.actors.find(item => item.id === actor.id);
    for (const field of ["x", "y", "heading", "curve_progress"]) {
      expect(actual[field]).toBeCloseTo(actor[field], 7);
    }
  }
  await page.unrouteAll({ behavior: "wait" });
});
