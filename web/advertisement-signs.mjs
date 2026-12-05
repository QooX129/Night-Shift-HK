import * as THREE from "./vendor/three/three.module.min.js";

const GRID = 8, CELL = 128, VARIANTS = 2;
const EDGE_CHIP_COUNT = 14;
const EDGE_CHIP_MIN_RADIUS = 1, EDGE_CHIP_RADIUS_RANGE = 6;
const FACE_CHIP_COUNT = 60;
const SIGNS = [
  ["深夜茶室", "NIGHT TEA", "#291b2a", "#ff7197", "neon"],
  ["大眾麵家", "NOODLES", "#eee6c9", "#a52229", "vertical"],
  ["餐廳", "RESTAURANT", "#a92324", "#f7db9b", "classic"],
  ["押", "PAWN", "#15584d", "#e7d29a", "round"],
  ["安康藥房", "PHARMACY", "#f2f0db", "#c63b32", "cross"],
  ["福星珠寶", "GOLD & JADE", "#671c21", "#e9c66c", "classic"],
  ["潮流特賣", "CITY STYLE", "#732a86", "#ffe34a", "sale"],
  ["星光旅館", "HOTEL", "#193a5a", "#7edafa", "neon"],
  ["四喜麻雀", "MAHJONG", "#eee5c8", "#21755b", "classic"],
  ["街坊理髮", "BARBER", "#e8eadf", "#416b8a", "stripes"],
  ["手機維修", "PHONE REPAIR", "#e8ca4d", "#273b38", "sale"],
  ["銀河戲院", "CINEMA", "#532633", "#f5d894", "bulbs"],
  ["百草涼茶", "HERBAL TEA", "#28604c", "#e9d7a3", "classic"],
  ["明視眼鏡", "OPTICAL", "#24516b", "#9ae4ed", "neon"],
  ["夜星 K歌", "KARAOKE", "#42165b", "#ed91f3", "neon"],
  ["清新洗衣", "LAUNDRY", "#e8efdf", "#499cb7", "classic"],
  ["朗豪坊", "LANGHAM PLACE", "#dce7e5", "#516d78", "classic"],
  ["OK便利店", "CIRCLE K", "#c52b2d", "#f4a54d", "classic"],
  ["7-ELEVEN", "CONVENIENCE", "#207e51", "#ed812e", "stripes"],
  ["便利店", "CONVENIENCE", "#a94e40", "#e7ae56", "classic"],
  ["街市", "MARKET", "#3d846b", "#e5bf74", "classic"],
  ["商場", "SHOPPING", "#346b76", "#b2e2e4", "classic"],
  ["診所", "CLINIC", "#507e7b", "#e0e5df", "cross"],
  ["小販", "STALL", "#bc5143", "#e0b454", "classic"],
];
const FACILITY_SIGNS = {
  restaurant: 2, "circle-k": 17, "seven-eleven": 18, convenience: 19,
  marketplace: 20, mall: 21, clinic: 22, "street-vendor": 23,
};
const FRAME_CELL = GRID * 7 - 1;
const ASPECTS = [
  1.9, .42, 2.1, 1, 1.9, 1.65, 1.8, 1.7,
  1.7, 1.75, 1.9, 1.7, 1.55, 1.65, 1.8, 1.55,
  2.5, 2.1, 2.1, 2, 1.8, 2, 1.8, 1.8,
];

export function facilityAdvertStyle(kind) {
  return FACILITY_SIGNS[kind];
}

export function advertStyle(seed, landmark = false) {
  return landmark ? 16 : seed % 16;
}

export function advertAspect(style) {
  return ASPECTS[style];
}

function hash(seed) {
  seed = Math.imul(seed ^ (seed >>> 16), 0x45d9f3b);
  seed = Math.imul(seed ^ (seed >>> 16), 0x45d9f3b);
  return (seed ^ (seed >>> 16)) >>> 0;
}

export function advertProjects(seed) {
  return hash(seed) % 10 < 7;
}

export function advertSize(style, seed, maxWidth, maxHeight) {
  const aspect = advertAspect(style);
  const scale = [.8, 1, 1.2][hash(seed + 7919) % 3];
  const height = Math.min((aspect < .7 ? 5.6 : 3.3) * scale, maxHeight, maxWidth / aspect);
  return { width: height * aspect, height };
}

function advertBounds(style) {
  const aspect = advertAspect(style);
  const width = Math.min(118, 118 * aspect), height = Math.min(118, 118 / aspect);
  return { x: (CELL - width) / 2, y: (CELL - height) / 2, width, height };
}

function randomGenerator(seed) {
  return () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 4294967296;
  };
}

export function advertTexture(maxTextureSize = 4096) {
  const scale = Math.min(4, maxTextureSize / (GRID * CELL));
  const canvas = document.createElement("canvas");
  canvas.width = GRID * CELL * scale;
  canvas.height = 7 * CELL * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  for (let style = 0; style < SIGNS.length; style++) for (let variant = 0; variant < VARIANTS; variant++) {
    const index = style * VARIANTS + variant;
    const [title, subtitle, background, accent, shape] = SIGNS[style];
    const random = randomGenerator(index + 1);
    const { x, y, width, height } = advertBounds(style);
    ctx.save();
    ctx.translate(index % GRID * CELL + x, Math.floor(index / GRID) * CELL + y);
    ctx.beginPath();
    if (shape === "round") ctx.arc(width / 2, height / 2, width / 2, 0, Math.PI * 2);
    else ctx.rect(0, 0, width, height);
    ctx.clip();
    ctx.fillStyle = background;
    ctx.fillRect(0, 0, width, height);
    ctx.strokeStyle = accent;
    ctx.lineWidth = shape === "neon" ? 5 : 4;
    if (shape === "neon") { ctx.shadowColor = accent; ctx.shadowBlur = 10 * scale; }
    if (shape === "round") {
      ctx.beginPath(); ctx.arc(width / 2, height / 2, width / 2 - 4, 0, Math.PI * 2); ctx.stroke();
    } else ctx.strokeRect(4, 4, width - 8, height - 8);
    ctx.shadowBlur = 0;
    if (shape === "stripes") {
      ctx.fillStyle = accent;
      ctx.fillRect(0, 0, width, 5);
      ctx.fillStyle = "#db5140"; ctx.fillRect(0, 5, width, 4);
    } else if (shape === "sale") {
      ctx.fillStyle = accent; ctx.fillRect(width * .18, height * .64, width * .64, height * .22);
      ctx.fillStyle = background; ctx.font = `bold ${Math.max(8, height * .16)}px sans-serif`;
      ctx.textAlign = "center"; ctx.fillText(style === 6 ? "SALE" : "SERVICE", width / 2, height * .81);
    } else if (shape === "bulbs") {
      ctx.fillStyle = "#fff1bd";
      for (let p = 12; p < width - 8; p += 14) {
        ctx.fillRect(p, 3, 3, 3); ctx.fillRect(p, height - 6, 3, 3);
      }
      for (let p = 12; p < height - 8; p += 14) {
        ctx.fillRect(3, p, 3, 3); ctx.fillRect(width - 6, p, 3, 3);
      }
    }
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillStyle = accent;
    if (shape === "neon") { ctx.shadowColor = accent; ctx.shadowBlur = 8 * scale; }
    if (shape === "vertical") {
      ctx.font = `bold ${Math.min(width * .6, height / 5)}px sans-serif`;
      [...title].forEach((character, i) => ctx.fillText(character, width / 2, height * (.16 + i * .225)));
    } else {
      const fontSize = shape === "round" ? height * .48 : Math.min(height * .38, width / Math.max(title.length, 3));
      ctx.font = `bold ${fontSize}px sans-serif`;
      ctx.fillText(title, width / 2, shape === "sale" ? height * .37 : height * .42, width - 14);
      ctx.font = `bold ${Math.min(9, height * .15)}px sans-serif`;
      ctx.fillText(subtitle, width / 2, shape === "sale" ? height * .94 : height * .76, width - 14);
    }
    ctx.shadowBlur = 0;
    for (let i = 0; i < 420; i++) {
      ctx.fillStyle = i % 3 ? "rgba(48,28,17,.24)" : "rgba(255,239,207,.26)";
      ctx.fillRect(random() * width, random() * height, 1 + random() * 2, 1 + random() * 2);
    }
    for (let i = 0; i < 20; i++) {
      const x = random() * width, y = random() < .5 ? random() * 8 : height - random() * 8;
      ctx.fillStyle = "rgba(76,38,19,.4)";
      ctx.beginPath(); ctx.ellipse(x, y, 1 + random() * 4, 1 + random() * 3, 0, 0, Math.PI * 2); ctx.fill();
      ctx.fillRect(x, y, 1, random() * 12);
    }
    ctx.globalCompositeOperation = "destination-out";
    ctx.fillStyle = "#000000";
    for (let i = 0; i < EDGE_CHIP_COUNT; i++) {
      let x, y;
      if (shape === "round") {
        const angle = random() * Math.PI * 2;
        x = width / 2 + (width / 2 - 1) * Math.cos(angle);
        y = height / 2 + (height / 2 - 1) * Math.sin(angle);
      } else {
        const edge = i % 4;
        x = edge === 0 ? 0 : edge === 1 ? width : random() * width;
        y = edge === 2 ? 0 : edge === 3 ? height : random() * height;
      }
      ctx.beginPath();
      for (let point = 0; point < 7; point++) {
        const angle = point * Math.PI * 2 / 7;
        const radius = EDGE_CHIP_MIN_RADIUS + random() * EDGE_CHIP_RADIUS_RANGE;
        const px = x + Math.cos(angle) * radius, py = y + Math.sin(angle) * radius;
        if (!point) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      }
      ctx.closePath(); ctx.fill();
    }
    for (let i = 0; i < FACE_CHIP_COUNT; i++) {
      const x = random() * width, y = random() * height, radius = .6 + random() * 2;
      ctx.beginPath();
      for (let point = 0; point < 7; point++) {
        const angle = point * Math.PI * 2 / 7, length = radius * (.5 + random() * .5);
        const px = x + Math.cos(angle) * length, py = y + Math.sin(angle) * length;
        if (!point) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      }
      ctx.closePath(); ctx.fill();
    }
    ctx.restore();
  }
  ctx.fillStyle = "#343332";
  ctx.fillRect(FRAME_CELL % GRID * CELL, Math.floor(FRAME_CELL / GRID) * CELL, CELL, CELL);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.generateMipmaps = true;
  texture.minFilter = THREE.LinearMipmapLinearFilter;
  texture.magFilter = THREE.LinearFilter;
  return texture;
}

export function appendAdvertSign(positions, uvs, corners, thickness, style, seed, reverse = false, doubleSided = false) {
  const cell = style * VARIANTS + ((seed ^ (seed >>> 4)) >>> 0) % VARIANTS;
  const { x, y, width, height } = advertBounds(style);
  const u0 = (cell % GRID * CELL + x) / (GRID * CELL);
  const u1 = (cell % GRID * CELL + x + width) / (GRID * CELL);
  const v1 = 1 - (Math.floor(cell / GRID) * CELL + y) / (7 * CELL);
  const v0 = 1 - (Math.floor(cell / GRID) * CELL + y + height) / (7 * CELL);
  const frontUvs = [[u0, v0], [u1, v0], [u1, v1], [u0, v1]];
  const backUvs = [[u1, v0], [u0, v0], [u0, v1], [u1, v1]];
  const back = corners.map(point => point.map((value, i) => value + thickness[i]));
  const quad = (vertices, coords, reversed = false) => {
    for (const i of reversed ? [0, 2, 1, 0, 3, 2] : [0, 1, 2, 0, 2, 3]) {
      positions.push(...vertices[i]); uvs.push(...coords[i]);
    }
  };
  quad(corners, reverse ? backUvs : frontUvs, reverse);
  if (doubleSided) quad(back, reverse ? frontUvs : backUvs, !reverse);
  const frameUv = [(FRAME_CELL % GRID + .5) / GRID, 1 - (Math.floor(FRAME_CELL / GRID + .5) / 7)];
  for (let i = 0; i < 4; i++) {
    const next = (i + 1) % 4;
    quad([corners[i], corners[next], back[next], back[i]], [frameUv, frameUv, frameUv, frameUv], !reverse);
  }
}
