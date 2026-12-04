import { test, expect } from "@playwright/test";

test.use({ trace: "off" });

let mapFixture;
test.beforeAll(async ({ browser }) => {
  const page = await browser.newPage();
  const response = await page.goto("http://127.0.0.1:8765/api/map?stream=true");
  mapFixture = await response.json();
  await page.close();
});

async function setTrafficGate(page, enabled) {
  await page.route("**/api/map?stream=true", route => {
    const map = { ...mapFixture, transport_simulation: {
      ...mapFixture.transport_simulation, enabled,
    } };
    return route.fulfill({ json: map });
  });
}

test("traffic batches preserve silhouettes, elevation, capacity and resources", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async () => {
    const THREE = await import("/vendor/three/three.module.min.js");
    const { TrafficRenderer, TRAFFIC_CAPACITY } = await import("/traffic-render.mjs?v=traffic-footprint-1");
    const kinds = ["sedan", "hatchback", "taxi", "bus", "green_minibus", "red_minibus", "van", "motorcycle"];
    const dimensions = [[4.8, 1.8, 1.5], [4, 1.7, 1.5], [4.6, 1.8, 1.5], [10, 2.5, 4],
      [6, 2, 2.8], [6, 2, 2.8], [6, 2.2, 2.6], [2.4, .8, 1.8]];
    const archetypes = Object.fromEntries(kinds.map((kind, i) => [kind,
      { length: dimensions[i][0], width: dimensions[i][1], height: dimensions[i][2] }]));
    const scene = new THREE.Scene();
    const view = { scene, data: { transport_simulation: { enabled: true, archetypes } },
      edges: new Map([["road", { id: "road", a: "a", b: "b" }]]),
      nodes: { a: [0, 0], b: [100, 0] }, elevation: { node_heights: { a: 10, b: 20 } } };
    const vehicles = kinds.map((kind, i) => ({ id: kind, kind, point: [i * 3, 0],
      edge: "road", heading: 0, speed: 0, colour: i,
      motorcycle_lifecycle: kind === "motorcycle"
        ? { bike_id: kind, bike_solid: true, phase: "riding", elapsed: 0 } : undefined }));
    const traffic = new TrafficRenderer(view);
    traffic.update(vehicles);
    const matrix = new THREE.Matrix4(), position = new THREE.Vector3(), rotation = new THREE.Quaternion();
    const scale = new THREE.Vector3();
    const dimensionsAt = (batch, index) => {
      traffic.batches[batch].getMatrixAt(index, matrix);
      matrix.decompose(position, rotation, scale);
      return { position: position.toArray(), scale: scale.toArray(), rotation: rotation.toArray() };
    };
    const sedan = dimensionsAt("body", 0), bus = dimensionsAt("body", 3);
    const windows = traffic.batches.windows.count, details = traffic.batches.detail.count;
    const upright = dimensionsAt("rider", 0).rotation;
    const instanceBuffer = traffic.batches.body.instanceMatrix.array;
    vehicles[7].motorcycle_lifecycle = { ...vehicles[7].motorcycle_lifecycle, phase: "fallen", elapsed: 60 };
    traffic.update(vehicles);
    const fallen = dimensionsAt("rider", 0).rotation;
    vehicles[7].motorcycle_lifecycle = { ...vehicles[7].motorcycle_lifecycle, phase: "getting_up", elapsed: 45 };
    traffic.update(vehicles);
    const recovering = dimensionsAt("rider", 0).rotation;
    const reused = instanceBuffer === traffic.batches.body.instanceMatrix.array;
    traffic.update(Array.from({ length: 72 }, (_, i) => ({ ...vehicles[i % 8], id: String(i) })));
    const count72 = traffic.batches.body.count;
    traffic.update(Array.from({ length: TRAFFIC_CAPACITY }, (_, i) => ({ ...vehicles[3], id: String(i) })));
    const fullBusWindows = traffic.batches.windows.count;
    let capacityError = "";
    try { traffic.update(Array.from({ length: TRAFFIC_CAPACITY + 1 }, () => vehicles[0])); }
    catch (error) { capacityError = error.message; }
    traffic.update([]);
    const empty = Object.values(traffic.batches).every(mesh => mesh.count === 0);
    const lights = []; scene.traverse(object => { if (object.isLight) lights.push(object); });
    let geometryDisposals = 0, materialDisposals = 0;
    traffic.geometry.addEventListener("dispose", () => geometryDisposals++);
    traffic.material.addEventListener("dispose", () => materialDisposals++);
    traffic.dispose(); traffic.dispose();
    return { sedan, bus, windows, details, upright, fallen, recovering, reused, count72, fullBusWindows, capacityError,
      empty, lights: lights.length, sceneChildren: scene.children.length, geometryDisposals, materialDisposals };
  });
  expect(result.sedan.scale[0]).toBeCloseTo(4.8 * .996);
  expect(result.sedan.scale[2]).toBeCloseTo(1.8 * .996);
  expect(result.sedan.position[1]).toBeGreaterThan(10);
  expect(result.bus.scale[0]).toBeCloseTo(10 * .996);
  expect(result.bus.scale[1]).toBeGreaterThan(result.sedan.scale[1]);
  expect(result.windows).toBe(31);
  expect(result.details).toBe(19);
  expect(result.fallen).not.toEqual(result.upright);
  expect(result.recovering).not.toEqual(result.fallen);
  expect(result.reused).toBe(true);
  expect(result.count72).toBe(72);
  expect(result.fullBusWindows).toBe(576);
  expect(result.capacityError).toContain("Traffic capacity exceeded");
  expect(result.empty).toBe(true);
  expect(result.lights).toBe(0);
  expect(result.sceneChildren).toBe(0);
  expect(result.geometryDisposals).toBe(1);
  expect(result.materialDisposals).toBe(1);
});

test("all archetypes show bounded front and rear fake lights in both views", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async archetypes => {
    const THREE = await import("/vendor/three/three.module.min.js");
    const { drawTraffic } = await import("/map.mjs?v=traffic-footprint-1");
    const { TrafficRenderer, TRAFFIC_CAPACITY } = await import("/traffic-render.mjs?v=traffic-footprint-1");
    const scene = new THREE.Scene();
    const traffic = new TrafficRenderer({ scene, data: { transport_simulation: { archetypes } },
      edges: new Map([["road", { id: "road", a: "a", b: "b" }]]),
      nodes: { a: [0, 0], b: [100, 0] } });
    const colors = ["#f5e9bb", "#b52d36"];
    const samples = Object.entries(archetypes).map(([kind, spec], i) => {
      const length = i === 0 ? spec.length * .8 : spec.length;
      const width = i === 0 ? spec.width * .8 : spec.width;
      const vehicle = { id: kind, kind, point: [10, 0], edge: "road",
        heading: i % 2 ? Math.PI / 2 : 0, length, width, colour: 0 };
      const rectangles = [];
      const ctx = new Proxy({}, { get(target, key) {
        if (key in target) return target[key];
        return key === "fillRect" ? (...rect) => rectangles.push({ color: target.fillStyle, rect }) : () => {};
      } });
      drawTraffic(ctx, [vehicle], archetypes);
      traffic.update([vehicle]);
      const mesh = traffic.batches.detail, color = new THREE.Color();
      const matrix = new THREE.Matrix4(), position = new THREE.Vector3();
      const rotation = new THREE.Quaternion(), scale = new THREE.Vector3();
      const lamps = [];
      for (let index = 0; index < mesh.count; index++) {
        mesh.getColorAt(index, color);
        const hex = `#${color.getHexString()}`;
        if (!colors.includes(hex)) continue;
        mesh.getMatrixAt(index, matrix);
        matrix.decompose(position, rotation, scale);
        lamps.push({ color: hex,
          forward: (position.x - 10) * Math.cos(vehicle.heading) + position.z * Math.sin(vehicle.heading),
          length: scale.x, width: scale.z });
      }
      return { kind, length, width, rects: rectangles.filter(rect => colors.includes(rect.color)), lamps };
    });
    const taxi = { id: "taxi", kind: "taxi", point: [0, 0], edge: "road", heading: 0, colour: 0 };
    traffic.update(Array.from({ length: TRAFFIC_CAPACITY }, (_, i) => ({ ...taxi, id: String(i) })));
    const fullCount = traffic.batches.detail.count;
    const capacity = traffic.batches.detail.instanceMatrix.count;
    let dynamicLights = 0;
    scene.traverse(object => { if (object.isLight) dynamicLights++; });
    traffic.dispose();
    return { samples, fullCount, capacity, dynamicLights };
  }, mapFixture.transport_simulation.archetypes);
  expect(result.samples).toHaveLength(8);
  for (const sample of result.samples) {
    expect(sample.rects.map(rect => rect.color)).toEqual(["#f5e9bb", "#b52d36"]);
    expect(sample.rects[0].rect[0]).toBeGreaterThan(0);
    expect(sample.rects[1].rect[0]).toBeLessThan(0);
    for (const { rect: [x, y, length, width] } of sample.rects) {
      expect(x).toBeGreaterThanOrEqual(-sample.length / 2 - 1e-5);
      expect(x + length).toBeLessThanOrEqual(sample.length / 2 + 1e-5);
      expect(Math.abs(y) + width).toBeLessThanOrEqual(sample.width);
    }
    expect(sample.lamps.map(lamp => lamp.color)).toEqual(["#f5e9bb", "#b52d36"]);
    expect(sample.lamps[0].forward).toBeGreaterThan(0);
    expect(sample.lamps[1].forward).toBeLessThan(0);
    for (const lamp of sample.lamps) {
      expect(Math.abs(lamp.forward) + lamp.length / 2).toBeLessThanOrEqual(sample.length / 2 + 1e-5);
      expect(lamp.width).toBeLessThanOrEqual(sample.width);
    }
  }
  expect(result.fullCount).toBe(72 * 3);
  expect(result.fullCount).toBeLessThanOrEqual(result.capacity);
  expect(result.dynamicLights).toBe(0);
});

test("vehicle windscreens and van cargo silhouettes are distinct in both views", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async archetypes => {
    const THREE = await import("/vendor/three/three.module.min.js");
    const { drawTraffic } = await import("/map.mjs?v=traffic-footprint-1");
    const { TrafficRenderer, TRAFFIC_CAPACITY } = await import("/traffic-render.mjs?v=traffic-footprint-1");
    const traffic = new TrafficRenderer({ scene: new THREE.Scene(), data: { transport_simulation: { archetypes } },
      edges: new Map([["road", { id: "road", a: "a", b: "b" }]]),
      nodes: { a: [0, 0], b: [100, 0] } });
    const samples = {};
    for (const kind of ["sedan", "bus", "green_minibus", "van"]) {
      const vehicle = { id: kind, kind, point: [0, 0], edge: "road", heading: 0, colour: 0 };
      const rectangles = [];
      const ctx = new Proxy({}, { get(target, key) {
        if (key in target) return target[key];
        return key === "fillRect" ? (...rect) => rectangles.push({ color: target.fillStyle, rect }) : () => {};
      } });
      drawTraffic(ctx, [vehicle], archetypes);
      traffic.update([vehicle]);
      const mesh = traffic.batches.windows, matrix = new THREE.Matrix4();
      const position = new THREE.Vector3(), rotation = new THREE.Quaternion(), scale = new THREE.Vector3();
      const windows = [];
      for (let i = 0; i < mesh.count; i++) {
        mesh.getMatrixAt(i, matrix);
        matrix.decompose(position, rotation, scale);
        windows.push({ x: position.x, y: position.y, length: scale.x });
      }
      traffic.batches.upper.getMatrixAt(0, matrix);
      matrix.decompose(position, rotation, scale);
      const upperTop = position.y + scale.y / 2;
      traffic.batches.detail.getMatrixAt(0, matrix);
      matrix.decompose(position, rotation, scale);
      const detailBottom = position.y - scale.y / 2;
      traffic.batches.wheels.getMatrixAt(0, matrix);
      matrix.decompose(position, rotation, scale);
      const wheelOuterEdge = Math.abs(position.z) + scale.z / 2;
      traffic.batches.body.getMatrixAt(0, matrix);
      matrix.decompose(position, rotation, scale);
      const bodyOuterEdge = scale.z / 2;
      samples[kind] = { windows, roof: rectangles.filter(rect => rect.color === "#314b55"),
        upperTop, detailBottom, wheelOuterEdge, bodyOuterEdge };
    }
    const bus = { id: "bus", kind: "bus", point: [0, 0], edge: "road", heading: 0, colour: 0 };
    traffic.update(Array.from({ length: TRAFFIC_CAPACITY }, (_, i) => ({ ...bus, id: String(i) })));
    const capacity = traffic.batches.windows.instanceMatrix.count;
    const count = traffic.batches.windows.count;
    traffic.dispose();
    return { samples, capacity, count };
  }, mapFixture.transport_simulation.archetypes);
  const frontWindows = kind => result.samples[kind].windows.filter(window =>
    window.length < mapFixture.transport_simulation.archetypes[kind].length * .01 && window.x > 0);
  const rearWindows = kind => result.samples[kind].windows.filter(window =>
    window.length < mapFixture.transport_simulation.archetypes[kind].length * .01 && window.x < 0);
  for (const kind of ["sedan", "green_minibus"]) {
    expect(frontWindows(kind)).toHaveLength(1);
    expect(rearWindows(kind)).toHaveLength(1);
  }
  expect(frontWindows("bus")).toHaveLength(2);
  expect(rearWindows("bus")).toHaveLength(2);
  expect(frontWindows("bus")[0].y).not.toBeCloseTo(frontWindows("bus")[1].y);
  expect(frontWindows("van")).toHaveLength(1);
  expect(rearWindows("van")).toHaveLength(0);
  expect(result.samples.van.roof[0].rect[0]).toBeGreaterThan(0);
  expect(result.samples.van.windows.filter(window => window.length > .1).every(window => window.x > 0)).toBe(true);
  expect(result.samples.green_minibus.upperTop).toBeCloseTo(result.samples.green_minibus.detailBottom, 5);
  for (const [kind, sample] of Object.entries(result.samples)) {
    const width = mapFixture.transport_simulation.archetypes[kind].width;
    expect(sample.wheelOuterEdge).toBeGreaterThan(sample.bodyOuterEdge);
    expect(sample.wheelOuterEdge).toBeCloseTo(width / 2, 5);
  }
  expect(result.count).toBe(72 * 8);
  expect(result.count).toBeLessThanOrEqual(result.capacity);
});

test("repeated traffic updates and renderer disposal keep resources bounded", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async () => {
    const THREE = await import("/vendor/three/three.module.min.js");
    const { TrafficRenderer, TRAFFIC_CAPACITY } = await import("/traffic-render.mjs?v=traffic-footprint-1");
    const scene = new THREE.Scene();
    const view = { scene, data: { transport_simulation: {
      archetypes: { taxi: { length: 4.6, width: 1.8, height: 1.5 } },
    } }, edges: new Map([["road", { id: "road", a: "a", b: "b" }]]),
    nodes: { a: [0, 0], b: [100, 0] } };
    let bounded = true, disposals = 0;
    for (let cycle = 0; cycle < 10; cycle++) {
      const traffic = new TrafficRenderer(view);
      traffic.geometry.addEventListener("dispose", () => disposals++);
      traffic.material.addEventListener("dispose", () => disposals++);
      const buffers = traffic.meshes.map(mesh => mesh.instanceMatrix.array);
      for (let tick = 0; tick < 30; tick++) {
        const vehicles = Array.from({ length: tick % 2 ? TRAFFIC_CAPACITY : 1 }, (_, i) => ({
          id: String(i), kind: "taxi", point: [tick, 0], edge: "road", heading: 0,
          length: 2.61, width: 1.35,
        }));
        traffic.update(vehicles);
        bounded &&= traffic.meshes.every((mesh, i) => mesh.instanceMatrix.array === buffers[i]);
        bounded &&= scene.children.length === 1;
      }
      traffic.dispose();
      bounded &&= scene.children.length === 0;
    }
    return { bounded, disposals };
  });
  expect(result).toEqual({ bounded: true, disposals: 20 });
});

test("2D and 3D taxi bodies fit the simulated collider dimensions", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async () => {
    const THREE = await import("/vendor/three/three.module.min.js");
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const { drawTraffic } = await import("/map.mjs?v=traffic-footprint-1");
    const { TrafficRenderer } = await import("/traffic-render.mjs?v=traffic-footprint-1");
    const simulation = new TransportSimulation([{
      id: "taxi", kind: "taxi", x: 10, y: 0, heading: 0, speed: 0,
      length: 2.61, width: 1.35, mass: 1500,
    }]);
    const actor = simulation.snapshot().actors[0];
    const vehicle = { ...actor, point: [actor.x, actor.y], edge: "road", colour: 0 };
    const archetypes = { taxi: { length: 4.6, width: 1.8, height: 1.5 } };
    const rectangles = [];
    const ctx = new Proxy({}, { get(target, key) {
      if (key in target) return target[key];
      return key === "fillRect" ? (...args) => rectangles.push(args) : () => {};
    } });
    drawTraffic(ctx, [vehicle], archetypes);
    const scene = new THREE.Scene();
    const traffic = new TrafficRenderer({ scene, data: { transport_simulation: { archetypes } },
      edges: new Map([["road", { id: "road", a: "a", b: "b" }]]),
      nodes: { a: [0, 0], b: [100, 0] } });
    traffic.update([vehicle]);
    const matrix = new THREE.Matrix4(), position = new THREE.Vector3();
    const rotation = new THREE.Quaternion(), scale = new THREE.Vector3();
    traffic.batches.body.getMatrixAt(0, matrix);
    matrix.decompose(position, rotation, scale);
    traffic.dispose();
    return { collider: [actor.length, actor.width], rect: rectangles[0],
      scale: scale.toArray(), position: position.toArray() };
  });
  expect(result.rect).toEqual([-result.collider[0] / 2, -result.collider[1] / 2, ...result.collider]);
  expect(result.scale[0]).toBeCloseTo(result.collider[0] * .996, 5);
  expect(result.scale[2]).toBeCloseTo(result.collider[1] * .996, 5);
  expect(result.position[0]).toBeCloseTo(10, 5);
  expect(result.position[2]).toBeCloseTo(0, 5);
});

test("all traffic bodies use or fit within their simulated footprint", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async archetypes => {
    const THREE = await import("/vendor/three/three.module.min.js");
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const { drawTraffic } = await import("/map.mjs?v=traffic-footprint-1");
    const { TrafficRenderer } = await import("/traffic-render.mjs?v=traffic-footprint-1");
    const simulation = new TransportSimulation(Object.entries(archetypes).map(([kind, spec], i) => ({
      id: kind, kind, x: i * 40, y: 0, heading: i % 2 ? Math.PI / 2 : 0, speed: 0,
      length: spec.length, width: spec.width, mass: 1500,
    })));
    const scene = new THREE.Scene();
    const traffic = new TrafficRenderer({ scene, data: { transport_simulation: { archetypes } },
      edges: new Map([["road", { id: "road", a: "a", b: "b" }]]),
      nodes: { a: [0, 0], b: [1000, 0] } });
    const actors = simulation.snapshot().actors;
    traffic.update(actors.map(actor => ({ ...actor, point: [actor.x, actor.y], edge: "road", colour: 0 })));
    const matrix = new THREE.Matrix4(), position = new THREE.Vector3();
    const rotation = new THREE.Quaternion(), scale = new THREE.Vector3();
    const results = actors.map((actor, i) => {
      const rectangles = [];
      const ctx = new Proxy({}, { get(target, key) {
        if (key in target) return target[key];
        return key === "fillRect" ? (...args) => rectangles.push(args) : () => {};
      } });
      drawTraffic(ctx, [{ ...actor, point: [actor.x, actor.y], colour: 0 }], archetypes);
      traffic.batches.body.getMatrixAt(i, matrix);
      matrix.decompose(position, rotation, scale);
      return { kind: actor.kind, length: actor.length, width: actor.width, rect: rectangles[0],
        x: actor.x, y: actor.y, position: position.toArray(), scale: scale.toArray() };
    });
    traffic.dispose();
    return results;
  }, mapFixture.transport_simulation.archetypes);
  expect(result.map(item => item.kind).sort()).toEqual([
    "bus", "green_minibus", "hatchback", "motorcycle", "red_minibus", "sedan", "taxi", "van",
  ]);
  for (const item of result) {
    expect(item.rect).toEqual([-item.length / 2, -item.width / 2, item.length, item.width]);
    expect(item.position[0]).toBeCloseTo(item.x, 5);
    expect(item.position[2]).toBeCloseTo(item.y, 5);
    expect(item.scale[0]).toBeCloseTo(item.length * (item.kind === "motorcycle" ? .72 : .996), 5);
    expect(item.scale[2]).toBeCloseTo(item.width * (item.kind === "motorcycle" ? .65 : .996), 5);
  }
});

test("upright vehicle parts stay within the collider footprint", async ({ page }) => {
  await page.goto("/api/health");
  const violations = await page.evaluate(async archetypes => {
    const THREE = await import("/vendor/three/three.module.min.js");
    const { TrafficRenderer } = await import("/traffic-render.mjs?v=traffic-footprint-1");
    const traffic = new TrafficRenderer({ scene: new THREE.Scene(), data: { transport_simulation: { archetypes } },
      edges: new Map([["road", { id: "road", a: "a", b: "b" }]]),
      nodes: { a: [0, 0], b: [100, 0] } });
    const violations = [], matrix = new THREE.Matrix4(), local = new THREE.Matrix4();
    for (const [kind, spec] of Object.entries(archetypes)) {
      for (const factor of [1, .8]) for (const heading of [0, Math.PI / 3]) {
        const length = spec.length * factor, width = spec.width * factor;
        traffic.update([{ id: kind, kind, point: [10, 15], edge: "road", heading, length, width, colour: 0 }]);
        const inverse = traffic.root.matrix.clone().invert();
        for (const [name, mesh] of Object.entries(traffic.batches)) {
          for (let i = 0; i < mesh.count; i++) {
            mesh.getMatrixAt(i, matrix);
            local.multiplyMatrices(inverse, matrix);
            let outside = false;
            for (const x of [-.5, .5]) for (const y of [-.5, .5]) for (const z of [-.5, .5]) {
              const point = new THREE.Vector3(x, y, z).applyMatrix4(local);
              outside ||= Math.abs(point.x) > length / 2 + 1e-5 || Math.abs(point.z) > width / 2 + 1e-5;
            }
            if (outside) violations.push({ kind, factor, heading, part: name, index: i });
          }
        }
      }
    }
    traffic.dispose();
    return violations;
  }, mapFixture.transport_simulation.archetypes);
  expect(violations).toEqual([]);
});

test("2D and 3D motorcycle riders follow replayed fall, get-up, remount and pause phases", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async () => {
    const THREE = await import("/vendor/three/three.module.min.js");
    const { TransportSimulation } = await import("/transport-simulation.mjs?v=transport-21");
    const { drawTraffic } = await import("/map.mjs?v=traffic-footprint-1");
    const { TrafficRenderer } = await import("/traffic-render.mjs?v=traffic-footprint-1");
    const bike = { id: "bike", kind: "motorcycle", x: 0, y: 0, heading: 0, speed: 0,
      length: 2.4, width: .8, mass: 200 };
    const car = { id: "car", kind: "sedan", x: -2.2, y: 0, heading: 0, speed: 8,
      length: 2.4, width: .8, mass: 1200 };
    const player = { id: "__player__", kind: "taxi", x: 100, y: 0, heading: 0, speed: 0,
      length: 4.6, width: 1.8, mass: 1500 };
    const simulation = new TransportSimulation([bike, car]);
    simulation.stepExternalActor(player);
    Object.assign(simulation.actors.get("car"), { x: 30, y: 20, vx: 0, vy: 0 });
    const tick = () => simulation.stepExternalActor(player, {}, [], ["bike"]);
    for (let i = 0; i < 30; i++) simulation.stepExternalActor(player);
    const phases = { fallen: structuredClone(simulation.actors.get("bike").motorcycle_lifecycle) };
    for (let i = 0; i < 30; i++) tick();
    for (let i = 0; i < 45; i++) tick();
    phases.getting_up = structuredClone(simulation.actors.get("bike").motorcycle_lifecycle);
    for (let i = 0; i < 45; i++) tick();
    for (let i = 0; i < 30; i++) tick();
    phases.remounting = structuredClone(simulation.actors.get("bike").motorcycle_lifecycle);
    for (let i = 0; i < 30; i++) tick();
    phases.riding = structuredClone(simulation.actors.get("bike").motorcycle_lifecycle);

    const archetypes = { motorcycle: { length: 2.4, width: .8, height: 1.8 } };
    const canvasState = lifecycle => {
      const calls = [];
      const context = {
        save() {}, restore() {}, fillRect() {}, beginPath() {}, fill() {},
        translate: (...args) => calls.push(["translate", ...args]),
        rotate: (...args) => calls.push(["rotate", ...args]),
        ellipse: (...args) => calls.push(["ellipse", ...args]),
        arc: (...args) => calls.push(["arc", ...args]),
      };
      drawTraffic(context, [{ id: "bike", kind: "motorcycle", point: [0, 0],
        heading: 0, motorcycle_lifecycle: lifecycle }], archetypes);
      return calls;
    };
    const view = { scene: new THREE.Scene(), data: { transport_simulation: { archetypes } },
      edges: new Map([["road", { id: "road", a: "a", b: "b" }]]),
      nodes: { a: [0, 0], b: [100, 0] }, elevation: { node_heights: { a: 10, b: 10 } } };
    const renderer = new TrafficRenderer(view);
    const threeState = lifecycle => {
      renderer.update([{ id: "bike", kind: "motorcycle", point: [0, 0], edge: "road",
        heading: 0, motorcycle_lifecycle: lifecycle }]);
      const matrix = new THREE.Matrix4();
      const read = (batch, index) => {
        renderer.batches[batch].getMatrixAt(index, matrix);
        return matrix.toArray();
      };
      return { bike: read("body", 0), rider: [read("rider", 0), read("rider", 1)] };
    };
    const visual2d = Object.fromEntries(Object.entries(phases).map(([name, lifecycle]) =>
      [name, canvasState(lifecycle)]));
    const visual3d = Object.fromEntries(Object.entries(phases).map(([name, lifecycle]) =>
      [name, threeState(lifecycle)]));
    simulation.paused = true;
    const before = simulation.snapshot();
    simulation.stepExternalActor(player, {}, [], ["bike"]);
    const after = simulation.snapshot();
    const paused2d = canvasState(simulation.actors.get("bike").motorcycle_lifecycle);
    const paused3d = threeState(simulation.actors.get("bike").motorcycle_lifecycle);
    renderer.dispose();
    return { phases, visual2d, visual3d, paused2d, paused3d,
      riding2d: visual2d.riding, riding3d: visual3d.riding, pauseStable: JSON.stringify(before) === JSON.stringify(after) };
  });
  expect(result.phases.fallen.phase).toBe("fallen");
  expect(result.phases.fallen.elapsed).toBe(30);
  expect(result.phases.getting_up.phase).toBe("getting_up");
  expect(result.phases.remounting.phase).toBe("remounting");
  expect(result.phases.riding.phase).toBe("riding");
  expect(result.visual2d.fallen).not.toEqual(result.visual2d.getting_up);
  expect(result.visual2d.getting_up).not.toEqual(result.visual2d.remounting);
  expect(result.visual2d.remounting).not.toEqual(result.visual2d.riding);
  expect(result.visual3d.fallen).not.toEqual(result.visual3d.getting_up);
  expect(result.visual3d.getting_up).not.toEqual(result.visual3d.remounting);
  expect(result.visual3d.remounting).not.toEqual(result.visual3d.riding);
  expect(result.paused2d).toEqual(result.riding2d);
  expect(result.paused3d).toEqual(result.riding3d);
  expect(result.pauseStable).toBe(true);
});

test("3D traffic loads only when enabled and disposes safely during loading", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async () => {
    const THREE = await import("/vendor/three/three.module.min.js");
    const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
    const canvas = document.createElement("canvas");
    const renderer = new THREE.WebGLRenderer({ canvas, antialias: false });
    renderer.setSize(32, 32, false);
    const scene = new THREE.Scene();
    scene.add(new THREE.HemisphereLight("#9eb8c8", "#202a2d", 1.1));
    const sun = new THREE.DirectionalLight("#9bb2c4", 0.65);
    sun.position.set(-100, 180, -60);
    scene.add(sun);
    const view = Object.assign(Object.create(Map3DView.prototype), {
      data: {}, scene, renderer, lens: new THREE.PerspectiveCamera(48, 1, .3, 5000),
      canvas, edges: new Map(), nodes: {},
    });
    view.updateTraffic({});
    const absent = !view.trafficLoading && !view.trafficRenderer && view.scene.children.length === 2;
    view.data.transport_simulation = { enabled: false, archetypes: {} };
    view.updateTraffic({});
    const disabled = !view.trafficLoading && !view.trafficRenderer && view.scene.children.length === 2;
    view.data.transport_simulation.enabled = true;
    const waiting = Object.assign(Object.create(Map3DView.prototype), {
      data: { transport_simulation: { enabled: true, archetypes: {} } }, scene: new THREE.Scene(),
    });
    const warming = view.prewarmTraffic();
    waiting.updateTraffic({});
    waiting.trafficDisposed = true;
    await Promise.all([warming, waiting.trafficLoading]);
    const enabled = !!view.trafficRenderer && view.scene.children.length === 3;
    const gpuWarmed = view.trafficRenderer.warmed
      && renderer.info.memory.geometries === 1 && renderer.info.render.calls === 6;
    view.data.transport_simulation.enabled = false;
    view.updateTraffic({});
    const cleared = Object.values(view.trafficRenderer.batches).every(mesh => mesh.count === 0);
    view.trafficRenderer.dispose();
    renderer.dispose();
    return { absent, disabled, enabled, gpuWarmed, cleared, late: waiting.scene.children.length };
  });
  expect(result).toEqual({
    absent: true, disabled: true, enabled: true, gpuWarmed: true, cleared: true, late: 0,
  });
});

for (const mode of ["2d", "3d"]) test(`traffic renderer prewarms before gameplay when starting in ${mode}`, async ({ page }) => {
  await setTrafficGate(page, true);
  await page.addInitScript(view => localStorage.setItem("night-shift-hk.settings.v1",
    JSON.stringify({ defaultView: view })), mode);
  await page.route(/\/traffic-render\.mjs(?:\?.*)?$/, async route => {
    const response = await route.fetch();
    const source = await response.text();
    await route.fulfill({ response, body: `${source}
      const originalPrewarm = TrafficRenderer.prototype.prewarm;
      TrafficRenderer.prototype.prewarm = function() {
        originalPrewarm.call(this);
        window.__trafficPrewarmed = this.warmed;
      };` });
  });
  const requests = [];
  let startEnabledWhenRequested = null;
  let requestFinished = false;
  page.on("request", request => {
    if (request.url().includes("/traffic-render.mjs")) requests.push(request.url());
    if (request.url().endsWith("/traffic-render.mjs?v=traffic-footprint-1"))
      void page.locator("#start").isEnabled().then(enabled => { startEnabledWhenRequested = enabled; });
  });
  page.on("requestfinished", request => {
    if (request.url().endsWith("/traffic-render.mjs?v=traffic-footprint-1")) requestFinished = true;
  });
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled();
  expect(requests).toHaveLength(1);
  expect(requests[0]).toMatch(/\/traffic-render\.mjs\?v=traffic-footprint-1$/);
  expect(startEnabledWhenRequested).toBe(false);
  expect(requestFinished).toBe(true);
  expect(await page.evaluate(() => window.__trafficPrewarmed)).toBe(true);
  await expect(page.locator(mode === "2d" ? "#map" : "#map-3d")).toBeVisible();
  await expect(page.locator(mode === "2d" ? "#map-3d" : "#map")).toBeHidden();
});

test("disabled traffic does not request its renderer or timeline during startup", async ({ page }) => {
  await setTrafficGate(page, false);
  const requests = [];
  page.on("request", request => {
    if (request.url().includes("/traffic-render.mjs") || request.url().includes("/transport-simulation.mjs"))
      requests.push(request.url());
  });
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled();
  expect(requests).toEqual([]);
});

test("3D traffic load failures are visible without breaking the render loop", async ({ page }) => {
  await page.route(/\/traffic-render\.mjs(?:\?.*)?$/, route => route.abort());
  await page.goto("/api/health");
  const result = await page.evaluate(async () => {
    const THREE = await import("/vendor/three/three.module.min.js");
    const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
    const canvas = document.createElement("canvas");
    const errors = [];
    canvas.addEventListener("renderererror", event => errors.push(event.detail));
    const view = Object.assign(Object.create(Map3DView.prototype), {
      data: { transport_simulation: { enabled: true, archetypes: {} } },
      scene: new THREE.Scene(), edges: new Map(), nodes: {}, canvas,
    });
    view.updateTraffic({});
    await view.trafficLoading;
    const failed = Boolean(view.trafficLoadError) && !view.trafficRenderer;
    let updateError = "";
    try { view.updateTraffic({}); } catch (error) { updateError = error.message; }
    return { failed, errors, updateError, loading: view.trafficLoading };
  });
  expect(result.failed).toBe(true);
  expect(result.errors).toHaveLength(1);
  expect(result.errors[0]).toBeTruthy();
  expect(result.updateError).toBe("");
  expect(result.loading).toBeNull();
});

test("failed traffic GPU prewarm releases the renderer and reports the error", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async () => {
    const THREE = await import("/vendor/three/three.module.min.js");
    const { Map3DView } = await import("/map3d.mjs?v=traffic-footprint-1");
    const canvas = document.createElement("canvas");
    const errors = [];
    canvas.addEventListener("renderererror", event => errors.push(event.detail));
    const scene = new THREE.Scene();
    const light = new THREE.HemisphereLight();
    scene.add(light);
    const view = Object.assign(Object.create(Map3DView.prototype), {
      data: { transport_simulation: { enabled: true, archetypes: {} } },
      scene, canvas, lens: { far: 100 },
      renderer: { render() { throw new Error("GPU prewarm failed"); } },
    });
    await view.prewarmTraffic();
    return {
      error: view.trafficLoadError?.message,
      reported: errors,
      rendererCleared: view.trafficRenderer === null,
      sceneChildren: scene.children.length,
      lightRestored: light.parent === scene,
      loading: view.trafficLoading,
    };
  });
  expect(result).toEqual({
    error: "GPU prewarm failed", reported: ["GPU prewarm failed"],
    rendererCleared: true, sceneChildren: 1, lightRestored: true, loading: null,
  });
});

test("3D traffic load failure falls back to the 2D map", async ({ page }) => {
  await setTrafficGate(page, true);
  await page.route(/\/traffic-render\.mjs(?:\?.*)?$/, route => route.abort());
  await page.addInitScript(() => localStorage.setItem("night-shift-hk.settings.v1",
    JSON.stringify({ defaultView: "3d" })));
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled();
  await expect(page.locator("#view-error")).toBeVisible();
  await expect(page.locator("#map")).toBeVisible();
  await expect(page.locator("#start")).toBeEnabled();
});

test("traffic prewarm failure is reported when starting in 2D", async ({ page }) => {
  await setTrafficGate(page, true);
  await page.route(/\/traffic-render\.mjs(?:\?.*)?$/, route => route.abort());
  await page.addInitScript(() => localStorage.setItem("night-shift-hk.settings.v1",
    JSON.stringify({ defaultView: "2d" })));
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled();
  await expect(page.locator("#view-error")).toBeVisible();
  await expect(page.locator("#map")).toBeVisible();
});

test("3D context loss after traffic prewarm returns to the 2D map", async ({ page }) => {
  await setTrafficGate(page, true);
  await page.addInitScript(() => localStorage.setItem("night-shift-hk.settings.v1",
    JSON.stringify({ defaultView: "3d" })));
  await page.goto("/");
  await expect(page.locator("#start")).toBeEnabled();
  await expect(page.locator("#map-3d")).toBeVisible();
  await page.evaluate(() => {
    document.querySelector("#map-3d").dispatchEvent(new Event("webglcontextlost", { cancelable: true }));
  });
  await expect(page.locator("#map")).toBeVisible();
  await expect(page.locator("#map-3d")).toBeHidden();
  await expect(page.locator("#view-error")).toBeVisible();
});

test("2D map uses traffic dimensions only when enabled", async ({ page }) => {
  await page.goto("/api/health");
  const result = await page.evaluate(async () => {
    const { MapView } = await import("/map.mjs?v=traffic-footprint-1");
    const rectangles = [];
    const ctx = new Proxy({}, { get(target, key) {
      if (key in target) return target[key];
      return key === "fillRect" ? (...args) => rectangles.push(args) : () => {};
    } });
    const view = Object.assign(Object.create(MapView.prototype), {
      ctx, ratio: devicePixelRatio || 1, width: 200, height: 200, zoom: 1, camera: { x: 0, y: 0 },
      data: { bounds: [-100, -100, 100, 100], driving: {},
        transport_simulation: { enabled: true, archetypes: { bus: { length: 10, width: 2.5, height: 4 } } } },
      unique: [], stops: [], drawTiles() {}, drawTransport() {},
    });
    const state = { closed: [], traffic: {}, transport: { vehicles: [
      { id: "bus", kind: "bus", point: [10, 20], heading: 1, colour: 0 },
    ] } };
    const car = { x: 0, y: 0, heading: 0 };
    view.render(car, state, "en");
    const enabled = rectangles.some(rect => rect[2] === 10 && rect[3] === 2.5);
    rectangles.length = 0;
    view.data.transport_simulation.enabled = false;
    view.render(car, state, "en");
    const disabled = !rectangles.some(rect => rect[2] === 10 && rect[3] === 2.5);
    return { enabled, disabled };
  });
  expect(result).toEqual({ enabled: true, disabled: true });
});
