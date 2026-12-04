import { test, expect } from "@playwright/test";
import { readFileSync } from "node:fs";
import { toggleDrivingView } from "../browser/driving-view.mjs";

const curved = process.env.INTERNAL_CURVE === "1";
const vanBend = process.env.INTERNAL_VAN_BEND === "1";
const van = vanBend ? JSON.parse(readFileSync(new URL("../fixtures/transport-real-van-bend.json", import.meta.url))).actor : null;
const edgeId = vanBend ? van.lane.road.edge_id : curved ? "102548815:1:275945653" : "26379462:5:288991859";
const actorId = vanBend ? van.id : curved ? "curve-road-1" : "road-1";
const length = vanBend ? van.length : 2.61, width = vanBend ? van.width : 1.35;

for (const mode of ["2d", "3d"]) {
  test(`internal real-road traffic reconciles delayed and duplicate acknowledgements in ${mode}`, async ({ page }) => {
    test.setTimeout(240000);
    await page.addInitScript(view => localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
      defaultView: view, reducedMotion: true,
    })), mode);
    let moveCount = 0, failedResponse = null, duplicateResponse = null, latestBody = null;
    await page.route("**/commands", async route => {
      const request = route.request().postDataJSON();
      if (request.command.action !== "move") return route.continue();
      moveCount++;
      const response = await route.fetch();
      const body = await response.json();
      latestBody = body;
      if (moveCount === 2) {
        failedResponse = { request, body };
        await page.waitForTimeout(600);
        return route.abort("failed");
      }

      if (failedResponse && request.seq === failedResponse.request.seq) duplicateResponse = { request, body };
      else await page.waitForTimeout(400);
      return route.fulfill({ response });
    });
    await page.goto("/");
    await expect(page.locator("#start")).toBeEnabled({ timeout: 90000 });
    await page.evaluate(async ({ bodyLength, bodyWidth }) => {
      window.__internalTrafficFrames = [];
      window.__internalTrafficRects = 0;
      window.__playerRoadObservations = [];
      const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
      const stepExternalActor = TransportSimulation.prototype.stepExternalActor;
      TransportSimulation.prototype.stepExternalActor = function(source, ...args) {
        const result = stepExternalActor.call(this, source, ...args);
        window.__playerRoadObservations.push({ edge: source.road_edge, road: this.snapshot().player_road });
        return result;
      };
      const fillRect = CanvasRenderingContext2D.prototype.fillRect;
      CanvasRenderingContext2D.prototype.fillRect = function(x, y, width, height) {
        if (Math.abs(width - bodyLength) < 1e-8 && Math.abs(height - bodyWidth) < 1e-8)
          window.__internalTrafficRects++;
        return fillRect.call(this, x, y, width, height);
      };
      const { MapView } = await import("/map.mjs?v=traffic-footprint-1");
      const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
      const THREE = await import("/vendor/three/three.module.min.js");
      for (const [view, prototype] of [["2d", MapView.prototype], ["3d", Map3DView.prototype]]) {
        const render = prototype.render;
        prototype.render = function(car, state, ...args) {
          const result = render.call(this, car, state, ...args);
          const vehicle = state?.transport?.vehicles?.[0];
          if (state?.internal_transport && vehicle && (view === "3d" || !this.compact)) {
            let bodyScale = null;
            if (this.trafficRenderer?.batches.body.count) {
              const matrix = new THREE.Matrix4(), position = new THREE.Vector3();
              const rotation = new THREE.Quaternion(), scale = new THREE.Vector3();
              this.trafficRenderer.batches.body.getMatrixAt(0, matrix);
              matrix.decompose(position, rotation, scale);
              bodyScale = scale.toArray();
            }
            window.__internalTrafficFrames.push({
              view, tick: state.transport.tick, id: vehicle.id, x: vehicle.point[0],
              edge: vehicle.edge, bodyCount: this.trafficRenderer?.batches.body.count ?? null, bodyScale,
            });
          }
          return result;
        };
      }
    }, { bodyLength: length, bodyWidth: width });
    await page.locator("#start").click();
    const skip = page.getByRole("button", { name: "Skip story" });
    if (await skip.isVisible()) await skip.click();
    await expect(page.locator("#welcome")).not.toBeVisible();
    await expect(page.locator("#retry")).toBeVisible({ timeout: 30000 });
    expect(failedResponse.body.transport.actors).toHaveLength(1);
    expect(failedResponse.body.transport.player_road).toEqual({
      tick: failedResponse.body.transport.tick, edge_id: failedResponse.body.edge, deck: null,
    });
    expect(failedResponse.body.transport.actors[0].lane.road.edge_id).toBe(edgeId);
    if (curved) {
      expect(failedResponse.body.transport.actors[0].reserved).toBe(true);
      expect(failedResponse.body.transport.actors[0].curve_progress).toBeGreaterThan(0);
    }
    const frames = await page.evaluate(() => window.__internalTrafficFrames);
    expect(frames.some(frame => frame.view === mode && frame.id === actorId)).toBe(true);
    expect(frames.some(frame => frame.tick > failedResponse.body.input_ack.tick_start)).toBe(true);
    const observations = await page.evaluate(() => window.__playerRoadObservations);
    expect(observations.length).toBeGreaterThan(0);
    for (const { edge, road } of observations)
      expect(road).toEqual({ tick: road.tick, edge_id: edge, deck: null });
    const comparable = frames.find(frame => frame.view === mode
      && frame.tick >= failedResponse.body.input_ack.tick_end);
    expect(comparable).toBeTruthy();
    const expectedX = await page.evaluate(async ({ response, tick }) => {
      const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
      const simulation = TransportSimulation.fromSnapshot(response.transport);
      const player = { id: "__player__", kind: "taxi", x: response.x, y: response.y,
        heading: response.heading, speed: response.speed, length: 2.61, width: 1.35, mass: 1500 };
      while (simulation.tick < tick) simulation.stepExternalActor(player, {}, response.closed);
      return simulation.snapshot().actors[0].x;
    }, { response: failedResponse.body, tick: comparable.tick });
    expect(comparable.x).toBeCloseTo(expectedX, 7);
    if (mode === "2d") expect(await page.evaluate(() => window.__internalTrafficRects)).toBeGreaterThan(0);
    else {
      const rendered = frames.find(frame => frame.bodyCount === 1);
      expect(rendered).toBeTruthy();
      expect(rendered.bodyScale[0]).toBeCloseTo(length * .996, 5);
      expect(rendered.bodyScale[2]).toBeCloseTo(width * .996, 5);
    }
    await page.locator("#retry").click();
    await expect(page.locator("#pause-dialog")).toBeVisible();
    expect(duplicateResponse).not.toBeNull();
    expect(duplicateResponse.request).toEqual(failedResponse.request);
    expect(duplicateResponse.body).toEqual(failedResponse.body);
    const before = await page.evaluate(() => window.__internalTrafficFrames.at(-1));
    await page.waitForTimeout(300);
    const after = await page.evaluate(() => window.__internalTrafficFrames.at(-1));
    expect(after.id).toBe(actorId);
    expect(after.tick).toBe(before.tick);
    expect(after.x).toBeCloseTo(before.x, 8);
    if (vanBend) {
      await page.locator("#resume").click();
      await expect.poll(() => latestBody?.transport?.actors?.[0]?.curve_progress, { timeout: 90000 }).toBe(1);
    }
    await page.unrouteAll({ behavior: "wait" });
  });
}

test("traffic renderer resources remain stable through driving, view switches, pause and recovery", async ({ page }) => {
  test.setTimeout(420000);
  await page.addInitScript(() => localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
    defaultView: "2d", reducedMotion: true,
  })));
  const recoveries = [];
  await page.route("**/commands", async route => {
    const request = route.request().postDataJSON();
    if (request.command.action !== "recover") return route.continue();
    const response = await route.fetch();
    recoveries.push(await response.json());
    await route.fulfill({ response });
  });
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled({ timeout: 90000 });
  await page.evaluate(async () => {
    const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
    const updateTraffic = Map3DView.prototype.updateTraffic;
    Map3DView.prototype.updateTraffic = function(state) {
      const result = updateTraffic.call(this, state);
      if (state?.internal_transport && this.trafficRenderer) window.__trafficLifecycleView = this;
      return result;
    };
    const render = Map3DView.prototype.render;
    Map3DView.prototype.render = function(...args) {
      const result = render.call(this, ...args);
      if (this === window.__trafficLifecycleView)
        window.__trafficLifecycleFrame = (window.__trafficLifecycleFrame ?? 0) + 1;
      return result;
    };
  });
  await page.locator("#start").click();
  const skip = page.getByRole("button", { name: "Skip story" });
  if (await skip.isVisible()) await skip.click();
  await expect(page.locator("#welcome")).not.toBeVisible();
  await toggleDrivingView(page);
  await expect(page.locator("#map-3d")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Boolean(window.__trafficLifecycleView))).toBe(true);
  await expect.poll(() => page.evaluate(() => window.__trafficLifecycleView.trafficRenderer.batches.body.count))
    .toBeGreaterThan(0);
  await page.evaluate(() => {
    const view = window.__trafficLifecycleView, traffic = view.trafficRenderer;
    window.__trafficLifecycleResources = {
      traffic, group: traffic.group, geometry: traffic.geometry, material: traffic.material,
      meshes: [...traffic.meshes], buffers: traffic.meshes.map(mesh => mesh.instanceMatrix.array),
    };
  });
  const gpuResources = [];
  for (let cycle = 0; cycle < 4; cycle++) {
    await page.keyboard.down("w");
    await page.waitForTimeout(500);
    await page.keyboard.up("w");
    if (cycle === 0) await expect(page.locator("#speed")).not.toHaveText("0");
    await page.locator("#pause").click();
    await expect(page.locator("#pause-dialog")).toBeVisible();
    await page.locator("#recover-pause").click();
    await expect(page.locator("#garage-dialog")).toBeVisible();
    await page.locator("#garage-close").click();
    await toggleDrivingView(page);
    await expect(page.locator("#map")).toBeVisible();
    const previousFrame = await page.evaluate(() => window.__trafficLifecycleFrame);
    await toggleDrivingView(page);
    await expect(page.locator("#map-3d")).toBeVisible();
    await expect.poll(() => page.evaluate(() => window.__trafficLifecycleFrame))
      .toBeGreaterThan(previousFrame);
    await expect.poll(() => page.evaluate(() => {
      const view = window.__trafficLifecycleView;
      return !view.roadBuildTask && !view.curbWorkerPending && !view.stream?.pending.size
        && !view.cityPrepare && !view.cityTask && !view.cityQueue?.length && !view.cityOverlapPending;
    }), { timeout: 180000 }).toBe(true);
    await page.waitForTimeout(500);
    gpuResources.push(await page.evaluate(() => {
      const info = window.__trafficLifecycleView.renderer.info;
      return { ...info.memory, programs: info.programs.length };
    }));
    expect(await page.evaluate(() => {
      const view = window.__trafficLifecycleView, traffic = view.trafficRenderer;
      const initial = window.__trafficLifecycleResources;
      return traffic === initial.traffic && traffic.group === initial.group
        && traffic.geometry === initial.geometry && traffic.material === initial.material
        && view.scene.children.includes(initial.group)
        && traffic.meshes.length === initial.meshes.length
        && traffic.group.children.length === initial.meshes.length
        && traffic.meshes.every((mesh, i) => mesh === initial.meshes[i]
          && traffic.group.children[i] === mesh && mesh.instanceMatrix.array === initial.buffers[i]);
    })).toBe(true);
  }
  expect(recoveries).toHaveLength(4);
  expect(recoveries.every(response => response.transport.actors.some(actor => actor.id === actorId))).toBe(true);
  // Allow the first recovery cycle to warm geometry that becomes visible later.
  expect(gpuResources.slice(2)).toEqual([gpuResources[1], gpuResources[1]]);
});
