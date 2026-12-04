import * as THREE from "./vendor/three/three.module.min.js";
import { surfacePose } from "./elevation.mjs?v=tunnel-clearance-1";
import { motorcyclePose } from "./motorcycle-pose.mjs?v=motorcycle-rider-1";

export const TRAFFIC_CAPACITY = 72;

const PALETTE = ["#d6d5ca", "#586b7d", "#a33935", "#343b41", "#c5a36d", "#668777", "#d9dfe0", "#a6acaf"];

function bodyColour(vehicle) {
  if (vehicle.kind === "taxi") return "#bd343b";
  if (vehicle.kind === "green_minibus" || vehicle.kind === "red_minibus") return "#e8dcb9";
  if (vehicle.kind === "bus") return "#d9b866";
  return PALETTE[((vehicle.colour % PALETTE.length) + PALETTE.length) % PALETTE.length] ?? PALETTE[0];
}

export class TrafficRenderer {
  constructor(view) {
    this.view = view;
    this.geometry = new THREE.BoxGeometry(1, 1, 1);
    this.material = new THREE.MeshStandardMaterial({ color: "#ffffff", roughness: .8 });
    this.group = new THREE.Group();
    this.group.name = "traffic";
    this.batches = {};
    this.meshes = [];
    for (const [name, multiplier] of [["body", 1], ["upper", 1], ["windows", 8], ["wheels", 4], ["detail", 3], ["rider", 2]]) {
      const mesh = new THREE.InstancedMesh(this.geometry, this.material, TRAFFIC_CAPACITY * multiplier);
      mesh.name = `traffic-${name}`;
      mesh.count = 0;
      mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      mesh.frustumCulled = false;
      this.batches[name] = mesh;
      this.meshes.push(mesh);
      this.group.add(mesh);
    }
    this.root = new THREE.Object3D();
    this.riderRoot = new THREE.Object3D();
    this.part = new THREE.Object3D();
    this.matrix = new THREE.Matrix4();
    this.colour = new THREE.Color();
    this.point = { x: 0, y: 0 };
    this.warmed = false;
    view.scene.add(this.group);
  }

  prewarm() {
    if (this.warmed) return;
    const scene = this.view.scene, warmScene = new THREE.Scene();
    const lights = scene.children.filter(object => object.isLight);
    const position = this.group.position.clone();
    warmScene.background = scene.background;
    warmScene.fog = scene.fog;
    const offscreen = this.view.lens.far * 2;
    this.group.position.set(offscreen, offscreen, offscreen);
    for (const mesh of this.meshes) {
      mesh.setMatrixAt(0, this.matrix.identity());
      mesh.setColorAt(0, this.colour.set("#ffffff"));
      mesh.count = 1;
      mesh.instanceMatrix.needsUpdate = true;
      mesh.instanceColor.needsUpdate = true;
    }
    try {
      for (const light of lights) warmScene.add(light);
      warmScene.add(this.group);
      this.view.renderer.render(warmScene, this.view.lens);
      this.warmed = true;
    } finally {
      warmScene.remove(this.group);
      scene.add(this.group);
      for (const light of lights) {
        warmScene.remove(light);
        scene.add(light);
      }
      this.group.position.copy(position);
      this.group.updateMatrix();
      for (const mesh of this.meshes) mesh.count = 0;
    }
  }

  add(batch, x, y, z, length, height, width, colour, roll = 0, root = this.root) {
    const mesh = this.batches[batch], index = mesh.count++;
    this.part.position.set(x, y, z);
    this.part.scale.set(length, height, width);
    this.part.rotation.set(roll, 0, 0);
    this.part.updateMatrix();
    this.matrix.multiplyMatrices(root.matrix, this.part.matrix);
    mesh.setMatrixAt(index, this.matrix);
    mesh.setColorAt(index, this.colour.set(colour));
  }

  update(vehicles = []) {
    if (vehicles.length > TRAFFIC_CAPACITY)
      throw new Error(`Traffic capacity exceeded: ${vehicles.length} > ${TRAFFIC_CAPACITY}`);
    for (const mesh of this.meshes) mesh.count = 0;
    for (const vehicle of vehicles) {
      const spec = this.view.data.transport_simulation.archetypes[vehicle.kind];
      if (!spec) throw new Error(`Unknown traffic archetype ${vehicle.kind}`);
      const edge = this.view.edges.get(vehicle.edge);
      if (!edge) throw new Error(`Traffic vehicle ${vehicle.id} has unknown edge ${vehicle.edge}`);
      const l = vehicle.length ?? spec.length, w = vehicle.width ?? spec.width, h = spec.height;
      this.point.x = vehicle.point[0]; this.point.y = vehicle.point[1];
      const pose = surfacePose(this.view, edge, this.point, vehicle.heading);
      const bike = vehicle.kind === "motorcycle";
      const riderPose = bike ? motorcyclePose(vehicle.motorcycle_lifecycle) : null;
      const fall = riderPose?.bikeLean ?? 0;
      this.root.position.set(this.point.x, pose.height + (this.view.elevation ? .08 : 0), this.point.y);
      this.root.rotation.set(fall * 1.15, -vehicle.heading, pose.pitch, "YXZ");
      this.root.updateMatrix();
      this.riderRoot.position.copy(this.root.position);
      this.riderRoot.rotation.set(0, -vehicle.heading, pose.pitch, "YXZ");
      this.riderRoot.updateMatrix();
      const body = bodyColour(vehicle), tall = vehicle.kind === "bus" || vehicle.kind === "van"
        || vehicle.kind === "green_minibus" || vehicle.kind === "red_minibus";
      if (bike) {
        this.add("body", 0, h * .30, 0, l * .72, h * .25, w * .65, body);
        for (const x of [-.32, .32]) this.add("wheels", l * x, h * .17, 0, l * .22, h * .34, w * .42, "#20272b");
        const { phase, progress } = riderPose;
        const side = phase === "fallen" ? w * 1.05 * progress : phase === "getting_up"
          ? w * (1.05 - .2 * progress) : phase === "remounting" ? w * .85 * (1 - progress) : 0;
        const bodyY = phase === "fallen" ? h * (.68 - .55 * progress) : phase === "getting_up"
          ? h * (.13 + .42 * progress) : phase === "remounting"
            ? h * (.55 + .13 * progress) : h * .68;
        const bodyHeight = phase === "fallen" ? h * (.5 - .34 * progress) : phase === "getting_up"
          ? h * (.16 + .34 * progress) : h * .5;
        const bodyLength = phase === "fallen" ? l * (.24 + .12 * progress) : l * .24;
        const bodyWidth = phase === "fallen" ? w * (.62 - .24 * progress) : w * .62;
        const headY = phase === "fallen" ? h * (.96 - .75 * progress) : phase === "getting_up"
          ? h * (.21 + .74 * progress) : phase === "remounting"
            ? h * (.95 + .01 * progress) : h * .96;
        const headZ = phase === "riding" ? 0 : side;
        const bodyZ = phase === "riding" ? 0 : side;
        const riderRoll = phase === "fallen" ? progress * .35
          : phase === "getting_up" ? (1 - progress) * .35
            : phase === "remounting" ? (1 - progress) * .2 : 0;
        this.add("rider", -l * .08, bodyY, bodyZ, bodyLength, bodyHeight, bodyWidth,
          "#415b67", riderRoll, this.riderRoot);
        this.add("rider", l * .02, headY, headZ, l * .16, h * .18, w * .65,
          "#dedbd1", 0, this.riderRoot);
      } else {
        const baseHeight = tall ? h * .58 : h * .45;
        this.add("body", 0, h * .14 + baseHeight / 2, 0, l * .996, baseHeight, w * .996, body);
        const upperLength = tall ? l * .94 : l * (vehicle.kind === "hatchback" ? .66 : .55);
        const roofHeight = vehicle.kind === "green_minibus" || vehicle.kind === "red_minibus" ? h * .06 : 0;
        const upperHeight = h - h * .14 - baseHeight - roofHeight;
        this.add("upper", tall ? 0 : -l * .06, h - roofHeight - upperHeight / 2, 0, upperLength, upperHeight, w * .88,
          vehicle.kind === "taxi" ? "#d9d9cf" : body);
        for (const side of [-1, 1]) {
          for (const axle of [-.32, .32])
            this.add("wheels", l * axle, h * .16, side * w * .44, l * .18, h * .32, w * .12, "#1c2529");
          const rows = vehicle.kind === "bus" ? 2 : 1;
          for (let row = 0; row < rows; row++)
            this.add("windows", vehicle.kind === "van" ? l * .23 : tall ? 0 : -l * .06,
              h * (rows === 2 ? .48 + row * .32 : .78),
              side * w * (rows === 2 && row === 0 ? .498 : .441),
              vehicle.kind === "van" ? l * .24 : upperLength * .85,
              h * (rows === 2 ? .19 : .18), w * .004, "#314b55");
        }
        const rows = vehicle.kind === "bus" ? 2 : 1;
        for (let row = 0; row < rows; row++) {
          const windowY = h * (rows === 2 ? .48 + row * .32 : .78);
          const halfLength = rows === 2 && row === 0 ? l * .498 : upperLength / 2;
          const center = tall ? 0 : -l * .06;
          for (const end of vehicle.kind === "van" ? [1] : [-1, 1])
            this.add("windows", center + end * (halfLength + l * .001), windowY, 0,
              l * .002, h * (rows === 2 ? .19 : .18), w * .7, "#314b55");
        }
        if (vehicle.kind === "taxi")
          this.add("detail", 0, h * 1.04, 0, l * .18, h * .08, w * .4, "#f2e7ca");
        if (vehicle.kind === "green_minibus" || vehicle.kind === "red_minibus")
          this.add("detail", 0, h * .97, 0, l * .94, h * .06, w * .9,
            vehicle.kind === "green_minibus" ? "#318457" : "#b8403e");
      }
      const lampX = l * (bike ? .32 : .48);
      const lampY = h * (bike ? .435 : tall ? .73 : .60);
      this.add("detail", lampX, lampY, 0, l * .04, h * .02, w * .4, "#f5e9bb");
      this.add("detail", -lampX, lampY, 0, l * .04, h * .02, w * .4, "#b52d36");
    }
    for (const mesh of this.meshes) {
      mesh.instanceMatrix.needsUpdate = true;
      if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    }
  }

  dispose() {
    if (!this.group) return;
    this.view.scene.remove(this.group);
    for (const mesh of this.meshes) mesh.dispose();
    this.geometry.dispose();
    this.material.dispose();
    this.group = null;
  }
}
