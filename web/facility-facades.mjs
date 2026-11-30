import * as THREE from "./vendor/three/three.module.min.js";

const STYLES = {
  "circle-k": ["OK便利店  CIRCLE K", "#c52b2d", "#ed822e"],
  "seven-eleven": ["7-ELEVEN", "#207e51", "#ed812e"],
  convenience: ["便利店  CONVENIENCE", "#a94e40", "#e7ae56"],
  mall: ["商場  SHOPPING", "#346b76", "#85b8c0"],
  restaurant: ["餐廳  RESTAURANT", "#a65037", "#e9ab65"],
  marketplace: ["街市  MARKET", "#3d846b", "#e5bf74"],
  "street-vendor": ["小販  STALL", "#bc5143", "#e0b454"],
  fuel: ["加油  FUEL", "#bf4236", "#e1c776"],
  parking: ["P  停車場", "#336b91", "#dce6e3"],
  "multi-storey": ["P  多層停車場", "#336b91", "#dce6e3"],
  hospital: ["醫院  HOSPITAL", "#507e7b", "#e0e5df"],
  clinic: ["診所  CLINIC", "#507e7b", "#e0e5df"],
  worship: ["禮拜  WORSHIP", "#756547", "#e5d7b3"],
  temple: ["廟宇  TEMPLE", "#8d332b", "#d9a64c"],
  fire: ["消防  FIRE", "#a9362e", "#d6c9b0"],
  police: ["警署  POLICE", "#365b88", "#d6e0e1"],
};
const KINDS = Object.keys(STYLES);
const GRID = 4;
const CELL = 256;

export function facilityTexture() {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = GRID * CELL;
  const ctx = canvas.getContext("2d");
  KINDS.forEach((kind, index) => {
    const [label, accent, trim] = STYLES[kind];
    const x = index % GRID * CELL, y = Math.floor(index / GRID) * CELL;
    ctx.fillStyle = "#b5b7a9"; ctx.fillRect(x, y, CELL, CELL);
    ctx.fillStyle = kind === "fire" ? "#8d3932" : kind === "parking" || kind === "multi-storey" ? "#283d42" : "#526e70";
    ctx.fillRect(x + 7, y + 75, 242, 181);
    ctx.fillStyle = "#d7d9ca";
    for (const column of [7, 85, 170, 241]) ctx.fillRect(x + column, y + 75, 7, 181);
    ctx.fillRect(x + 7, y + 244, 242, 12);
    if (kind === "fire") {
      ctx.fillStyle = "#dd9e87";
      for (let row = 90; row < 240; row += 20) ctx.fillRect(x + 10, y + row, 232, 3);
    } else if (kind === "temple") {
      ctx.fillStyle = "#9c302a";
      ctx.fillRect(x + 8, y + 75, 14, 181); ctx.fillRect(x + 227, y + 75, 14, 181);
    } else {
      ctx.fillStyle = "#acc4bb";
      for (const column of [22, 185]) {
        ctx.fillRect(x + column, y + 95, 48, 108);
        ctx.fillStyle = trim;
        for (let row = 115; row < 190; row += 24) ctx.fillRect(x + column + 4, y + row, 40, 4);
        ctx.fillStyle = "#acc4bb";
      }
    }
    ctx.fillStyle = accent; ctx.fillRect(x, y, CELL, 68);
    ctx.fillStyle = trim; ctx.fillRect(x, y + 68, CELL, 8);
    if (kind === "seven-eleven") {
      ctx.fillStyle = "#d7472c"; ctx.fillRect(x, y, CELL, 9);
      ctx.fillStyle = "#ed812e"; ctx.fillRect(x, y + 9, CELL, 9);
    }
    ctx.fillStyle = "#fff8e6"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.font = "bold 22px sans-serif";
    ctx.fillText(label, x + CELL / 2, y + 39, 242);
  });
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

export function appendFacilityFacade(positions, uvs, facility, footprint, bottom, height) {
  const index = KINDS.indexOf(facility.kind);
  if (index < 0) throw new Error(`Unknown facility style: ${facility.kind}`);
  let [[ax, az], [bx, bz]] = facility.wall;
  const center = footprint.reduce((sum, point) => [sum[0] + point[0] / footprint.length,
    sum[1] + point[1] / footprint.length], [0, 0]);
  const mx = (ax + bx) / 2, mz = (az + bz) / 2;
  const length = Math.hypot(bx - ax, bz - az);
  if (length < .5 || height <= 0) throw new Error(`Invalid facility facade: ${facility.id}`);
  if (-(bz - az) * (mx - center[0]) + (bx - ax) * (mz - center[1]) < 0)
    [ax, az, bx, bz] = [bx, bz, ax, az];
  const nx = -(bz - az) / length, nz = (bx - ax) / length;
  const u0 = (index % GRID + .002) / GRID, u1 = (index % GRID + .998) / GRID;
  const v1 = 1 - (Math.floor(index / GRID) + .002) / GRID;
  const v0 = 1 - (Math.floor(index / GRID) + .998) / GRID;
  const point = (x, y, depth) => [ax + (bx - ax) * x / CELL + nx * depth,
    bottom + height * (1 - y / CELL), az + (bz - az) * x / CELL + nz * depth];
  const uv = (x, y) => [u0 + (u1 - u0) * x / CELL, v1 - (v1 - v0) * y / CELL];
  const quad = (vertices, coords) => {
    for (const i of [0, 1, 2, 0, 2, 3]) {
      positions.push(...vertices[i]);
      uvs.push(...coords[i]);
    }
  };
  const face = (x0, y0, x1, y1, depth) => {
    const corners = [[x0, y1], [x1, y1], [x1, y0], [x0, y0]];
    quad(corners.map(([x, y]) => point(x, y, depth)), corners.map(([x, y]) => uv(x, y)));
  };
  const raised = (x0, y0, x1, y1, depth) => {
    face(x0, y0, x1, y1, depth);
    const corners = [[x0, y1], [x1, y1], [x1, y0], [x0, y0]];
    const shade = uv(100, 220);
    for (let i = 0; i < corners.length; i++) {
      const a = corners[i], b = corners[(i + 1) % corners.length];
      quad([point(...a, .09), point(...b, .09), point(...b, depth), point(...a, depth)],
        [shade, shade, shade, shade]);
    }
  };
  face(0, 0, CELL, CELL, .09);
  raised(0, 0, CELL, 76, .32);
  for (const x of [7, 85, 170, 241]) raised(x, 76, x + 7, CELL, .18);
}
