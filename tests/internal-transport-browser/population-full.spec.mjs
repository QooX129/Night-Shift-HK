import { expect, test } from "@playwright/test";
import { toggleDrivingView } from "../browser/driving-view.mjs";

async function measure(page, durationMs) {
  return page.evaluate(duration => new Promise(resolve => {
    const intervals = [], costs = [];
    const timing = window.__fullTrafficTiming;
    let start, previous, firstSteps = timing.steps;
    timing.cost = 0;
    function sample(now) {
      if (start === undefined) start = now;
      if (previous !== undefined) {
        intervals.push(now - previous);
        costs.push(timing.cost);
      }
      timing.cost = 0;
      previous = now;
      if (now - start < duration) return requestAnimationFrame(sample);
      const distribution = values => {
        const sorted = [...values].sort((a, b) => a - b);
        return { samples: values.length,
          mean: values.reduce((sum, value) => sum + value, 0) / values.length,
          p95: sorted[Math.floor(values.length * .95)],
          p99: sorted[Math.floor(values.length * .99)],
          max: sorted.at(-1) };
      };
      resolve({ durationMs: now - start, intervalsMs: distribution(intervals),
        transportMs: distribution(costs), steps: timing.steps - firstSteps });
    }
    requestAnimationFrame(sample);
  }), durationMs);
}

test("live fleet colours vary and stay stable across acknowledgements and views", async ({ page }) => {
  test.setTimeout(180000);
  await page.addInitScript(() => localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
    defaultView: "2d", graphics: "auto", reducedMotion: true,
  })));
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled({ timeout: 90000 });
  await page.evaluate(async () => {
    window.__trafficColours = { "2d": [], "3d": [] };
    const { MapView } = await import("/map.mjs?v=traffic-footprint-1");
    const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
    for (const [mode, prototype] of [["2d", MapView.prototype], ["3d", Map3DView.prototype]]) {
      const render = prototype.render;
      prototype.render = function(car, state, ...args) {
        const result = render.call(this, car, state, ...args);
        if (state?.transport?.vehicles?.length === 48 && (mode === "3d" || !this.compact)) {
          window.__trafficColours[mode].push({
            tick: state.transport.tick,
            vehicles: state.transport.vehicles.map(({ id, kind, colour }) => ({ id, kind, colour })),
          });
        }
        return result;
      };
    }
  });
  await page.locator("#start").click();
  const skip = page.getByRole("button", { name: "Skip story" });
  if (await skip.isVisible()) await skip.click();
  await expect.poll(() => page.evaluate(() => window.__trafficColours["2d"].length)).toBeGreaterThan(2);
  const first = await page.evaluate(() => window.__trafficColours["2d"][0]);
  const sedanColours = first.vehicles.filter(vehicle => vehicle.kind === "sedan")
    .map(vehicle => vehicle.colour % 8);
  expect(sedanColours.length).toBeGreaterThan(1);
  expect(new Set(sedanColours).size).toBeGreaterThan(1);
  await expect.poll(() => page.evaluate(() => window.__trafficColours["2d"].at(-1).tick))
    .toBeGreaterThan(first.tick);
  await toggleDrivingView(page);
  await expect.poll(() => page.evaluate(() => window.__trafficColours["3d"].length)).toBeGreaterThan(0);
  const frames = await page.evaluate(() => window.__trafficColours);
  const colours = new Map(first.vehicles.map(({ id, colour }) => [id, colour]));
  for (const frame of [...frames["2d"], ...frames["3d"]]) {
    for (const vehicle of frame.vehicles) expect(vehicle.colour).toBe(colours.get(vehicle.id));
  }
});

test("records live 48-actor prototype traffic in both views", async ({ page }, testInfo) => {
  test.setTimeout(360000);
  let initial;
  const responses = [];
  await page.addInitScript(() => {
    localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
      defaultView: "2d", graphics: "auto", reducedMotion: true,
    }));
    performance.setResourceTimingBufferSize(10000);
  });
  page.on("response", response => {
    const request = response.request();
    if (response.url().endsWith("/api/sessions") && request.method() === "POST") {
      responses.push(response.json().then(body => { initial = body; }));
    } else if (response.url().endsWith("/commands") && request.postDataJSON()?.command?.action === "move") {
      responses.push(response.json().then(body => ({
        actors: body.transport.actors.length,
        transportBytes: Buffer.byteLength(JSON.stringify(body.transport)),
        tick: body.input_ack.tick_end,
        moving: body.transport.actors.filter(actor => Math.hypot(actor.vx, actor.vy) > .01).length,
      })));
    }
  });
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled({ timeout: 90000 });
  await Promise.all(responses);
  expect(initial.internal_transport).toBe(true);
  expect(initial.transport.actors).toHaveLength(48);
  expect(new Set(initial.transport.actors.map(actor => actor.kind)).size).toBe(8);
  await page.evaluate(async () => {
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const timing = window.__fullTrafficTiming = { cost: 0, steps: 0, frames: { "2d": 0, "3d": 0 } };
    const step = TransportSimulation.prototype.stepExternalActor;
    TransportSimulation.prototype.stepExternalActor = function(...args) {
      const start = performance.now();
      try { return step.apply(this, args); }
      finally { timing.cost += performance.now() - start; timing.steps++; }
    };
    const snapshot = TransportSimulation.prototype.snapshot;
    TransportSimulation.prototype.snapshot = function(...args) {
      const start = performance.now();
      try { return snapshot.apply(this, args); }
      finally { timing.cost += performance.now() - start; }
    };
    const fromSnapshot = TransportSimulation.fromSnapshot;
    TransportSimulation.fromSnapshot = function(...args) {
      const start = performance.now();
      try { return fromSnapshot.apply(this, args); }
      finally { timing.cost += performance.now() - start; }
    };
    const { MapView } = await import("/map.mjs?v=traffic-footprint-1");
    const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
    for (const [mode, prototype] of [["2d", MapView.prototype], ["3d", Map3DView.prototype]]) {
      const render = prototype.render;
      prototype.render = function(car, state, ...args) {
        const result = render.call(this, car, state, ...args);
        if (state?.internal_transport && state.transport?.vehicles?.length === 48
            && (mode === "3d" || !this.compact)) timing.frames[mode]++;
        return result;
      };
    }
  });
  await page.locator("#start").click();
  const skip = page.getByRole("button", { name: "Skip story" });
  if (await skip.isVisible()) await skip.click();
  await expect(page.locator("#welcome")).not.toBeVisible();
  await expect.poll(() => page.evaluate(() => window.__fullTrafficTiming.frames["2d"])).toBeGreaterThan(0);
  await page.waitForTimeout(5000);
  const measurements = { "2d": await measure(page, 60000) };
  await toggleDrivingView(page);
  await expect(page.locator("#map-3d")).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.__fullTrafficTiming.frames["3d"])).toBeGreaterThan(0);
  await page.waitForTimeout(5000);
  measurements["3d"] = await measure(page, 60000);
  for (const result of Object.values(measurements)) {
    expect(result.intervalsMs.samples).toBeGreaterThan(100);
    expect(result.steps).toBeGreaterThan(0);
  }
  await page.locator("#pause").click();
  await expect(page.locator("#pause-dialog")).toBeVisible();
  const completed = (await Promise.all(responses)).filter(Boolean);
  expect(completed.length).toBeGreaterThan(10);
  expect(completed.every(response => response.actors === 48)).toBe(true);
  expect(completed.at(-1).tick).toBeGreaterThan(completed[0].tick);
  const environment = await page.evaluate(() => ({
    userAgent: navigator.userAgent,
    viewport: { width: innerWidth, height: innerHeight },
    devicePixelRatio,
    commands: performance.getEntriesByType("resource")
      .filter(entry => entry.name.includes("/commands"))
      .map(entry => ({ duration: entry.duration, encoded: entry.encodedBodySize, decoded: entry.decodedBodySize })),
  }));
  const distribution = values => {
    const sorted = [...values].sort((a, b) => a - b);
    return { samples: values.length, p50: sorted[Math.floor(values.length * .5)],
      p95: sorted[Math.floor(values.length * .95)], max: sorted.at(-1) };
  };
  const commands = environment.commands;
  expect(commands.length).toBeGreaterThan(10);
  delete environment.commands;
  const report = {
    scenario: "48 pre-admitted prototype road actors; stationary depot player; 60 seconds per view",
    start: { x: initial.x, y: initial.y, edge: initial.edge, attempts: initial.test_population_attempts },
    environment, measurements,
    commands: { durationMs: distribution(commands.map(entry => entry.duration)),
      encodedBytes: distribution(commands.map(entry => entry.encoded)),
      decodedBytes: distribution(commands.map(entry => entry.decoded)) },
    transportBytes: distribution(completed.map(response => response.transportBytes)),
    movingActors: distribution(completed.map(response => response.moving)),
  };
  console.log(`transport 48-actor prototype: ${JSON.stringify(report)}`);
  await testInfo.attach("transport-48-actor-prototype", {
    body: JSON.stringify(report, null, 2), contentType: "application/json",
  });
});
