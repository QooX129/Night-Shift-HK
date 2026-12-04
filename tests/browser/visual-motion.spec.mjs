import { test, expect } from "@playwright/test";

test("advertisement atlas renders chipped signs and shared animation through building fades", async ({ page }) => {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => { if (message.type() === "error") errors.push(message.text()); });
  await page.goto("/");
  const result = await page.evaluate(async () => {
    const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
    const { advertTexture, appendAdvertSign } = await import("/advertisement-signs.mjs?v=sign-detail-1");
    const THREE = await import("/vendor/three/three.module.min.js");
    const renderer = new THREE.WebGLRenderer();
    renderer.setSize(512, 512);
    const view = Object.assign(Object.create(Map3DView.prototype), {
      renderer, scene: new THREE.Scene(), sceneSize: new THREE.Vector2(512, 512),
      resources: [], data: { backdrop: [] }, stream: {}, refreshRainFootprints() {},
    });
    view.buildCity();
    const atlas = view.advertMaterial.map.image;
    const alpha = atlas.getContext("2d").getImageData(0, 0, atlas.width / 8, atlas.height / 7).data;
    let chipped = 0, painted = 0;
    for (let i = 3; i < alpha.length; i += 4) {
      if (alpha[i] === 0) chipped++;
      if (alpha[i] === 255) painted++;
    }
    const positions = [], uvs = [];
    appendAdvertSign(positions, uvs, [[-1, -1, 0], [1, -1, 0], [1, 1, 0], [-1, 1, 0]],
      [0, 0, -.18], 0, 0);
    const faceTexels = Math.abs(uvs[2] - uvs[0]) * atlas.width;
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
    geometry.setAttribute("uv", new THREE.Float32BufferAttribute(uvs, 2));
    geometry.setAttribute("buildingFade", new THREE.Float32BufferAttribute(
      new Float32Array(positions.length / 3), 1));
    const mesh = new THREE.Mesh(geometry, view.advertMaterial);
    view.scene.add(mesh);
    const camera = new THREE.OrthographicCamera(-1.3, 1.3, 1.3, -1.3, .1, 20);
    camera.position.z = 5;
    const target = new THREE.WebGLRenderTarget(512, 512);
    renderer.setRenderTarget(target);
    const sample = material => {
      mesh.material = material;
      renderer.render(view.scene, camera);
      const pixels = new Uint8Array(512 * 512 * 4);
      renderer.readRenderTargetPixels(target, 0, 0, 512, 512, pixels);
      return pixels;
    };
    view.advertTime.value = 0;
    const first = sample(view.advertMaterial);
    const highMap = view.advertMaterial.map;
    const lowMap = advertTexture(1024);
    view.advertMaterial.map = lowMap;
    const lowDetail = sample(view.advertMaterial);
    view.advertMaterial.map = highMap;
    lowMap.dispose();
    const closeDetailChanges = first.reduce((sum, value, i) => sum + Number(
      i % 4 !== 3 && Math.abs(value - lowDetail[i]) > 12), 0);
    const paintedPixels = pixels => pixels.reduce((sum, value, i) =>
      sum + Number(i % 4 === 0 && value + pixels[i + 1] + pixels[i + 2] > 0), 0);
    camera.zoom = .0625;
    camera.updateProjectionMatrix();
    const distant = sample(view.advertMaterial);
    const distantPixels = paintedPixels(distant), closePixels = paintedPixels(first);
    const drawCalls = renderer.info.render.calls;
    camera.zoom = 1;
    camera.updateProjectionMatrix();
    view.advertTime.value = 1;
    const second = sample(view.advertMaterial);
    const fades = view.buildingFadeMaterials.get(view.advertMaterial);
    const masked = sample(fades.masked);
    geometry.getAttribute("buildingFade").array.fill(.5);
    geometry.getAttribute("buildingFade").needsUpdate = true;
    const faded = sample(fades.faded);
    const changed = first.some((value, i) => value !== second[i]);
    const visible = first.some((value, i) => i % 4 !== 3 && value > 0);
    const maskedVisible = masked.some((value, i) => i % 4 !== 3 && value > 0);
    const fadedVisible = faded.some((value, i) => i % 4 !== 3 && value > 0);
    const mipmapped = highMap.generateMipmaps && highMap.minFilter === THREE.LinearMipmapLinearFilter;
    const limited = advertTexture(2048);
    const fitsLimitedGpu = limited.image.width <= 2048 && limited.image.height <= 2048;
    limited.dispose();
    geometry.dispose(); target.dispose();
    for (const resource of view.resources) resource.dispose();
    renderer.dispose(); renderer.forceContextLoss();
    return { chipped, painted, changed, visible, maskedVisible, fadedVisible, faceTexels,
      closeDetailChanges, distantPixels, closePixels, drawCalls, mipmapped, fitsLimitedGpu };
  });
  expect(result.faceTexels).toBeGreaterThanOrEqual(400);
  expect(result.closeDetailChanges).toBeGreaterThan(1000);
  expect(result.distantPixels).toBeGreaterThan(0);
  expect(result.distantPixels).toBeLessThan(result.closePixels / 100);
  expect(result.drawCalls).toBe(1);
  expect(result.mipmapped).toBe(true);
  expect(result.fitsLimitedGpu).toBe(true);
  expect(result.chipped).toBeGreaterThan(0);
  expect(result.painted).toBeGreaterThan(0);
  expect(result.visible).toBe(true);
  expect(result.changed).toBe(true);
  expect(errors).toEqual([]);
  expect(result.maskedVisible).toBe(true);
  expect(result.fadedVisible).toBe(true);
});

test("3D chase camera follows the taxi evenly when render start time jitters", async ({ page }) => {
  test.setTimeout(90000);
  await page.addInitScript(() => localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
    defaultView: "3d", junctionSelector: false,
  })));
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled({ timeout: 30000 });
  await page.locator("#start").click();
  await expect(page.locator("#map-3d")).toBeVisible({ timeout: 30000 });
  await page.evaluate(async () => {
    const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
    const render = Map3DView.prototype.render;
    let frame = 0;
    window.cameraSamples = [];
    Map3DView.prototype.render = function (...args) {
      // Simulate uneven physics/UI work before the render call within one animation frame.
      const until = performance.now() + (frame++ % 2 ? 6 : 0);
      while (performance.now() < until);
      const result = render.apply(this, args);
      window.cameraSamples.push({ camera: { x: this.lens.position.x, z: this.lens.position.z },
        taxi: { x: this.taxi.position.x, z: this.taxi.position.z } });
      return result;
    };
  });
  await page.keyboard.down("w");
  await page.waitForTimeout(4000);
  const samples = await page.evaluate(() => window.cameraSamples.splice(0));
  await page.keyboard.up("w");
  const ratios = [];
  for (let i = 1; i < samples.length; i++) {
    const [a, b] = [samples[i - 1], samples[i]];
    const taxi = Math.hypot(b.taxi.x - a.taxi.x, b.taxi.z - a.taxi.z);
    if (taxi > 0.2) ratios.push(Math.hypot(b.camera.x - a.camera.x, b.camera.z - a.camera.z) / taxi);
  }
  expect(ratios.length).toBeGreaterThan(30);
  const worst = Math.max(...ratios.map(ratio => Math.abs(ratio - 1)));
  expect(worst).toBeLessThan(0.15);
});

for (const mode of ["2d", "3d"]) test(`${mode} renders interpolated motion and snaps when paused`, async ({ page }) => {
  test.setTimeout(90000);
  await page.addInitScript(mode => {
    localStorage.setItem("night-shift-hk.settings.v1", JSON.stringify({
      defaultView: mode, junctionSelector: false,
    }));
    window.visualSamples = [];
  }, mode);
  await page.route(/\/app\.mjs\?/, async route => {
    const response = await route.fetch();
    const source = await response.text();
    const render = "view.render(visualCar, visualState, lang, approach, preview);";
    expect(source).toContain(render);
    await route.fulfill({ response, body: source.replace(render, `
      ${render}
      window.visualSamples.push({
        visual: { x: visualCar.x, y: visualCar.y },
        current: { x: car.x, y: car.y },
        previous: previousCar && { x: previousCar.x, y: previousCar.y },
        alpha: Math.max(0, Math.min(1, stepBank * 60)), paused,
        taxi: view === map3d ? { x: map3d.taxi.position.x, y: map3d.taxi.position.z } : null,
      });
    `) });
  });
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled({ timeout: 30000 });
  await page.locator("#start").click();
  await expect(page.locator("#welcome")).not.toBeVisible();
  if (mode === "3d") await expect(page.locator("#map-3d")).toBeVisible({ timeout: 30000 });
  await page.keyboard.down("w");
  await expect.poll(() => page.evaluate(() => window.visualSamples.filter(sample =>
    sample.previous && Math.hypot(sample.visual.x - sample.current.x,
      sample.visual.y - sample.current.y) > 1e-5).length)).toBeGreaterThan(5);
  await page.keyboard.up("w");
  const beforePause = await page.evaluate(() => window.visualSamples.length);
  await page.locator("#pause").click();
  await expect(page.locator("#pause-dialog")).toBeVisible();
  await expect.poll(() => page.evaluate(count =>
    window.visualSamples.slice(count).some(sample => sample.paused), beforePause)).toBe(true);
  const samples = await page.evaluate(() => window.visualSamples);
  const moving = samples.filter(sample => sample.previous &&
    Math.hypot(sample.current.x - sample.previous.x, sample.current.y - sample.previous.y) > 1e-5);
  expect(moving.length).toBeGreaterThan(5);
  for (const sample of moving) {
    expect(sample.visual.x).toBeCloseTo(sample.previous.x + (sample.current.x - sample.previous.x) * sample.alpha, 8);
    expect(sample.visual.y).toBeCloseTo(sample.previous.y + (sample.current.y - sample.previous.y) * sample.alpha, 8);
    if (mode === "3d") expect(sample.taxi).toEqual(sample.visual);
  }
  const paused = samples.slice(beforePause).filter(sample => sample.paused);
  expect(paused.length).toBeGreaterThan(0);
  for (const sample of paused) expect(sample.visual).toEqual(sample.current);
});
