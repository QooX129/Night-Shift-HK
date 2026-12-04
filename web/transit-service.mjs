/**
 * Internal deterministic timeline over a builder-hashed route package.
 * Schedule and passenger-load values are gameplay estimates, not published
 * data or observed demand; this is not wired into live traffic or the renderer.
 */

export const TICKS_PER_SECOND = 60;
export const ESTIMATED_MIDNIGHT_HEADWAY_SECONDS = 15 * 60;
export const ESTIMATED_STOP_DWELL_SECONDS = 20;
export const ESTIMATED_CRUISE_SPEED_MPS = 8;
export const ESTIMATED_BOARDING_DEMAND_PER_STOP = 8;
export const ESTIMATED_PASSENGER_CAPACITY_BY_MODE = Object.freeze({
  bus: 40,
  gmb: 16,
});
export const MAX_SERVICE_ROUTES = 8;
export const MAX_ACTIVE_VEHICLES = 16;
export const MAX_ROUTE_VERTICES = 10_000;
export const MAX_ROUTE_STOPS = 2_000;
export const MAX_ROUTE_LENGTH_M = 120_000;
export const MAX_TICKS_PER_ADVANCE = 100_000;
export const MAX_RECORDED_EVENTS = 256;

const EPSILON = 1e-7;
const VERIFIED_PACKAGE = Symbol("verified route package");

export class TransitServiceError extends Error {}

function fail(message) {
  throw new TransitServiceError(message);
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function compareCodePoints(first, second) {
  const a = Array.from(first, char => char.codePointAt(0));
  const b = Array.from(second, char => char.codePointAt(0));
  for (let index = 0; index < Math.min(a.length, b.length); index++) {
    if (a[index] !== b[index]) return a[index] - b[index];
  }
  return a.length - b.length;
}

function pythonString(value) {
  for (let index = 0; index < value.length; index++) {
    const code = value.charCodeAt(index);
    if (code >= 0xd800 && code <= 0xdbff) {
      const next = value.charCodeAt(index + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) fail("Package JSON has an invalid string");
      index++;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      fail("Package JSON has an invalid string");
    }
  }
  return JSON.stringify(value);
}

function pythonFloat(value) {
  if (!Number.isFinite(value)) fail("Package JSON has a non-finite number");
  if (Object.is(value, -0)) return "-0.0";
  if (value === 0) return "0.0";

  const sign = value < 0 ? "-" : "";
  const source = String(Math.abs(value)).toLowerCase();
  const [mantissa, exponentText] = source.split("e");
  const exponent = exponentText === undefined ? 0 : Number(exponentText);
  const decimal = mantissa.split(".");
  let digits = decimal.join("");
  let power = exponent - (decimal[1]?.length ?? 0);
  while (digits.startsWith("0")) digits = digits.slice(1);
  while (digits.endsWith("0")) {
    digits = digits.slice(0, -1);
    power++;
  }
  const decimalExponent = digits.length + power - 1;

  if (decimalExponent >= 16 || decimalExponent < -4) {
    const fraction = digits.slice(1);
    const signedExponent = `${decimalExponent < 0 ? "-" : "+"}${String(Math.abs(decimalExponent)).padStart(2, "0")}`;
    return `${sign}${digits[0]}${fraction ? `.${fraction}` : ""}e${signedExponent}`;
  }

  const decimalPosition = digits.length + power;
  if (decimalPosition <= 0)
    return `${sign}0.${"0".repeat(-decimalPosition)}${digits}`;
  if (decimalPosition >= digits.length)
    return `${sign}${digits}${"0".repeat(decimalPosition - digits.length)}.0`;
  return `${sign}${digits.slice(0, decimalPosition)}.${digits.slice(decimalPosition)}`;
}

function parseBuilderJSON(source) {
  let offset = 0;
  const whitespace = () => {
    while (/\s/.test(source[offset] ?? "")) offset++;
  };
  const stringToken = () => {
    const start = offset++;
    while (offset < source.length) {
      const char = source[offset++];
      if (char === "\\") offset++;
      else if (char === '"') break;
    }
    const raw = source.slice(start, offset);
    let value;
    try {
      value = JSON.parse(raw);
    } catch {
      fail("Package JSON is invalid");
    }
    return { type: "string", value, raw };
  };
  const valueToken = () => {
    whitespace();
    const char = source[offset];
    if (char === '"') return stringToken();
    if (char === "{") {
      offset++;
      whitespace();
      const entries = [];
      const names = new Set();
      if (source[offset] === "}") {
        offset++;
        return { type: "object", entries };
      }
      while (offset < source.length) {
        whitespace();
        if (source[offset] !== '"') fail("Package JSON is invalid");
        const key = stringToken();
        if (names.has(key.value)) fail("Package JSON has duplicate object keys");
        names.add(key.value);
        whitespace();
        if (source[offset++] !== ":") fail("Package JSON is invalid");
        entries.push([key, valueToken()]);
        whitespace();
        const separator = source[offset++];
        if (separator === "}") break;
        if (separator !== ",") fail("Package JSON is invalid");
      }
      return { type: "object", entries };
    }
    if (char === "[") {
      offset++;
      whitespace();
      const items = [];
      if (source[offset] === "]") {
        offset++;
        return { type: "array", items };
      }
      while (offset < source.length) {
        items.push(valueToken());
        whitespace();
        const separator = source[offset++];
        if (separator === "]") break;
        if (separator !== ",") fail("Package JSON is invalid");
      }
      return { type: "array", items };
    }
    for (const [literal, value] of [["true", true], ["false", false], ["null", null]]) {
      if (source.startsWith(literal, offset)) {
        offset += literal.length;
        return { type: "literal", value, raw: literal };
      }
    }
    const number = /^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/.exec(source.slice(offset));
    if (!number) fail("Package JSON is invalid");
    offset += number[0].length;
    const raw = number[0];
    const isFloat = /[.eE]/.test(raw);
    let canonical;
    try {
      canonical = isFloat ? pythonFloat(Number(raw)) : BigInt(raw).toString();
    } catch (error) {
      if (error instanceof TransitServiceError) throw error;
      fail("Package JSON has an invalid number");
    }
    return { type: "number", canonical };
  };

  let root;
  try {
    root = valueToken();
    whitespace();
    if (offset !== source.length) fail("Package JSON is invalid");
    JSON.parse(source);
  } catch (error) {
    if (error instanceof TransitServiceError) throw error;
    fail("Package JSON is invalid");
  }
  if (root.type !== "object") fail("A route package must be a JSON object");

  const serialize = (node, topLevel = false) => {
    if (node.type === "string") return pythonString(node.value);
    if (node.type === "literal") return node.raw;
    if (node.type === "number") return node.canonical;
    if (node.type === "array") return `[${node.items.map(item => serialize(item)).join(", ")}]`;
    const entries = node.entries
      .filter(([key]) => !(topLevel && key.value === "version"))
      .sort(([a], [b]) => compareCodePoints(a.value, b.value));
    return `{${entries.map(([key, value]) =>
      `${pythonString(key.value)}: ${serialize(value)}`).join(", ")}}`;
  };
  return serialize(root, true);
}

async function validatePackageVersion(packageText, packageData) {
  const version = packageData.version;
  if (typeof version !== "string" || !version)
    fail("Validated package is missing its version hash");
  const crypto = globalThis.crypto;
  if (!crypto?.subtle || typeof TextEncoder !== "function")
    fail("Web Crypto is required to verify the route package");
  const canonical = parseBuilderJSON(packageText);
  const digest = await crypto.subtle.digest(
    "SHA-256", new TextEncoder().encode(canonical),
  );
  const actual = Array.from(new Uint8Array(digest), byte =>
    byte.toString(16).padStart(2, "0")).join("");
  if (version !== actual) fail("Package version hash mismatch");
}

function finiteNumber(value, label) {
  if (typeof value !== "number" || !Number.isFinite(value))
    fail(`${label} must be finite`);
  return value;
}

function routeKey(value) {
  if (!Array.isArray(value) || value.length !== 3)
    fail("Route keys must be (mode, route_id, direction)");
  const [mode, routeId, direction] = value;
  if (mode !== "bus" && mode !== "gmb")
    fail("Only validated bus and GMB routes can be serviced");
  for (const [label, item] of [["route_id", routeId], ["direction", direction]]) {
    if (!((typeof item === "string") ||
      (typeof item === "number" && Number.isSafeInteger(item))) ||
      item === "" || (typeof item === "string" && item.includes("\0")))
      fail(`Route ${label} is invalid`);
  }
  return [mode, routeId, direction];
}

const routeId = key => JSON.stringify(key);
const pythonRouteKey = key => `[${key.map(value =>
  typeof value === "string" ? pythonString(value) : String(value)).join(", ")}]`;

function scopeKey(value) {
  if (!isObject(value)) fail("Package selected route must be an object");
  return routeKey([value.mode, value.route_id, value.direction]);
}

function route(source, key) {
  const path = source.path;
  if (!Array.isArray(path) || path.length < 2 || path.length > MAX_ROUTE_VERTICES)
    fail(`Route ${routeId(key)} has an invalid path`);
  const points = [];
  const chainages = [0];
  for (const point of path) {
    if (!Array.isArray(point) || point.length !== 2)
      fail(`Route ${routeId(key)} has an invalid coordinate`);
    points.push([finiteNumber(point[0], "Route x"), finiteNumber(point[1], "Route y")]);
    if (points.length > 1) {
      const previous = points[points.length - 2];
      const segment = Math.hypot(points.at(-1)[0] - previous[0], points.at(-1)[1] - previous[1]);
      if (!Number.isFinite(segment)) fail(`Route ${routeId(key)} has an invalid segment`);
      chainages.push(chainages.at(-1) + segment);
    }
  }
  const length = chainages.at(-1);
  if (!(length > 0 && length <= MAX_ROUTE_LENGTH_M))
    fail(`Route ${routeId(key)} length is out of bounds`);

  const stops = source.stops;
  if (!Array.isArray(stops) || stops.length < 1 || stops.length > MAX_ROUTE_STOPS)
    fail(`Route ${routeId(key)} has invalid stops`);
  const normalizedStops = [];
  let previousDistance = -Infinity;
  for (let index = 0; index < stops.length; index++) {
    const stop = stops[index];
    if (!isObject(stop) || !Number.isSafeInteger(stop.stop_sequence) ||
      stop.stop_sequence !== index + 1)
      fail(`Route ${routeId(key)} stop order is invalid`);
    if (!((typeof stop.stop_id === "number" && Number.isSafeInteger(stop.stop_id)) ||
      (typeof stop.stop_id === "string" && stop.stop_id !== "")))
      fail(`Route ${routeId(key)} has an invalid stop id`);
    const distance = finiteNumber(stop.distance_m, "Stop distance");
    if (distance < -EPSILON || distance > length + EPSILON || distance <= previousDistance)
      fail(`Route ${routeId(key)} stop chainage is invalid`);
    normalizedStops.push({
      stop_id: stop.stop_id,
      stop_sequence: index + 1,
      distance_m: Math.min(length, Math.max(0, distance)),
    });
    previousDistance = distance;
  }

  if (!Array.isArray(source.portals)) fail(`Route ${routeId(key)} has invalid portals`);
  const portals = [];
  previousDistance = -Infinity;
  for (const portal of source.portals) {
    if (!isObject(portal) || !["entry", "exit"].includes(portal.kind))
      fail(`Route ${routeId(key)} has an invalid portal`);
    const distance = finiteNumber(portal.distance_m, "Portal distance");
    if (distance < -EPSILON || distance > length + EPSILON || distance <= previousDistance)
      fail(`Route ${routeId(key)} portal order is invalid`);
    portals.push({ kind: portal.kind, distance_m: Math.min(length, Math.max(0, distance)) });
    previousDistance = distance;
  }

  if (!Array.isArray(source.district_sections) || !source.district_sections.length)
    fail(`Route ${routeId(key)} has invalid district sections`);
  const sections = [];
  let previousEnd = -Infinity;
  for (const section of source.district_sections) {
    if (!isObject(section)) fail(`Route ${routeId(key)} has an invalid district section`);
    const start = finiteNumber(section.start_m, "District section start");
    const end = finiteNumber(section.end_m, "District section end");
    if (start < -EPSILON || end > length + EPSILON || start >= end ||
      start < previousEnd - EPSILON)
      fail(`Route ${routeId(key)} district sections are out of order`);
    sections.push([Math.max(0, start), Math.min(length, end)]);
    previousEnd = end;
  }

  return {
    key, points, chainages, length, stops,
    stopDistances: normalizedStops.map(stop => stop.distance_m),
    normalizedStops, portals,
    portalDistances: portals.map(portal => portal.distance_m),
    sections,
  };
}

function pointAt(routeData, distance) {
  if (distance <= 0) return routeData.points[0];
  if (distance >= routeData.length) return routeData.points.at(-1);
  let low = 0;
  let high = routeData.chainages.length;
  while (low < high) {
    const middle = (low + high) >>> 1;
    if (routeData.chainages[middle] <= distance) low = middle + 1;
    else high = middle;
  }
  const index = low - 1;
  const start = routeData.chainages[index];
  const end = routeData.chainages[index + 1];
  if (end <= start) return routeData.points[index + 1];
  const ratio = (distance - start) / (end - start);
  const [first, second] = routeData.points.slice(index, index + 2);
  return [
    first[0] + (second[0] - first[0]) * ratio,
    first[1] + (second[1] - first[1]) * ratio,
  ];
}

function inDistrict(routeData, distance) {
  return routeData.sections.some(([start, end]) =>
    start - EPSILON <= distance && distance <= end + EPSILON);
}

function upperBound(values, value) {
  let low = 0;
  let high = values.length;
  while (low < high) {
    const middle = (low + high) >>> 1;
    if (values[middle] <= value) low = middle + 1;
    else high = middle;
  }
  return low;
}

export class TransitService {
  // Keep the builder-written JSON text so Python's int/float hash encoding survives parsing.
  static async fromJSON(packageText, routeKeys) {
    if (typeof packageText !== "string") fail("A builder-produced package JSON string is required");
    let packageData;
    try {
      packageData = JSON.parse(packageText);
    } catch {
      fail("Package JSON is invalid");
    }
    if (!isObject(packageData) || packageData.schema_version !== 1 ||
      !Number.isSafeInteger(packageData.schema_version))
      fail("A schema-v1 validated route package is required");
    await validatePackageVersion(packageText, packageData);
    return new TransitService(packageData, routeKeys, VERIFIED_PACKAGE);
  }

  constructor(packageData, routeKeys, verified) {
    if (verified !== VERIFIED_PACKAGE)
      fail("Use TransitService.fromJSON to verify the package before use");
    const scope = packageData.route_scope;
    if (!isObject(scope) || scope.kind !== "explicit")
      fail("An explicitly scoped validated package is required");
    if (!Array.isArray(scope.selected_routes))
      fail("Package scope must list selected routes");
    const approvedKeys = scope.selected_routes.map(scopeKey);
    const approved = new Set(approvedKeys.map(routeId));
    if (approved.size !== approvedKeys.length)
      fail("Package scope contains duplicate routes");

    if (!Array.isArray(routeKeys) || routeKeys.length < 1 ||
      routeKeys.length > MAX_SERVICE_ROUTES)
      fail(`Select between 1 and ${MAX_SERVICE_ROUTES} routes for this prototype`);
    const keys = routeKeys.map(routeKey);
    const selected = new Set(keys.map(routeId));
    if (selected.size !== keys.length) fail("Duplicate service route key");
    if (keys.some(key => !approved.has(routeId(key))))
      fail("Service route is not approved by the package scope");

    if (!Array.isArray(packageData.routes)) fail("Package routes must be a list");
    const sources = new Map();
    for (const item of packageData.routes) {
      if (!isObject(item)) fail("Package route entry must be an object");
      const key = routeKey([item.mode, item.route_id, item.direction]);
      const id = routeId(key);
      if (sources.has(id)) fail(`Duplicate route in package: ${id}`);
      sources.set(id, item);
    }
    const missing = keys.find(key => !sources.has(routeId(key)));
    if (missing) fail(`Package route data missing: ${routeId(missing)}`);

    this.keys = [...keys].sort((a, b) =>
      compareCodePoints(pythonRouteKey(a), pythonRouteKey(b)));
    this.routes = new Map(this.keys.map(key => [
      routeId(key), route(sources.get(routeId(key)), key),
    ]));
    this.tick = 0;
    this.paused = false;
    this.vehicles = new Map();
    this.events = [];
    this.nextDepartureTick = new Map(this.keys.map(key => [routeId(key), 0]));
    this.departureIndex = new Map(this.keys.map(key => [routeId(key), 0]));
    this.dispatchDue();
  }

  emit(type, vehicle = null, details = {}) {
    const event = { type, tick: this.tick, ...details };
    if (vehicle) Object.assign(event, {
      vehicle_id: vehicle.id,
      mode: vehicle.mode,
      route_id: vehicle.route_id,
      direction: vehicle.direction,
    });
    this.events.push(event);
    if (this.events.length > MAX_RECORDED_EVENTS)
      this.events.splice(0, this.events.length - MAX_RECORDED_EVENTS);
  }

  newVehicle(key, departureIndex) {
    const routeData = this.routes.get(routeId(key));
    const [x, y] = pointAt(routeData, 0);
    return {
      id: JSON.stringify([...key, departureIndex]),
      mode: key[0],
      route_id: key[1],
      direction: key[2],
      distance_m: 0,
      x,
      y,
      status: "moving",
      dwell_ticks_remaining: 0,
      estimated_onboard_passengers: 0,
      estimated_passenger_capacity: ESTIMATED_PASSENGER_CAPACITY_BY_MODE[key[0]],
      next_stop: 0,
      next_portal: upperBound(routeData.portalDistances, EPSILON),
      in_district: inDistrict(routeData, 0),
    };
  }

  exchangePassengers(vehicle, routeData, stop) {
    const onboard = vehicle.estimated_onboard_passengers;
    const capacity = vehicle.estimated_passenger_capacity;
    const terminal = stop.stop_sequence === routeData.normalizedStops.length;
    const alighted = terminal ? onboard : Math.min(onboard, Math.ceil(onboard / 3));
    const remaining = onboard - alighted;
    const boarded = terminal ? 0 : Math.min(
      ESTIMATED_BOARDING_DEMAND_PER_STOP, capacity - remaining,
    );
    vehicle.estimated_onboard_passengers = remaining + boarded;
    this.emit("passenger_exchange", vehicle, {
      stop_id: stop.stop_id,
      stop_sequence: stop.stop_sequence,
      estimated_boarded: boarded,
      estimated_alighted: alighted,
      estimated_onboard_passengers: vehicle.estimated_onboard_passengers,
      estimated_passenger_capacity: capacity,
    });
  }

  dispatchDue() {
    const headwayTicks = ESTIMATED_MIDNIGHT_HEADWAY_SECONDS * TICKS_PER_SECOND;
    for (const key of this.keys) {
      const id = routeId(key);
      if (this.tick < this.nextDepartureTick.get(id)) continue;
      const departureIndex = this.departureIndex.get(id);
      this.departureIndex.set(id, departureIndex + 1);
      this.nextDepartureTick.set(id, this.nextDepartureTick.get(id) + headwayTicks);
      if (this.vehicles.size >= MAX_ACTIVE_VEHICLES) {
        this.emit("departure_skipped", null, {
          mode: key[0], route_id: key[1], direction: key[2],
          reason: "active_vehicle_cap",
        });
        continue;
      }
      const vehicle = this.newVehicle(key, departureIndex);
      this.vehicles.set(vehicle.id, vehicle);
      this.emit("departure", vehicle);
    }
  }

  stepVehicle(vehicle) {
    if (vehicle.dwell_ticks_remaining) {
      vehicle.dwell_ticks_remaining--;
      if (!vehicle.dwell_ticks_remaining) vehicle.status = "moving";
      return false;
    }
    const routeData = this.routes.get(routeId([
      vehicle.mode, vehicle.route_id, vehicle.direction,
    ]));
    const target = Math.min(routeData.length,
      vehicle.distance_m + ESTIMATED_CRUISE_SPEED_MPS / TICKS_PER_SECOND);
    while (true) {
      const stopDistance = vehicle.next_stop < routeData.normalizedStops.length
        ? routeData.stopDistances[vehicle.next_stop] : Infinity;
      const portalDistance = vehicle.next_portal < routeData.portals.length
        ? routeData.portalDistances[vehicle.next_portal] : Infinity;
      if (Math.min(stopDistance, portalDistance) > target + EPSILON) break;
      if (portalDistance <= stopDistance) {
        const portal = routeData.portals[vehicle.next_portal++];
        vehicle.distance_m = portal.distance_m;
        vehicle.in_district = portal.kind === "entry";
        [vehicle.x, vehicle.y] = pointAt(routeData, vehicle.distance_m);
        this.emit("portal", vehicle, {
          portal: portal.kind, distance_m: vehicle.distance_m,
        });
        continue;
      }
      const stop = routeData.normalizedStops[vehicle.next_stop++];
      vehicle.distance_m = stop.distance_m;
      [vehicle.x, vehicle.y] = pointAt(routeData, vehicle.distance_m);
      vehicle.status = "dwelling";
      vehicle.dwell_ticks_remaining = ESTIMATED_STOP_DWELL_SECONDS * TICKS_PER_SECOND;
      this.emit("stop_arrival", vehicle, {
        stop_id: stop.stop_id, stop_sequence: stop.stop_sequence,
        estimated_onboard_passengers: vehicle.estimated_onboard_passengers,
        estimated_passenger_capacity: vehicle.estimated_passenger_capacity,
      });
      this.exchangePassengers(vehicle, routeData, stop);
      return false;
    }

    vehicle.distance_m = target;
    [vehicle.x, vehicle.y] = pointAt(routeData, target);
    vehicle.in_district = inDistrict(routeData, target);
    if (target >= routeData.length - EPSILON) {
      this.emit("trip_complete", vehicle);
      return true;
    }
    return false;
  }

  advance(ticks) {
    if (!Number.isSafeInteger(ticks) || ticks < 0 || ticks > MAX_TICKS_PER_ADVANCE)
      fail(`Advance ticks must be an integer from 0 to ${MAX_TICKS_PER_ADVANCE}`);
    if (this.paused) return this.snapshot();
    for (let count = 0; count < ticks; count++) {
      this.tick++;
      for (const id of [...this.vehicles.keys()].sort(compareCodePoints)) {
        const vehicle = this.vehicles.get(id);
        if (this.stepVehicle(vehicle)) this.vehicles.delete(id);
      }
      this.dispatchDue();
    }
    return this.snapshot();
  }

  pause() {
    this.paused = true;
    return this.snapshot();
  }

  resume() {
    this.paused = false;
    return this.snapshot();
  }

  snapshot() {
    return {
      tick: this.tick,
      paused: this.paused,
      estimates: {
        basis: "game_estimate_not_published_schedule",
        published_schedule: false,
        start: "midnight_tick_zero",
        headway_seconds: ESTIMATED_MIDNIGHT_HEADWAY_SECONDS,
        dwell_seconds: ESTIMATED_STOP_DWELL_SECONDS,
        cruise_speed_mps: ESTIMATED_CRUISE_SPEED_MPS,
        passenger_model: "deterministic_game_estimate_not_observed_demand",
        boarding_demand_per_nonterminal_stop: ESTIMATED_BOARDING_DEMAND_PER_STOP,
        alighting_rule: "ceil_one_third_at_intermediate_stops_all_at_final_stop",
        passenger_capacity_by_mode: { ...ESTIMATED_PASSENGER_CAPACITY_BY_MODE },
        capacity_basis: "game_estimate_not_verified_vehicle_capacity",
      },
      routes: this.keys.map(([mode, route_id, direction]) => ({
        mode, route_id, direction,
      })),
      vehicles: [...this.vehicles.entries()].sort(([a], [b]) =>
        compareCodePoints(a, b)).map(([, vehicle]) => {
        const { next_stop, next_portal, ...publicVehicle } = vehicle;
        return { ...publicVehicle };
      }),
      events: this.events.map(event => ({ ...event })),
      next_departure_ticks: this.keys.map(key => ({
        mode: key[0], route_id: key[1], direction: key[2],
        tick: this.nextDepartureTick.get(routeId(key)),
      })),
    };
  }
}
