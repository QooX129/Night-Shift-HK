import { expect, test } from "@playwright/test";
import { toggleDrivingView } from "./browser/driving-view.mjs";

async function measureFrames(page, durationMs) {
  return page.evaluate(duration => new Promise(resolve => {
    const intervals = [];
    let start, previous;
    function sample(now) {
      if (start === undefined) start = now;
      if (previous !== undefined) intervals.push(now - previous);
      previous = now;
      if (now - start >= duration) {
        const sorted = [...intervals].sort((a, b) => a - b);
        resolve({
          durationMs: now - start,
          samples: intervals.length,
          meanMs: intervals.reduce((sum, interval) => sum + interval, 0) / intervals.length,
          p95Ms: sorted[Math.floor(sorted.length * .95)],
          p99Ms: sorted[Math.floor(sorted.length * .99)],
          maxMs: Math.max(...intervals),
        });
      } else requestAnimationFrame(sample);
    }
    requestAnimationFrame(sample);
  }), durationMs);
}

test("records sustained no-traffic reference frames in both views", async ({ page }, testInfo) => {
  test.setTimeout(180000);
  let session;
  await page.addInitScript(() => localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
    defaultView: "2d", graphics: "auto", reducedMotion: true,
  })));
  await page.route("**/api/sessions", async route => {
    const response = await route.fetch();
    session = await response.json();
    await route.fulfill({ response });
  });
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled({ timeout: 90000 });
  await page.locator("#start").click();
  const skip = page.getByRole("button", { name: "Skip story" });
  if (await skip.isVisible()) await skip.click();
  await expect(page.locator("#welcome")).not.toBeVisible();
  expect(session.internal_transport).toBe(false);
  expect(session.transport.actors).toHaveLength(0);

  const environment = await page.evaluate(() => ({
    userAgent: navigator.userAgent,
    viewport: { width: innerWidth, height: innerHeight },
    devicePixelRatio,
    graphics: JSON.parse(localStorage.getItem("night-shift-hk.settings.v1")).graphics,
  }));
  const measurements = { "2d": await measureFrames(page, 60000) };
  await toggleDrivingView(page);
  await expect(page.locator("#map-3d")).toBeVisible();
  measurements["3d"] = await measureFrames(page, 60000);
  for (const result of Object.values(measurements)) expect(result.samples).toBeGreaterThan(300);

  const report = {
    scenario: "traffic off; start at depot; no input; 60 seconds per view",
    start: { x: session.x, y: session.y, edge: session.edge },
    environment,
    measurements,
  };
  console.log(`transport no-traffic baseline: ${JSON.stringify(report)}`);
  await testInfo.attach("transport-no-traffic-baseline", {
    body: JSON.stringify(report, null, 2),
    contentType: "application/json",
  });
});
