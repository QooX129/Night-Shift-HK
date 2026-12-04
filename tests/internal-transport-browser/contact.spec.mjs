import { test, expect } from "@playwright/test";

const curved = process.env.INTERNAL_CURVE === "1";
const edgeId = curved ? "102548815:1:275945653" : "26379462:5:288991859";
const actorId = curved ? "curve-road-1" : "road-1";

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

for (const mode of ["2d", "3d"]) {
  test(`real-road contact survives delayed and duplicate acknowledgements in ${mode}`, async ({ page }, testInfo) => {
    test.setTimeout(180000);
    await page.addInitScript(view => localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
      defaultView: view, reducedMotion: true,
    })), mode);
    let setup, acknowledgedContact, contact, lostRequest, duplicate, paused, hiddenPaused;
    let failNextMove = false;
    const acknowledgements = [];
    const movementCorrections = [];
    await page.route("**/api/sessions", async route => {
      const response = await route.fetch();
      setup = await response.json();
      await route.fulfill({ response });
    });
    await page.route("**/commands", async route => {
      const request = route.request().postDataJSON();
      const response = await route.fetch();
      const body = await response.json();
      if (request.command.action === "move") {
        const command = request.command;
        if (body.input_ack) {
          movementCorrections.push({
            tick: body.input_ack.tick_end,
            position: Math.hypot(command.x - body.x, command.y - body.y),
            speed: Math.abs(command.speed - body.speed),
            heading: Math.abs(Math.atan2(Math.sin(command.heading - body.heading),
              Math.cos(command.heading - body.heading))),
          });
        }
        if (lostRequest && request.seq === lostRequest.request.seq) duplicate = { request, body };
        else if (failNextMove) {
          failNextMove = false;
          lostRequest = { request, body };
          await page.waitForTimeout(600);
          return route.abort("failed");
        } else if (!contact && body.transport.events.some(event =>
          event.type === "contact" && event.actors.includes("__player__"))) {
          if (!acknowledgedContact) {
            acknowledgedContact = { request, body };
            acknowledgements.push({ request, body });
            await page.waitForTimeout(600);
            return route.fulfill({ response });
          }
          contact = { request, body };
          acknowledgements.push({ request, body });
          await page.waitForTimeout(600);
          return route.fulfill({ response });
        } else {
          acknowledgements.push({ request, body });
          await page.waitForTimeout(300);
        }
      } else if (!hiddenPaused && request.command.action === "pause" && request.command.paused) {
        hiddenPaused = body;
      } else if (request.command.action === "pause" && request.command.paused) {
        paused = body;
      }
      await route.fulfill({ response });
    });
    await page.goto("/");
    await expect(page.locator("#start")).toBeEnabled({ timeout: 90000 });
    expect(setup.test_admission).toEqual([{ type: "admission", actors: [actorId], outcome: "admitted" }]);
    expect(setup.test_admission_distance).toBeGreaterThan(600);
    expect(setup.transport.actors).toHaveLength(1);
    expect(setup.transport.actors[0].lane.road.edge_id).toBe(edgeId);
    expect(Math.hypot(setup.x - setup.transport.actors[0].x, setup.y - setup.transport.actors[0].y))
      .toBeCloseTo(4, 7);
    await page.evaluate(async selectedView => {
      window.__contactSteps = [];
      window.__contactFrames = [];
      window.__contactRenderTimes = [];
      window.__movementCorrections = [];
      const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
      const fromSnapshot = TransportSimulation.fromSnapshot;
      TransportSimulation.fromSnapshot = function(snapshot) {
        const simulation = fromSnapshot.call(this, snapshot);
        simulation.__baseTick = snapshot.tick;
        return simulation;
      };
      const step = TransportSimulation.prototype.stepExternalActor;
      TransportSimulation.prototype.stepExternalActor = function(player, ...args) {
        const before = { ...player };
        const after = step.call(this, player, ...args);
        window.__movementCorrections.push({
          tick: this.tick,
          distance: Math.hypot(after.x - before.x, after.y - before.y),
        });
        if (this.events.some(event => event.type === "contact" && event.actors.includes("__player__"))) {
          window.__contactSteps.push({ tick: this.tick, baseTick: this.__baseTick, before,
            after: { ...after }, actors: this.snapshot().actors });
        }
        return after;
      };
      const { MapView } = await import("/map.mjs?v=traffic-footprint-1");
      const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
      for (const [view, prototype] of [["2d", MapView.prototype], ["3d", Map3DView.prototype]]) {
        const render = prototype.render;
        prototype.render = function(car, state, ...args) {
          const result = render.call(this, car, state, ...args);
          if (view === selectedView && state?.internal_transport && state.transport?.vehicles?.length
              && (view === "3d" || !this.compact)) {
            window.__contactRenderTimes.push(performance.now());
            window.__contactFrames.push({ view, tick: state.transport.tick, car: { ...car },
              vehicle: { ...state.transport.vehicles[0] } });
          }
          return result;
        };
      }
      const requestFrame = window.requestAnimationFrame.bind(window);
      window.requestAnimationFrame = callback => requestFrame(() =>
        setTimeout(() => callback(performance.now()), 75));
    }, mode);
    const firstContactAck = page.waitForResponse(async response => {
      if (!response.url().includes("/commands")
          || response.request().postDataJSON()?.command?.action !== "move") return false;
      const body = await response.json();
      return body.transport?.events?.some(event =>
        event.type === "contact" && event.actors.includes("__player__"));
    });
    await page.locator("#start").click();
    const skip = page.getByRole("button", { name: "Skip story" });
    if (await skip.isVisible()) await skip.click();
    await expect(page.locator("#welcome")).not.toBeVisible();
    await page.keyboard.down("s");
    await firstContactAck;
    const secondContactAck = page.waitForResponse(async response => {
      if (!response.url().includes("/commands")
          || response.request().postDataJSON()?.command?.action !== "move") return false;
      const body = await response.json();
      return body.transport?.events?.some(event =>
        event.type === "contact" && event.actors.includes("__player__"));
    });
    await secondContactAck;
    const hiddenPauseResponse = page.waitForResponse(response => {
      const command = response.request().postDataJSON()?.command;
      return response.url().includes("/commands") && command?.action === "pause" && command.paused;
    });
    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", { configurable: true, value: true });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    const hiddenState = await (await hiddenPauseResponse).json();
    expect(hiddenState.paused).toBe(true);
    expect(hiddenState.transport.actors).toHaveLength(1);
    expect(hiddenPaused.transport).toEqual(hiddenState.transport);
    await expect.poll(() => page.evaluate(() => window.__contactFrames.at(-1)?.tick))
      .toBe(hiddenState.transport.tick);
    const hiddenFrame = await page.evaluate(() => window.__contactFrames.at(-1));
    await page.waitForTimeout(300);
    const stillHiddenFrame = await page.evaluate(() => window.__contactFrames.at(-1));
    expect(stillHiddenFrame.tick).toBe(hiddenFrame.tick);
    expect(stillHiddenFrame.vehicle.point).toEqual(hiddenFrame.vehicle.point);
    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", { configurable: true, value: false });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await expect(page.locator("#pause-dialog")).toBeVisible();
    await page.locator("#resume").click();
    failNextMove = true;
    await page.keyboard.down("s");
    await expect(page.locator("#retry")).toBeVisible({ timeout: 45000 });
    await page.keyboard.up("s");

    const steps = await page.evaluate(() => window.__contactSteps);
    for (const { request, body } of [acknowledgedContact, contact]) {
      expect(body.transport.actors).toHaveLength(1);
      expect(body.transport.actors[0].id).toBe(actorId);
      expect(body.input_ack.tick_end - body.input_ack.tick_start).toBe(request.command.ticks.length);
      expect(request.command.ticks.some(tick => tick.brake)).toBe(true);
      for (const key of ["x", "y", "heading", "speed"])
        expect(request.command[key]).toBeCloseTo(body[key], 7);
      const predicted = steps.find(step => step.tick === body.input_ack.tick_end
        && Math.hypot(step.after.x - body.x, step.after.y - body.y) < 1e-6);
      expect(predicted).toBeTruthy();
      expect(Math.hypot(predicted.after.x - predicted.before.x, predicted.after.y - predicted.before.y))
        .toBeGreaterThan(1e-7);
      expect(Math.hypot(predicted.after.vx - predicted.before.speed * Math.cos(predicted.before.heading),
        predicted.after.vy - predicted.before.speed * Math.sin(predicted.before.heading))).toBeGreaterThan(1e-7);
      expect(body.speed).toBeCloseTo(predicted.after.vx * Math.cos(body.heading)
        + predicted.after.vy * Math.sin(body.heading), 7);
      for (const key of ["x", "y", "heading", "vx", "vy", "speed"])
        expect(predicted.actors[0][key]).toBeCloseTo(body.transport.actors[0][key], 7);
      expect(predicted.actors[0].id).toBe(body.transport.actors[0].id);
    }
    expect(contact.body.input_ack.tick_start).toBeGreaterThanOrEqual(acknowledgedContact.body.input_ack.tick_end);
    expect(lostRequest).not.toBeNull();
    expect(steps.some(step => step.baseTick === acknowledgedContact.body.input_ack.tick_end
      && step.tick > step.baseTick)).toBe(true);
    const frames = await page.evaluate(() => window.__contactFrames);
    expect(frames.some(frame => frame.view === mode && frame.vehicle.id === actorId)).toBe(true);
    expect(frames.some(frame => frame.tick > acknowledgedContact.body.input_ack.tick_end)).toBe(true);
    const renderTimes = await page.evaluate(() => window.__contactRenderTimes);
    const renderIntervals = renderTimes.slice(1).map((time, index) => time - renderTimes[index])
      .sort((a, b) => a - b);
    expect(renderIntervals.length).toBeGreaterThan(10);
    expect(renderIntervals[Math.floor(renderIntervals.length * .5)]).toBeGreaterThanOrEqual(65);
    const correctionByTick = new Map();
    for (const { tick, distance } of await page.evaluate(() => window.__movementCorrections))
      correctionByTick.set(tick, Math.max(correctionByTick.get(tick) ?? 0, distance));
    const corrections = [...correctionByTick.values()];
    expect(corrections.length).toBeGreaterThan(0);
    expect(Math.max(...corrections)).toBeLessThanOrEqual(.5 + 1e-8);
    expect(corrections.some(correction => correction > 1e-7)).toBe(true);
    expect(movementCorrections.length).toBeGreaterThan(0);
    expect(Math.max(...movementCorrections.map(correction => correction.position)))
      .toBeLessThanOrEqual(18 * .5 + 1e-8);
    const correctionSummary = {
      acknowledgedCommands: movementCorrections.length,
      commandPositionErrorP95: [...movementCorrections.map(correction => correction.position)]
        .sort((a, b) => a - b)[Math.floor((movementCorrections.length - 1) * .95)],
      commandPositionErrorMax: Math.max(...movementCorrections.map(correction => correction.position)),
      correctedTicks: corrections.filter(correction => correction > 1e-7).length,
      simulatedTicks: corrections.length,
      correctionFrequency: corrections.filter(correction => correction > 1e-7).length / corrections.length,
      perTickCorrectionMax: Math.max(...corrections),
      renderIntervalMedianMs: renderIntervals[Math.floor(renderIntervals.length * .5)],
    };
    await testInfo.attach("contact-correction-and-frame-samples", {
      body: JSON.stringify({ correctionSummary, movementCorrections, corrections }),
      contentType: "application/json",
    });
    console.log(`${mode} transport contact measurements: ${JSON.stringify(correctionSummary)}`);

    await page.locator("#retry").click();
    await expect(page.locator("#pause-dialog")).toBeVisible();
    expect(duplicate).toEqual(lostRequest);
    expect(paused.transport.tick).toBe(lostRequest.body.transport.tick);
    expect(paused.transport.actors).toEqual(lostRequest.body.transport.actors);
    expect(paused.x).toBeCloseTo(lostRequest.body.x, 7);
    expect(paused.y).toBeCloseTo(lostRequest.body.y, 7);
    expect(paused.speed).toBe(0);
    await expect.poll(async () => page.evaluate(() => window.__contactFrames.at(-1)?.car.speed))
      .toBeCloseTo(paused.speed, 7);
    await expect.poll(() => page.evaluate(() => window.__contactFrames.at(-1)?.tick))
      .toBe(paused.transport.tick);
    const frozen = await page.evaluate(() => window.__contactFrames.at(-1));
    for (const key of ["x", "y", "heading", "speed"])
      expect(frozen.car[key]).toBeCloseTo(paused[key], 7);
    expect(frozen.vehicle.id).toBe(paused.transport.actors[0].id);
    expect(frozen.vehicle.point[0]).toBeCloseTo(paused.transport.actors[0].x, 7);
    expect(frozen.vehicle.point[1]).toBeCloseTo(paused.transport.actors[0].y, 7);
    await page.waitForTimeout(300);
    const still = await page.evaluate(() => window.__contactFrames.at(-1));
    expect(still.tick).toBe(frozen.tick);
    expect(still.vehicle.point).toEqual(frozen.vehicle.point);
    const count = acknowledgements.length;
    await page.locator("#resume").click();
    await expect.poll(() => acknowledgements.length, { timeout: 15000 }).toBeGreaterThan(count);
    const resumed = acknowledgements[count].body;
    expect(resumed.input_ack.tick_start).toBe(lostRequest.body.input_ack.tick_end);
    expect(resumed.transport.tick).toBeGreaterThan(paused.transport.tick);
    expect(resumed.transport.actors.map(actor => actor.id)).toEqual([actorId]);
    await page.unrouteAll({ behavior: "wait" });
  });
}
