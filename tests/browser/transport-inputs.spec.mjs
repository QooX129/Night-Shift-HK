import { test, expect } from "@playwright/test";

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

test("movement checkpoints carry bounded, tick-aligned driving inputs", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
    defaultView: "2d",
    reducedMotion: true,
  })));
  await page.route("**/commands", async route => {
    await page.waitForTimeout(150);
    await route.continue();
  });
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled();
  await page.locator("#start").click();
  await expect(page.locator("#welcome")).not.toBeVisible();
  const skipStory = page.getByRole("button", { name: "Skip story" });
  if (await skipStory.isVisible()) await skipStory.click();
  const map = page.locator("#map");
  if (await map.isVisible()) await map.click({ position: { x: 300, y: 300 } });
  const acknowledgements = [];
  page.on("response", async response => {
    const request = response.request();
    const command = request.postDataJSON()?.command;
    if (!response.url().includes("/commands") || command?.action !== "move") return;
    const body = await response.json();
    acknowledgements.push({
      seq: request.postDataJSON().seq,
      tickCount: command.ticks?.length,
      ...body.input_ack,
      transport_tick: body.transport?.tick,
    });
  });
  const acknowledgement = page.waitForResponse(response =>
    response.url().includes("/commands")
    && response.request().postDataJSON()?.command?.action === "move"
    && response.request().postDataJSON()?.command?.ticks?.some(tick => tick.gas));
  await page.keyboard.down("w");
  const response = await acknowledgement;
  await page.keyboard.up("w");

  const move = response.request().postDataJSON().command;
  expect(move.ticks.length).toBeGreaterThan(0);
  expect(move.ticks.length).toBeLessThanOrEqual(18);
  expect(move.dt).toBeCloseTo(move.ticks.length / 60, 6);
  expect(move.ticks.some(tick => tick.gas)).toBe(true);
  expect(move.steering_sensitivity).toBeGreaterThanOrEqual(0.75);
  expect(move.steering_sensitivity).toBeLessThanOrEqual(6);
  const body = await response.json();
  expect(body.input_ack.tick_end - body.input_ack.tick_start).toBe(move.ticks.length);
  expect(body.input_ack.tick_start).toBeGreaterThanOrEqual(0);
  expect(Math.hypot(move.x - body.x, move.y - body.y)).toBeLessThan(0.05);
  expect(Math.abs(move.speed - body.speed)).toBeLessThan(0.05);
  expect(Object.keys(move.ticks[0]).sort()).toEqual([
    "brake", "gas", "handbrake", "handbrake_pressed", "left", "right",
  ]);

  await page.keyboard.down("w");
  await page.keyboard.down("d");
  const steeringResponse = await page.waitForResponse(response =>
    response.url().includes("/commands")
    && response.request().postDataJSON()?.command?.action === "move"
    && response.request().postDataJSON()?.command?.ticks?.some(tick => tick.right));
  await page.keyboard.up("d");
  await page.keyboard.up("w");
  const steeringMove = steeringResponse.request().postDataJSON().command;
  const steeringState = await steeringResponse.json();
  expect(Math.hypot(steeringMove.x - steeringState.x, steeringMove.y - steeringState.y)).toBeLessThan(0.05);
  expect(Math.abs(steeringMove.speed - steeringState.speed)).toBeLessThan(0.05);
  await page.waitForTimeout(250);
  acknowledgements.sort((a, b) => a.seq - b.seq);
  expect(acknowledgements.length).toBeGreaterThanOrEqual(2);
  for (let index = 0; index < acknowledgements.length; index++) {
    const current = acknowledgements[index];
    expect(current.tick_end - current.tick_start).toBe(current.tickCount);
    expect(current.transport_tick).toBe(current.tick_end);
    if (index) expect(current.tick_start).toBe(acknowledgements[index - 1].tick_end);
  }
});

test("delayed acknowledgements replay buffered controls in bounded batches", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
    defaultView: "2d",
    reducedMotion: true,
  })));
  await page.route("**/commands", async route => {
    if (route.request().postDataJSON()?.command?.action === "move")
      await page.waitForTimeout(500);
    await route.continue();
  });
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled();
  await page.locator("#start").click();
  await expect(page.locator("#welcome")).not.toBeVisible();
  const skipStory = page.getByRole("button", { name: "Skip story" });
  if (await skipStory.isVisible()) await skipStory.click();
  const moves = [];
  page.on("response", async response => {
    const command = response.request().postDataJSON()?.command;
    if (!response.url().includes("/commands") || command?.action !== "move") return;
    const body = await response.json();
    moves.push({
      count: command.ticks?.length,
      ...body.input_ack,
      transport_tick: body.transport?.tick,
    });
  });

  await page.keyboard.down("w");
  await page.waitForTimeout(1300);
  await page.keyboard.up("w");
  await expect.poll(() => moves.length, { timeout: 10000 }).toBeGreaterThanOrEqual(2);
  await expect.poll(() => moves.at(-1)?.tick_end, { timeout: 10000 }).toBeGreaterThanOrEqual(18);
  for (let index = 0; index < moves.length; index++) {
    expect(moves[index].count).toBeGreaterThan(0);
    expect(moves[index].count).toBeLessThanOrEqual(18);
    expect(moves[index].tick_end - moves[index].tick_start).toBe(moves[index].count);
    expect(moves[index].transport_tick).toBe(moves[index].tick_end);
    if (index) expect(moves[index].tick_start).toBe(moves[index - 1].tick_end);
  }
});
