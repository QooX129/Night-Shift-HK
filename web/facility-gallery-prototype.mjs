// Throwaway prototype: street-scene concepts for each previously suggested tag.
import * as THREE from "./vendor/three/three.module.min.js";

const categories = [
  { id: "shops", name: "Convenience shop", tags: "shop=convenience",
    concepts: [
      ["Circle K-inspired", "A red-and-orange convenience shop beneath a residential block."],
      ["7-Eleven-inspired", "A convenience shop with green, orange and red fascia stripes."],
    ] },
  { id: "mall", name: "Shopping mall", tags: "shop=mall",
    concepts: [
      ["Shopping podium", "A wide entrance under upper floors."],
      ["Glazed mall", "A taller glass-fronted entrance with a canopy."],
      ["Corner plaza", "A low shopping podium with a projecting entrance."],
    ] },
  { id: "restaurant", name: "Restaurant", tags: "amenity=restaurant",
    concepts: [
      ["Tea restaurant", "A neighborhood restaurant with a projecting sign."],
      ["Restaurant arcade", "A row of small eateries with awnings."],
      ["Standalone eatery", "A low restaurant with a covered front."],
    ] },
  { id: "markets", name: "Marketplace", tags: "amenity=marketplace",
    concepts: [
      ["Covered market", "A broad indoor-market entrance beneath a residential block."],
      ["Market arcade", "A covered row of market stalls beneath apartments."],
      ["Market hall", "A dedicated market hall with a tall, open entrance."],
    ] },
  { id: "vendor", name: "Street vendor", tags: "shop=street_vendor (previous suggestion; verify OSM tagging)",
    concepts: [
      ["Single stall", "A single curbside stall with a canopy and goods."],
      ["Stall row", "Three adjoining stalls with contrasting canopies."],
      ["Market kiosk", "A permanent kiosk with a counter and a sheltered display."],
    ] },
  { id: "fuel", name: "Petrol stations", tags: "amenity=fuel",
    concepts: [
      ["Roadside forecourt", "A simple canopy and two pump islands."],
      ["Compact station", "A smaller forecourt with one pump and a service kiosk."],
      ["Station & workshop", "A wide canopy beside a vehicle-service garage."],
    ] },
  { id: "parking", name: "Car park", tags: "amenity=parking",
    concepts: [
      ["Podium entrance", "An entrance set into the base of a residential tower."],
      ["Open car park", "An open lot with marked spaces and a small entrance booth."],
      ["Covered entrance", "A standalone covered entrance with a visible descending ramp."],
    ] },
  { id: "multi-storey", name: "Multi-storey car park", tags: "parking=multi-storey",
    concepts: [
      ["Open parking decks", "Open decks above a ground-level entrance."],
      ["Screened garage", "A parking structure screened by vertical facade fins."],
      ["Garage with ramp", "Open decks with a visible side ramp."],
    ] },
  { id: "medical", name: "Hospital", tags: "amenity=hospital",
    concepts: [
      ["Covered drop-off", "A hospital frontage with a covered drop-off."],
      ["Hospital tower", "A taller hospital entrance with a prominent medical sign."],
      ["Hospital campus", "A broad entrance with two side wings."],
    ] },
  { id: "clinic", name: "Clinic", tags: "amenity=clinic",
    concepts: [
      ["Neighborhood clinic", "A small street-front clinic beneath apartments."],
      ["Medical centre", "A narrow vertical medical centre with a projecting sign."],
      ["Clinic arcade", "Two clinic frontages under a residential block."],
    ] },
  { id: "temples", name: "Place of worship", tags: "amenity=place_of_worship",
    concepts: [
      ["Street-front temple", "A modest temple entrance beneath apartments."],
      ["Neighborhood church", "A small church facade with a pitched roof."],
      ["Community mosque", "A simple mosque-inspired facade with a dome."],
    ] },
  { id: "temple-building", name: "Temple building", tags: "building=temple",
    concepts: [
      ["Street-front shrine", "A modest temple entrance tucked between urban buildings."],
      ["Courtyard temple", "A low temple with a forecourt and lanterns."],
      ["Urban temple hall", "A taller temple hall with a layered roof and side wings."],
    ] },
  { id: "emergency", name: "Fire station", tags: "amenity=fire_station",
    concepts: [
      ["Two-bay station", "A fire station with two appliance-bay doors."],
      ["Fire station tower", "A two-bay station with a raised lookout tower."],
      ["Compact fire post", "A single-bay neighborhood fire post with a lookout."],
    ] },
  { id: "police", name: "Police station", tags: "amenity=police",
    concepts: [
      ["Civic station", "A civic frontage with a prominent entrance and blue sign."],
      ["Police post", "A compact street-front police post under a residential block."],
      ["Police compound", "A station frontage with a sheltered side entrance."],
    ] },
];

const canvas = document.querySelector("#scene");
const select = document.querySelector("#category");
const error = document.querySelector("#error");
const params = new URLSearchParams(location.search);
let category = categories.findIndex(item => item.id === params.get("category"));
if (category < 0) category = 0;
let variant = ["A", "B", "C"].indexOf(params.get("variant"));
if (variant < 0 || variant >= categories[category].concepts.length) variant = 0;

for (const item of categories) {
  const option = document.createElement("option");
  option.value = item.id;
  option.textContent = item.name;
  select.append(option);
}

try {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color("#101f2a");
  scene.fog = new THREE.Fog("#101f2a", 55, 100);
  const camera = new THREE.PerspectiveCamera(42, 1, .1, 150);
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  scene.add(new THREE.HemisphereLight("#b8d5ef", "#252c28", 2));
  const light = new THREE.DirectionalLight("#ffe0b0", 2.2);
  light.position.set(-12, 25, 18);
  scene.add(light);
  const world = new THREE.Group();
  scene.add(world);
  const objects = new THREE.Group();
  scene.add(objects);

  function box(group, x, y, z, w, h, d, color) {
    const material = new THREE.MeshStandardMaterial({ color, roughness: .85 });
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), material);
    mesh.position.set(x, y, z);
    group.add(mesh);
    return mesh;
  }
  function sign(group, text, x, y, z, w, h, color = "#d34531") {
    const image = document.createElement("canvas");
    image.width = 1024; image.height = 256;
    const ctx = image.getContext("2d");
    ctx.fillStyle = color; ctx.fillRect(0, 0, image.width, image.height);
    ctx.strokeStyle = "#f4e3bf"; ctx.lineWidth = 9; ctx.strokeRect(8, 8, 1008, 240);
    ctx.fillStyle = "#fff4d8"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.font = "bold 92px system-ui, sans-serif"; ctx.fillText(text, 512, 132, 950);
    const texture = new THREE.CanvasTexture(image);
    texture.colorSpace = THREE.SRGBColorSpace;
    const material = new THREE.MeshBasicMaterial({ map: texture });
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, h), material);
    mesh.position.set(x, y, z);
    group.add(mesh);
  }
  function tower(group, width = 12, height = 13, depth = 4, color = "#969589") {
    box(group, 0, height / 2, -1, width, height, depth, color);
    for (let y = 5.2; y < height - .5; y += 2) {
      for (let x = -width / 2 + 1; x < width / 2; x += 2) {
        box(group, x, y, depth / 2 - .96, .9, 1.05, .06, (Math.round(x + y) % 3) ? "#58757a" : "#dfc38d");
      }
    }
  }
  function storefront(group, x, width, title, color) {
    box(group, x, 1.45, 1.07, width, 2.7, .12, "#42616a");
    box(group, x, .2, 1.18, width, .35, .25, "#aaa69b");
    box(group, x, 2.9, 1.28, width, .25, 1, color);
    sign(group, title, x, 3.65, 1.17, width, .8, color);
  }
  function column(group, x, z, height, color = "#e9e1d1") {
    box(group, x, height / 2, z, .25, height, .25, color);
  }
  function taxi() {
    const car = new THREE.Group();
    box(car, 0, .55, 0, 3.5, .75, 1.55, "#be413c");
    box(car, -.1, 1.04, 0, 1.9, .45, 1.35, "#d5d9d4");
    box(car, -.1, 1.09, .69, 1.65, .25, .02, "#49646b");
    box(car, -.1, 1.4, 0, .65, .2, .4, "#ffe8a6");
    for (const x of [-1.1, 1.1]) for (const z of [-.8, .8]) box(car, x, .35, z, .65, .55, .15, "#1a2325");
    car.position.set(-6, 0, 9);
    world.add(car);
  }
  box(world, 0, -.2, 0, 60, .4, 60, "#273b3b");
  box(world, 0, .02, 8, 60, .05, 11, "#34464b");
  box(world, 0, .18, 2.25, 60, .3, 2.2, "#777e74");
  box(world, 0, .24, 3.34, 60, .12, .15, "#cbc4a7");
  for (let x = -28; x < 30; x += 8) box(world, x, .06, 10.5, 4, .02, .13, "#dfd9bd");
  taxi();

  function buildConvenience(i) {
    tower(objects, 12, 14);
    box(objects, 0, 1.65, 1.08, 8, 3.2, .12, "#48666b");
    box(objects, 0, 3.5, 1.16, 8.3, 1.1, .2, "#f1eee0");
    for (const x of [-3.9, -1.3, 1.3, 3.9]) box(objects, x, 1.65, 1.2, .1, 3.2, .12, "#deddd0");
    box(objects, 0, .35, 1.24, 2.5, .15, .12, "#e1dbcb");
    if (i === 0) {
      box(objects, 0, 3.67, 1.29, 8.2, .75, .1, "#be2d2b");
      box(objects, 0, 3.08, 1.29, 8.2, .25, .1, "#e0752e");
      sign(objects, "CIRCLE K  ·  OK便利店", 0, 3.68, 1.36, 5.8, .65, "#be2d2b");
      sign(objects, "OK", 4.7, 5, 1.25, 1.6, 1.6, "#be2d2b");
    } else {
      for (const [y, color] of [[3.95, "#d95628"], [3.7, "#e68b31"], [3.45, "#247d55"]])
        box(objects, 0, y, 1.29, 8.2, .24, .1, color);
      sign(objects, "7-ELEVEN", 0, 3.69, 1.36, 3.3, .7, "#237c53");
      sign(objects, "7-ELEVEN", 4.7, 5, 1.25, 1.8, 1.1, "#237c53");
    }
    for (const x of [-2.7, 2.7]) {
      box(objects, x, 1.1, 1.26, 1.45, 1.45, .05, "#c8d8c5");
      for (const y of [.65, 1.05, 1.45]) box(objects, x, y, 1.3, 1.3, .08, .05, i === 0 ? "#da765b" : "#b1bc75");
    }
  }

  function buildShops(i, kind) {
    const mall = kind === "mall", restaurant = kind === "restaurant";
    if (i === 2) box(objects, 0, 3, -1, mall ? 15 : 11, 6, 4, "#aea493");
    else tower(objects, mall ? 15 : 12, mall && i === 0 ? 11 : 14);
    if (restaurant && i === 1) {
      storefront(objects, -3.4, 4.1, "茶餐廳", "#c46e3b");
      storefront(objects, 1.2, 4.1, "小食", "#d94a3f");
    } else {
      storefront(objects, 0, mall ? 11 : i === 1 ? 8 : 6,
        mall ? "SHOPPING  商場" : restaurant ? "茶餐廳  EATERY" : "便利店  ·  OPEN",
        mall ? "#346b76" : restaurant ? "#c46e3b" : "#d34c37");
    }
    if (mall) {
      box(objects, 0, 1.3, 1.24, 2.2, 2.5, .08, "#84a9ad");
      box(objects, 0, 3, 1.8, 12, .18, 1.4, "#dbd6c6");
      if (i === 1) box(objects, 0, 6.8, 1.08, 8, 5, .1, "#659095");
      if (i === 2) box(objects, 0, 2, 2.1, 5, 3.8, 1.8, "#789da1");
    } else if (i === 1) {
      sign(objects, restaurant ? "食" : "便利", 5, 5.1, 1.3, 1.2, 2.2, "#d73735");
    } else if (i === 2) {
      box(objects, 0, 3.05, 2, 9, .18, 2.2, "#e5d6b8");
      if (restaurant) for (const x of [-3, 3]) box(objects, x, .7, 2.5, 1.2, .15, .8, "#a97850");
    }
  }
  function buildMarkets(i) {
    if (i === 0) {
      tower(objects, 13, 12);
      storefront(objects, 0, 9, "街市  MARKET", "#3d846b");
      for (const x of [-3, 0, 3]) box(objects, x, 1.2, 1.6, 2.2, .7, .9, "#ad805b");
    } else if (i === 1) {
      tower(objects, 13, 12);
      for (const [j, x] of [-4, 0, 4].entries()) {
        box(objects, x, .9, 2, 3, 1.1, 1.4, "#a17c59");
        box(objects, x, 2.6, 2, 3.4, .2, 2, ["#cc5549", "#d7b24f", "#4b8f89"][j]);
        for (const dx of [-1.3, 1.3]) column(objects, x + dx, 2.7, 2.5);
        for (const dx of [-.8, 0, .8]) box(objects, x + dx, 1.6, 2, .55, .35, .55, ["#bd694b", "#9aa85b", "#d9a85d"][j]);
      }
    } else {
      box(objects, 0, 3.5, -1, 14, 7, 5, "#a5a491");
      box(objects, 0, 6.8, 0, 15, .4, 6, "#658879");
      box(objects, 0, 2.1, 1.55, 8, 4, .15, "#405b56");
      sign(objects, "街市  MARKET HALL", 0, 5.3, 1.57, 10, 1, "#47816c");
      for (const x of [-4.7, 4.7]) column(objects, x, 1.7, 5, "#d6cbb0");
    }
  }
  function buildVendor(i) {
    if (i !== 2) tower(objects, 13, 12);
    else box(objects, 0, 2, -1, 8, 4, 4, "#a8a195");
    const stalls = i === 1 ? [-4, 0, 4] : [0];
    for (const [j, x] of stalls.entries()) {
      const width = i === 2 ? 6 : 3.2;
      box(objects, x, .9, 2, width, 1.1, 1.4, "#a17c59");
      box(objects, x, 2.6, 2, width + .4, .2, 2, ["#cc5549", "#d7b24f", "#4b8f89"][j]);
      for (const dx of [-width / 2 + .2, width / 2 - .2]) column(objects, x + dx, 2.7, 2.5);
      for (const dx of [-.8, 0, .8]) box(objects, x + dx, 1.6, 2, .55, .35, .55, "#d9a85d");
    }
    if (i === 2) sign(objects, "小販  STALL", 0, 3.4, 1.2, 5, .7, "#b54a3d");
  }
  function buildFuel(i) {
    const width = i === 1 ? 9 : 15;
    if (i === 2) {
      box(objects, 5.5, 2.6, -1.5, 4, 5.2, 5, "#999c92");
      box(objects, 5.5, 1.7, 1.05, 2.8, 3.2, .1, "#526665");
      sign(objects, "SERVICE", 5.5, 4.4, 1.08, 3.3, .65, "#b8463b");
    }
    box(objects, i === 2 ? -2 : 0, 4.4, 0, width - (i === 2 ? 4 : 0), .45, 6, "#eee0bf");
    box(objects, i === 2 ? -2 : 0, 4.68, 3.02, width - (i === 2 ? 4 : 0), .3, .08, "#c74439");
    for (const x of (i === 1 ? [-3.6, 3.6] : [-6, 2])) column(objects, x, 1.8, 4.4);
    for (const x of (i === 1 ? [0] : [-3.8, .5])) {
      box(objects, x, .8, 1, 1, 1.6, .7, "#e5ded0");
      box(objects, x, 1, 1.37, .7, .45, .05, "#4a6b71");
      box(objects, x, .3, 1.4, 1.6, .2, 1.4, "#d8bf72");
    }
    if (i === 1) {
      box(objects, 4.5, 1.5, -1.5, 3, 3, 3, "#a4aaa2");
      sign(objects, "SHOP", 4.5, 2.4, .02, 2.5, .55, "#c74439");
    }
    sign(objects, "FUEL  加油", i === 2 ? -2 : 0, 4.7, 3.09, 5, .6, "#c74439");
  }
  function buildParking(i, multi = false) {
    if (multi) {
      box(objects, 0, 4.5, -1, 13, 9, 5, "#64777a");
      for (let y = 3; y < 9; y += 2) box(objects, 0, y, 1.55, 13, .35, .35, "#c4c0af");
      for (const x of [-5, 0, 5]) column(objects, x, 1.6, 9, "#a8afa5");
      box(objects, 0, 1.65, 1.56, 6.5, 3.2, .1, "#273a3d");
      sign(objects, "P  停車場", 0, 3.85, 1.64, 5, .8, "#336b91");
      if (i === 1) for (const x of [-5, -3, -1, 1, 3, 5])
        box(objects, x, 6, 1.8, .25, 5.5, .3, "#dfd6bf");
      if (i === 2) {
        const ramp = box(objects, 7.3, 2.7, -.2, 3, .3, 7, "#aab1a6");
        ramp.rotation.x = -.35;
        for (const z of [-2, 2]) column(objects, 8.5, z, 3.8);
      }
      return;
    }
    if (i === 0) tower(objects, 12, 14);
    if (i === 1) {
      box(objects, 0, .15, -1, 14, .2, 7, "#505e5e");
      for (const x of [-5, -2.5, 0, 2.5, 5]) box(objects, x, .27, -.5, .1, .02, 4, "#ded6b7");
      box(objects, 5.3, 1.25, 1, 2, 2.5, 2, "#aab1a6");
    }
    if (i === 2) {
      box(objects, 0, 3.5, -1, 10, .4, 5, "#a9ae9f");
      for (const x of [-4.5, 4.5]) column(objects, x, 1, 3.5, "#a9ae9f");
      box(objects, 0, .15, 1.5, 7, .2, 5, "#505e5e");
      for (const x of [-2.4, 2.4]) box(objects, x, .4, 2, .16, .6, 4, "#e8d9ae");
    }
    if (i === 0) box(objects, 0, 1.65, 1.08, 6.5, 3.2, .1, "#273a3d");
    sign(objects, "P  停車場", 0, i === 1 ? 2.8 : 3.85, i === 0 ? 1.16 : 1.55, 5, .8, "#336b91");
    box(objects, 0, 1.15, 2.3, 5.8, .1, .12, "#f1d88e");
  }
  function buildMedical(i, hospital) {
    tower(objects, hospital ? 15 : i === 1 ? 8 : 12, hospital && i !== 1 ? 11 : 14, 4, "#b9b8a8");
    if (!hospital && i === 2) {
      storefront(objects, -3, 5, "診所  CLINIC", "#507e7b");
      storefront(objects, 3, 5, "醫務  CLINIC", "#67837a");
    } else storefront(objects, 0, hospital ? 10 : 6, hospital ? "醫院  HOSPITAL" : "醫務  CLINIC", "#507e7b");
    box(objects, -3, 4.9, 1.2, .35, 1.4, .12, "#df5650");
    box(objects, -3, 4.9, 1.21, 1.4, .35, .12, "#df5650");
    if (hospital) {
      box(objects, 0, 3.2, 2.3, 10, .25, 2.5, "#e3d9c8");
      for (const x of [-4.5, 4.5]) column(objects, x, 3.3, 3.2);
      if (i === 1) sign(objects, "醫院", 6.8, 7, 1.3, 1.4, 3, "#568b86");
      if (i === 2) for (const x of [-8, 8]) box(objects, x, 2.8, -.5, 3, 5.6, 4, "#c5c6b7");
    }
    if (!hospital && i === 1) sign(objects, "醫療", 4.5, 7, 1.3, 1.5, 3.2, "#568b86");
  }
  function buildTemples(i) {
    if (i === 0) tower(objects, 12, 12);
    else box(objects, 0, 3, -1, i === 2 ? 12 : 9, 6, 4.8, "#b68a6e");
    const width = i === 2 ? 12 : 8;
    box(objects, 0, 3.2, 1.4, width + 1, .45, 1.6, "#8c3d32");
    box(objects, 0, 3.65, 1.2, width, .45, 1.2, "#c07a42");
    if (i === 2) {
      box(objects, 0, 6.2, 0, 13.5, .45, 5.6, "#7f3b30");
      box(objects, 0, 6.6, 0, 11.5, .4, 4.8, "#bd7948");
    }
    box(objects, 0, 1.4, 1.08, 3.5, 2.8, .12, "#522f2b");
    for (const x of [-3, 3]) {
      box(objects, x, 1.6, 1.5, .4, 3.2, .4, "#a6312b");
      box(objects, x, 2.8, 2, .5, .65, .5, "#de4a38");
    }
    sign(objects, "廟宇  TEMPLE", 0, 3.15, 2.23, 4.5, .65, "#853126");
    if (i === 1) {
      for (const x of [-4, 4]) box(objects, x, .5, 3, .5, 1, .5, "#a6312b");
      box(objects, 0, .25, 3, 8, .12, 2, "#c7b18b");
    }
  }
  function buildWorship(i) {
    if (i === 0) { buildTemples(0); return; }
    box(objects, 0, 3.5, -1, 9, 7, 5, "#c6b8a5");
    box(objects, 0, 1.6, 1.55, 3, 3.2, .1, "#615e5a");
    if (i === 1) {
      const roof = new THREE.Mesh(new THREE.ConeGeometry(7.5, 2.8, 4),
        new THREE.MeshStandardMaterial({ color: "#7e514a" }));
      roof.rotation.y = Math.PI / 4;
      roof.position.set(0, 8.3, -1);
      objects.add(roof);
      box(objects, 0, 5.4, 1.62, .25, 1.8, .1, "#e5d7ac");
      box(objects, 0, 5.4, 1.63, 1.2, .25, .1, "#e5d7ac");
      sign(objects, "教堂  CHURCH", 0, 3.8, 1.65, 5, .65, "#667a7b");
    } else {
      const dome = new THREE.Mesh(new THREE.SphereGeometry(3.2, 24, 12, 0, Math.PI * 2, 0, Math.PI / 2),
        new THREE.MeshStandardMaterial({ color: "#56877f" }));
      dome.position.set(0, 7, -1);
      objects.add(dome);
      box(objects, 4, 5.3, -.5, 1.2, 10.6, 1.2, "#c6b8a5");
      sign(objects, "MOSQUE", 0, 4, 1.65, 5, .65, "#56877f");
    }
  }
  function buildEmergency(i) {
    const fire = i !== 1, width = i === 2 ? 8 : 13;
    box(objects, 0, 4.5, -1, width, 9, 5, fire ? "#bcb0a0" : "#a8b8ba");
    if (fire) {
      for (const x of (i === 0 ? [-3, 3] : [0])) {
        box(objects, x, 1.9, 1.55, i === 0 ? 4.5 : 4.8, 3.8, .1, "#963d33");
        for (let y = .6; y < 3.8; y += .55) box(objects, x, y, 1.62, i === 0 ? 4.2 : 4.5, .05, .03, "#d88b72");
      }
      if (i === 2) box(objects, 2.7, 10, -1, 2, 2, 2, "#cfc2ae");
    } else {
      box(objects, 0, 1.7, 1.55, 4, 3.4, .1, "#54727d");
      for (const x of [-4.5, 4.5]) box(objects, x, 4, 1.55, 2, 2, .1, "#5c7f87");
      box(objects, 0, 3.6, 2, 6, .2, 1.2, "#d1d2c3");
    }
    sign(objects, fire ? "消防  FIRE STATION" : "警署  POLICE", 0, 5.5, 1.57, width - 1, .9, fire ? "#b13e35" : "#365b88");
  }
  const builders = {
    shops: buildConvenience,
    mall: i => buildShops(i, "mall"),
    restaurant: i => buildShops(i, "restaurant"),
    markets: buildMarkets,
    vendor: buildVendor,
    fuel: buildFuel,
    parking: buildParking,
    "multi-storey": i => buildParking(i, true),
    medical: i => buildMedical(i, true),
    clinic: i => buildMedical(i, false),
    temples: buildWorship,
    "temple-building": buildTemples,
    emergency: i => {
      buildEmergency(i === 2 ? 2 : 0);
      if (i === 1) box(objects, 4.5, 10, -1, 3, 4, 3, "#cfc2ae");
    },
    police: i => {
      if (i === 1) {
        tower(objects, 12, 12, 4, "#a8b8ba");
        storefront(objects, 0, 6, "警署  POLICE", "#365b88");
      } else {
        buildEmergency(1);
        if (i === 2) {
          box(objects, 6.5, 2.5, -.5, 3, 5, 4, "#a8b8ba");
          box(objects, 6.5, 3, 2, 3.5, .2, 2, "#d1d2c3");
        }
      }
    },
  };

  function update() {
    while (objects.children.length) {
      const child = objects.children[0];
      objects.remove(child);
      child.geometry.dispose();
      if (child.material.map) child.material.map.dispose();
      child.material.dispose();
    }
    const selected = categories[category];
    builders[selected.id](variant);
    select.value = selected.id;
    document.querySelector("#variant").textContent = `${"ABC"[variant]} · ${selected.concepts[variant][0]}`;
    document.querySelector("#description").textContent = selected.concepts[variant][1];
    document.querySelector("#tags").textContent = `Tag: ${selected.tags}`;
    const url = new URL(location.href);
    url.searchParams.set("category", selected.id);
    url.searchParams.set("variant", "ABC"[variant]);
    history.replaceState(null, "", url);
  }
  function changeVariant(delta) {
    const count = categories[category].concepts.length;
    variant = (variant + delta + count) % count;
    update();
  }
  select.addEventListener("change", () => { category = categories.findIndex(item => item.id === select.value); variant = 0; update(); });
  document.querySelector("#previous").addEventListener("click", () => changeVariant(-1));
  document.querySelector("#next").addEventListener("click", () => changeVariant(1));
  window.addEventListener("keydown", event => {
    if (event.target.matches("input, textarea, select, [contenteditable]")) return;
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      changeVariant(event.key === "ArrowLeft" ? -1 : 1);
    }
  });
  let azimuth = .4, elevation = .38, distance = 33, drag = null;
  function positionCamera() {
    const targetHeight = camera.aspect < .8 ? 6 : 4;
    const adjustedDistance = distance * Math.max(1, .9 / camera.aspect);
    camera.position.set(adjustedDistance * Math.sin(azimuth) * Math.cos(elevation),
      targetHeight + adjustedDistance * Math.sin(elevation), adjustedDistance * Math.cos(azimuth) * Math.cos(elevation));
    camera.lookAt(0, targetHeight, 0);
  }
  canvas.addEventListener("pointerdown", event => {
    drag = { x: event.clientX, y: event.clientY };
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", event => {
    if (!drag) return;
    azimuth -= (event.clientX - drag.x) * .006;
    elevation = Math.max(.08, Math.min(1.2, elevation + (event.clientY - drag.y) * .006));
    drag = { x: event.clientX, y: event.clientY };
    positionCamera();
  });
  canvas.addEventListener("pointerup", () => { drag = null; });
  canvas.addEventListener("pointercancel", () => { drag = null; });
  canvas.addEventListener("wheel", event => {
    event.preventDefault();
    distance = Math.max(15, Math.min(55, distance + event.deltaY * .025));
    positionCamera();
  }, { passive: false });
  function resize() {
    renderer.setSize(innerWidth, innerHeight, false);
    camera.aspect = innerWidth / innerHeight;
    camera.updateProjectionMatrix();
    positionCamera();
  }
  window.addEventListener("resize", resize);
  resize();
  update();
  renderer.setAnimationLoop(() => renderer.render(scene, camera));
} catch (cause) {
  error.textContent = `Unable to start the 3D preview: ${cause.message}`;
}
