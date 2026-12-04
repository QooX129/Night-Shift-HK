import { FALL_IMPACT_SPEED, newMotorcycleLifecycle, stepMotorcycleLifecycle } from "./motorcycle-lifecycle.mjs?v=1";

export const TRANSPORT_TICK_RATE = 60;
// Bump this when motion, contact, or command semantics change.
export const TRANSPORT_SIMULATION_VERSION = 21;
export const TRANSPORT_TICK_SECONDS = 1 / TRANSPORT_TICK_RATE;
export const TRANSPORT_MAX_ACTORS = 72;
export const TRANSPORT_MAX_TICKS_PER_COMMAND = 18;

const REPLAY_WINDOW = 32;
const SUBSTEPS = 4;
const MAX_SPEED = 45;
const ACCELERATION = 5;
const TURN_RATE = 1.2;
const RESTITUTION = .08;
const CONTACT_SLOP = 1e-6;
const BROADPHASE_CELL_SIZE = 16;
const LANE_GAP = 2;
const LANE_BRAKING = 8;
const MAX_LANE_LENGTH = 10000;
const MAX_PLAYER_CORRECTION = .5;
const ADMISSION_VISIBILITY = 300;
const ADMISSION_LOOKAHEAD = TRANSPORT_MAX_TICKS_PER_COMMAND * TRANSPORT_TICK_SECONDS + TRANSPORT_TICK_SECONDS;
// shortcut: synthetic visibility and worst-case closing/braking bounds; calibrate before release.
const ADMISSION_MARGIN = 2 * MAX_SPEED * ADMISSION_LOOKAHEAD + MAX_SPEED ** 2 / (2 * LANE_BRAKING);

export class SimulationError extends Error {}

function finite(value, label) {
  if (typeof value !== "number" || !Number.isFinite(value))
    throw new SimulationError(`${label} must be finite`);
  return value;
}

function canonical(value) {
  if (typeof value === "number" && !Number.isFinite(value))
    throw new SimulationError("Command contains a non-finite number");
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map(key => `${JSON.stringify(key)}:${canonical(value[key])}`).join(",")}}`;
  }
  if (value === undefined || typeof value === "function" || typeof value === "symbol")
    throw new SimulationError("Command must contain JSON values");
  return JSON.stringify(value);
}

function playerRoad(edgeId, tick) {
  if (edgeId !== null && (typeof edgeId !== "string" || !edgeId || edgeId.includes("\0")))
    throw new SimulationError("Invalid external player road edge");
  // Graph edge selection is not evidence that a globally unique deck is known.
  return { tick, edge_id: edgeId, deck: null };
}

function actor(source) {
  if (!source || typeof source !== "object" || typeof source.id !== "string" || !source.id || source.id.includes("\0"))
    throw new SimulationError("Actor must have a non-empty string id");
  const kind = source.kind ?? "car";
  if (typeof kind !== "string") throw new SimulationError("Actor kind must be a string");
  const length = finite(source.length, "Actor length"), width = finite(source.width, "Actor width");
  const mass = finite(source.mass, "Actor mass");
  if (length <= 0 || width <= 0 || mass <= 0)
    throw new SimulationError("Actor dimensions and mass must be positive");
  const heading = finite(source.heading ?? 0, "Actor heading");
  const speed = finite(source.speed ?? 0, "Actor speed");
  if (Math.abs(speed) > MAX_SPEED)
    throw new SimulationError(`Actor speed must be between ${-MAX_SPEED} and ${MAX_SPEED}`);
  const result = {
    id: source.id,
    kind,
    x: finite(source.x, "Actor x"),
    y: finite(source.y, "Actor y"),
    heading,
    vx: speed * Math.cos(heading),
    vy: speed * Math.sin(heading),
    length,
    width,
    mass,
  };
  if (kind === "motorcycle") {
    try {
      const lifecycle = stepMotorcycleLifecycle("motorcycle_lifecycle" in source
        ? source.motorcycle_lifecycle : newMotorcycleLifecycle(source.id), { paused: true });
      if (lifecycle.bike_id !== source.id) throw new TypeError("Motorcycle identity mismatch");
      result.motorcycle_lifecycle = lifecycle;
    } catch (error) {
      throw new SimulationError("Invalid motorcycle lifecycle", { cause: error });
    }
  } else if ("motorcycle_lifecycle" in source) {
    throw new SimulationError("Motorcycle lifecycle requires a motorcycle");
  }
  if ("lane" in source) {
    const lane = source.lane;
    if (!lane || typeof lane !== "object" || Array.isArray(lane))
      throw new SimulationError("Actor lane must be an object");
    if (Object.keys(lane).some(key => !["start", "end", "speed", "road", "transition", "corridor", "curve"].includes(key)))
      throw new SimulationError("Unsupported lane geometry");
    const points = [lane.start, lane.end].map(point => {
      if (!Array.isArray(point) || point.length !== 2)
        throw new SimulationError("Lane endpoints must be two coordinates");
      return point.map(value => finite(value, "Lane coordinate"));
    });
    const distance = Math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1]);
    const cruise = finite(lane.speed, "Lane speed");
    if (!(distance > 0 && distance <= MAX_LANE_LENGTH && cruise > 0 && cruise <= MAX_SPEED))
      throw new SimulationError("Lane length or speed is out of bounds");
    result.lane = { start: points[0], end: points[1], speed: cruise };
    if ("road" in lane) {
      const road = lane.road;
      if (!road || typeof road !== "object" || Array.isArray(road)
        || Object.keys(road).sort().join(",") !== "edge_id,estimated,offset,way,width")
        throw new SimulationError("Invalid estimated road lane");
      const laneWidth = finite(road.width, "Road lane width"), offset = finite(road.offset, "Road lane offset");
      if (typeof road.edge_id !== "string" || !road.edge_id || road.edge_id.includes("\0")
        || !Number.isSafeInteger(road.way) || road.way < 1
        || laneWidth < width + .5 || offset < 0 || road.estimated !== true)
        throw new SimulationError("Invalid estimated road lane");
      result.lane.road = { edge_id: road.edge_id, way: road.way, width: laneWidth, offset, estimated: true };
    }
    if ("transition" in lane) {
      const transition = lane.transition;
      if (!result.lane.road || !transition || typeof transition !== "object" || Array.isArray(transition)
        || Object.keys(transition).sort().join(",") !== "at,edge_id,way")
        throw new SimulationError("Invalid lane transition");
      const at = finite(transition.at, "Transition position");
      if (typeof transition.edge_id !== "string" || !transition.edge_id || transition.edge_id.includes("\0")
        || transition.edge_id === result.lane.road.edge_id || !Number.isSafeInteger(transition.way)
        || transition.way < 1 || !(width + length + LANE_GAP <= distance - at) || at < length)
        throw new SimulationError("Invalid lane transition");
      result.lane.transition = { at, edge_id: transition.edge_id, way: transition.way };
    }
    if ("corridor" in lane) {
      const corridor = lane.corridor;
      if (!result.lane.transition || !corridor || typeof corridor !== "object" || Array.isArray(corridor)
        || Object.keys(corridor).sort().join(",") !== "end,start,width")
        throw new SimulationError("Invalid incoming corridor");
      const points = [corridor.start, corridor.end].map(point => {
        if (!Array.isArray(point) || point.length !== 2) throw new SimulationError("Invalid incoming corridor");
        return point.map(value => finite(value, "Corridor coordinate"));
      });
      const width = finite(corridor.width, "Corridor width");
      const length = Math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1]);
      if (!(Number.isFinite(length) && length > 0 && width > 0))
        throw new SimulationError("Invalid incoming corridor");
      result.lane.corridor = { start: points[0], end: points[1], width };
    }
    if ("curve" in lane) {
      const curve = lane.curve;
      if (!result.lane.transition || "corridor" in lane || !curve || typeof curve !== "object"
        || Array.isArray(curve) || Object.keys(curve).sort().join(",") !== "control,corridors,headings,seam")
        throw new SimulationError("Unsupported lane geometry");
      const point = value => {
        if (!Array.isArray(value) || value.length !== 2) throw new SimulationError("Unsupported lane geometry");
        return value.map(item => finite(item, "Curve coordinate"));
      };
      const control = point(curve.control), headings = point(curve.headings);
      const seam = finite(curve.seam, "Curve seam");
      if (!(seam > 0 && seam < 1)) throw new SimulationError("Unsupported lane geometry");
      if (Math.abs(headings[1] - headings[0]) > Math.PI
        || !Array.isArray(curve.corridors) || curve.corridors.length !== 2)
        throw new SimulationError("Unsupported lane geometry");
      const corridors = curve.corridors.map(corridor => {
        if (!corridor || typeof corridor !== "object" || Array.isArray(corridor)
          || Object.keys(corridor).sort().join(",") !== "end,start,width")
          throw new SimulationError("Unsupported lane geometry");
        const start = point(corridor.start), end = point(corridor.end);
        const width = finite(corridor.width, "Corridor width");
        const length = Math.hypot(end[0] - start[0], end[1] - start[1]);
        if (!(Number.isFinite(length) && length > 0 && length <= MAX_LANE_LENGTH
          && width === result.lane.road.width))
          throw new SimulationError("Unsupported lane geometry");
        return { start, end, width };
      });
      result.lane.curve = { control, headings, corridors, seam };
      const progress = finite(source.curve_progress ?? 0, "Curve progress");
      if (!(progress >= 0 && progress <= 1) || !curveSafe(result))
        throw new SimulationError("Curve swept envelope is not proven safe");
      result.curve_progress = progress;
    }
  }
  if ("curve_progress" in source && !result.lane?.curve)
    throw new SimulationError("Unsupported lane geometry");
  if ("reserved" in source) {
    if (source.reserved !== true || !result.lane?.transition || result.lane.corridor)
      throw new SimulationError("Invalid transition reservation");
    result.reserved = true;
  }
  if ("reservation_observer" in source) {
    if (!result.reserved || typeof source.reservation_observer !== "string"
      || !source.reservation_observer || source.reservation_observer.includes("\0")
      || source.reservation_observer === source.id)
      throw new SimulationError("Invalid transition reservation observer");
    result.reservation_observer = source.reservation_observer;
  }
  if (result.reserved && !result.reservation_observer)
    throw new SimulationError("Transition reservation requires an observer");
  if ("blocked" in source || "blocked_by" in source) {
    const blockers = source.blocked_by;
    if (source.blocked !== true || !result.lane?.road || !Array.isArray(blockers) || !blockers.length
      || blockers.some(value => typeof value !== "string" || !value || value.includes("\0") || value === source.id)
      || new Set(blockers).size !== blockers.length)
      throw new SimulationError("Invalid road blocked state");
    result.blocked = true;
    result.blocked_by = [...blockers].sort();
  }
  return result;
}

function snapshotActor(source) {
  return { ...structuredClone(source), speed: Math.hypot(source.vx, source.vy) };
}

function curvePose(lane, progress) {
  const { start, end, curve } = lane, { control, headings } = curve, u = 1 - progress;
  return [u * u * start[0] + 2 * u * progress * control[0] + progress * progress * end[0],
    u * u * start[1] + 2 * u * progress * control[1] + progress * progress * end[1],
    headings[0] + progress * (headings[1] - headings[0])];
}

function curveDerivative(lane, progress) {
  return [0, 1].map(i => 2 * ((1 - progress) * (lane.curve.control[i] - lane.start[i])
    + progress * (lane.end[i] - lane.curve.control[i])));
}

function curveSeamClear(vehicle) {
  const lane = vehicle.lane, [x, y] = curvePose(lane, lane.curve.seam);
  const radius = Math.hypot(vehicle.length, vehicle.width) / 2;
  const margin = 1e-9 * Math.max(1, Math.abs(x), Math.abs(y), Math.abs(vehicle.x), Math.abs(vehicle.y));
  return Math.hypot(vehicle.x - x, vehicle.y - y) > radius + lane.road.width / 2 + margin;
}

function curveSafe(vehicle) {
  const lane = vehicle.lane, curve = lane.curve;
  const radius = Math.hypot(vehicle.length, vehicle.width) / 2;
  const coordinates = [...lane.start, ...lane.end, ...curve.control,
    ...curve.corridors.flatMap(corridor => [...corridor.start, ...corridor.end])];
  const margin = 1e-9 * Math.max(1, ...coordinates.map(Math.abs));
  const clearance = (x, y, corridor) => {
    const [ax, ay] = corridor.start, [bx, by] = corridor.end;
    let dx = bx - ax, dy = by - ay;
    const length = Math.hypot(dx, dy);
    dx /= length;
    dy /= length;
    const distance = Math.max(0, Math.min(length, (x - ax) * dx + (y - ay) * dy));
    return corridor.width / 2 - Math.hypot(x - ax - distance * dx, y - ay - distance * dy);
  };
  // Each tile is convex and must fit one convex lane capsule throughout the interval.
  const intervals = [[0, 1, 0]];
  while (intervals.length) {
    const [low, high, depth] = intervals.pop(), mid = (low + high) / 2;
    const [x, y, heading] = curvePose(lane, mid);
    const travel = (Math.max(Math.hypot(...curveDerivative(lane, low)),
      Math.hypot(...curveDerivative(lane, high)))
      + radius * Math.abs(curve.headings[1] - curve.headings[0])) * (high - low) / 2;
    const cosine = Math.cos(heading), sine = Math.sin(heading);
    let available = Infinity;
    for (let tile = 0; tile < 8; tile++) {
      const corners = [];
      for (const forward of [vehicle.length * (tile / 8 - .5), vehicle.length * ((tile + 1) / 8 - .5)]) {
        for (const side of [-vehicle.width / 2, vehicle.width / 2])
          corners.push([x + forward * cosine - side * sine, y + forward * sine + side * cosine]);
      }
      const tileClearance = Math.max(...curve.corridors.map(corridor =>
        Math.min(...corners.map(([px, py]) => clearance(px, py, corridor)))));
      available = Math.min(available, tileClearance);
    }
    if (!Number.isFinite(available) || available < margin) return false;
    if (available >= travel + margin) continue;
    if (depth === 15 || !Number.isFinite(travel)) return false;
    intervals.push([low, mid, depth + 1], [mid, high, depth + 1]);
  }
  return true;
}

function controls(source) {
  if (source == null) return [0, 0];
  if (typeof source !== "object" || Array.isArray(source))
    throw new SimulationError("Actor controls must be an object");
  const throttle = finite(source.throttle ?? 0, "Throttle");
  const steer = finite(source.steer ?? 0, "Steering");
  if (throttle < -1 || throttle > 1 || steer < -1 || steer > 1)
    throw new SimulationError("Throttle and steering must be between -1 and 1");
  return [throttle, steer];
}

function overlap(a, b) {
  const deltaX = b.x - a.x, deltaY = b.y - a.y;
  const forwardA = [Math.cos(a.heading), Math.sin(a.heading)];
  const forwardB = [Math.cos(b.heading), Math.sin(b.heading)];
  const rightA = [-forwardA[1], forwardA[0]], rightB = [-forwardB[1], forwardB[0]];
  const axes = [forwardA, rightA, forwardB, rightB];
  let smallest = Infinity, normalX = 0, normalY = 0;
  for (const [axisX, axisY] of axes) {
    const radiusA = a.length * .5 * Math.abs(axisX * forwardA[0] + axisY * forwardA[1])
      + a.width * .5 * Math.abs(axisX * rightA[0] + axisY * rightA[1]);
    const radiusB = b.length * .5 * Math.abs(axisX * forwardB[0] + axisY * forwardB[1])
      + b.width * .5 * Math.abs(axisX * rightB[0] + axisY * rightB[1]);
    const distance = deltaX * axisX + deltaY * axisY;
    const penetration = radiusA + radiusB - Math.abs(distance);
    if (penetration <= 0) return null;
    if (penetration < smallest) {
      smallest = penetration;
      const sign = distance > 0 || (distance === 0 && a.id < b.id) ? 1 : -1;
      normalX = axisX * sign;
      normalY = axisY * sign;
    }
  }
  return [smallest, normalX, normalY];
}

function candidatePairs(actors, ids) {
  const cells = new Map();
  for (const id of ids) {
    const vehicle = actors.get(id);
    const cosine = Math.abs(Math.cos(vehicle.heading)), sine = Math.abs(Math.sin(vehicle.heading));
    const extentX = vehicle.length * .5 * cosine + vehicle.width * .5 * sine;
    const extentY = vehicle.length * .5 * sine + vehicle.width * .5 * cosine;
    const minX = Math.floor((vehicle.x - extentX) / BROADPHASE_CELL_SIZE);
    const maxX = Math.floor((vehicle.x + extentX) / BROADPHASE_CELL_SIZE);
    const minY = Math.floor((vehicle.y - extentY) / BROADPHASE_CELL_SIZE);
    const maxY = Math.floor((vehicle.y + extentY) / BROADPHASE_CELL_SIZE);
    for (let x = minX; x <= maxX; x++) {
      for (let y = minY; y <= maxY; y++) {
        const key = `${x},${y}`;
        if (!cells.has(key)) cells.set(key, []);
        cells.get(key).push(id);
      }
    }
  }
  const pairs = new Set();
  for (const cellIds of cells.values()) {
    for (let index = 0; index < cellIds.length; index++) {
      for (let otherIndex = index + 1; otherIndex < cellIds.length; otherIndex++)
        pairs.add(`${cellIds[index]}\u0000${cellIds[otherIndex]}`);
    }
  }
  return [...pairs].sort().map(pair => pair.split("\u0000"));
}

function boundedShift(vehicle, x, y, closedWays = new Set(), canEnter = true) {
  const lane = vehicle.lane, road = lane?.road;
  if (lane?.curve) return [0, 0];
  if (!road) return [x, y];
  let dx = lane.end[0] - lane.start[0], dy = lane.end[1] - lane.start[1];
  const length = Math.hypot(dx, dy);
  dx /= length;
  dy /= length;
  const cosine = Math.cos(vehicle.heading) * dx + Math.sin(vehicle.heading) * dy;
  const sine = -Math.sin(vehicle.heading) * dx + Math.cos(vehicle.heading) * dy;
  const forward = (vehicle.length * Math.abs(cosine) + vehicle.width * Math.abs(sine)) / 2;
  const lateral = (vehicle.length * Math.abs(sine) + vehicle.width * Math.abs(cosine)) / 2;
  if (2 * forward > length || 2 * lateral > road.width) return [0, 0];
  const ox = vehicle.x - lane.start[0], oy = vehicle.y - lane.start[1];
  const progress = ox * dx + oy * dy, side = -ox * dy + oy * dx;
  const limit = (delta, position, low, high) =>
    Math.max(Math.min(0, low - position), Math.min(Math.max(0, high - position), delta));
  let low = forward, high = length - forward;
  const transition = lane.transition;
  if (transition) {
    const seam = transition.at;
    if (!vehicle.reserved) {
      if (progress + forward <= seam + 1e-8) high = Math.min(high, seam - forward);
      else if (progress - forward >= seam - 1e-8) low = Math.max(low, seam + forward);
      else low = high = progress;
    } else if (!canEnter) high = Math.min(high, Math.max(progress, seam - forward));
    if (closedWays.has(transition.way)) high = Math.min(high, Math.max(progress, seam - forward));
    if (closedWays.has(road.way) && progress - forward < seam) high = Math.min(high, progress);
    if (closedWays.has(road.way) && progress + forward > seam)
      low = Math.max(low, Math.min(progress, seam + forward));
  }
  const along = limit(x * dx + y * dy, progress, low, high);
  const across = limit(-x * dy + y * dx, side, lateral - road.width / 2, road.width / 2 - lateral);
  const shift = [along * dx - across * dy, along * dy + across * dx];
  return lane.corridor ? corridorShift(vehicle, ...shift) : shift;
}

function corridorAxes(vehicle) {
  const corridor = vehicle.lane.corridor;
  let dx = corridor.end[0] - corridor.start[0], dy = corridor.end[1] - corridor.start[1];
  const length = Math.hypot(dx, dy);
  dx /= length;
  dy /= length;
  const cosine = Math.cos(vehicle.heading) * dx + Math.sin(vehicle.heading) * dy;
  const sine = -Math.sin(vehicle.heading) * dx + Math.cos(vehicle.heading) * dy;
  const forward = (vehicle.length * Math.abs(cosine) + vehicle.width * Math.abs(sine)) / 2;
  const lateral = (vehicle.length * Math.abs(sine) + vehicle.width * Math.abs(cosine)) / 2;
  const ox = vehicle.x - corridor.start[0], oy = vehicle.y - corridor.start[1];
  return [dx, dy, ox * dx + oy * dy, -ox * dy + oy * dx, forward, length - forward,
    lateral - corridor.width / 2, corridor.width / 2 - lateral];
}

function corridorContains(vehicle) {
  const [, , progress, side, lowProgress, highProgress, lowSide, highSide] = corridorAxes(vehicle);
  return progress >= lowProgress && progress <= highProgress && side >= lowSide && side <= highSide;
}

function corridorShift(vehicle, x, y) {
  const [dx, dy, progress, side, lowProgress, highProgress, lowSide, highSide] = corridorAxes(vehicle);
  const corridor = vehicle.lane.corridor;
  const margin = 1e-10 * Math.max(1, Math.abs(vehicle.x), Math.abs(vehicle.y),
    ...corridor.start.map(Math.abs), ...corridor.end.map(Math.abs));
  let scale = 1;
  for (const [position, delta, low, high] of [
    [progress, x * dx + y * dy, lowProgress, highProgress],
    [side, -x * dy + y * dx, lowSide, highSide],
  ]) {
    if (low > high || position < low || position > high) return [0, 0];
    if (delta > 0) scale = Math.min(scale, Math.max(0, high - position - margin) / delta);
    else if (delta < 0) scale = Math.min(scale, Math.max(0, position - low - margin) / -delta);
  }
  return [x * scale, y * scale];
}

function sameCurveCorridors(first, second) {
  return Boolean(first?.curve && second?.curve
    && canonical(first.road) === canonical(second.road)
    && first.transition.edge_id === second.transition.edge_id
    && first.transition.way === second.transition.way
    && canonical(first.curve.corridors) === canonical(second.curve.corridors));
}

function connectedCurves(upstream, downstream) {
  return Boolean(upstream?.curve && downstream?.curve
    && upstream.transition.edge_id === downstream.road.edge_id
    && upstream.transition.way === downstream.road.way
    && upstream.road.edge_id !== downstream.transition.edge_id
    && upstream.road.offset === downstream.road.offset
    && canonical(upstream.curve.corridors[1]) === canonical(downstream.curve.corridors[0]));
}

function curveBounds(vehicle) {
  const corridors = vehicle.lane.curve.corridors;
  const points = corridors.flatMap(corridor => [corridor.start, corridor.end]);
  const margin = 1e-9 * Math.max(1, ...points.flat().map(Math.abs));
  const radius = Math.max(...corridors.map(corridor => corridor.width)) / 2 + margin;
  return [Math.min(...points.map(p => p[0])) - radius, Math.min(...points.map(p => p[1])) - radius,
    Math.max(...points.map(p => p[0])) + radius, Math.max(...points.map(p => p[1])) + radius];
}

function checkLanePair(first, second) {
  const a = first.lane, b = second.lane;
  if (sameCurveCorridors(a, b)) return;
  if (JSON.stringify([a.start, a.end]) === JSON.stringify([b.start, b.end])) {
    if ((a.transition || b.transition) && canonical(a) !== canonical(b))
      throw new SimulationError("Transition actors must share the same lane");
    return;
  }
  if (!a.curve && !b.curve) {
    if (a.corridor || b.corridor)
      throw new SimulationError("Incoming corridor paths are not independently disjoint");
    const bounds = vehicle => {
      // Disjoint swept-body bounds prove the straight paths cannot overlap.
      const lane = vehicle.lane;
      let dx = lane.end[0] - lane.start[0], dy = lane.end[1] - lane.start[1];
      const length = Math.hypot(dx, dy);
      dx /= length;
      dy /= length;
      const laneHeading = Math.atan2(dy, dx);
      const halfExtents = heading => {
        const cosine = Math.abs(Math.cos(heading)), sine = Math.abs(Math.sin(heading));
        return [(vehicle.length * cosine + vehicle.width * sine) / 2,
          (vehicle.length * sine + vehicle.width * cosine) / 2];
      };
      const current = halfExtents(vehicle.heading), aligned = halfExtents(laneHeading);
      const halfX = Math.max(current[0], aligned[0]), halfY = Math.max(current[1], aligned[1]);
      const margin = 1e-9 * Math.max(1, ...lane.start.map(Math.abs), ...lane.end.map(Math.abs));
      return [Math.min(lane.start[0], lane.end[0]) - halfX - margin,
        Math.min(lane.start[1], lane.end[1]) - halfY - margin,
        Math.max(lane.start[0], lane.end[0]) + halfX + margin,
        Math.max(lane.start[1], lane.end[1]) + halfY + margin];
    };
    const [aMinX, aMinY, aMaxX, aMaxY] = bounds(first);
    const [bMinX, bMinY, bMaxX, bMaxY] = bounds(second);
    if (!(aMaxX < bMinX || bMaxX < aMinX || aMaxY < bMinY || bMaxY < aMinY))
      throw new SimulationError("Straight lane paths are not independently disjoint");
    return;
  }
  if (!a.curve || !b.curve) {
    const [straight, curved] = !a.curve ? [first, second] : [second, first];
    const lane = straight.lane;
    if (!lane.road) throw new SimulationError("Mixed straight and curved lane paths are not independently disjoint");
    // Include the current pose as well as the entire road-bounded straight path.
    const points = [lane.start, lane.end, [straight.x, straight.y]];
    const margin = 1e-9 * Math.max(1, ...points.flat().map(Math.abs));
    const radius = (lane.road.width + Math.hypot(straight.length, straight.width)) / 2 + margin;
    const [x1, y1, x2, y2] = [Math.min(...points.map(p => p[0])) - radius,
      Math.min(...points.map(p => p[1])) - radius, Math.max(...points.map(p => p[0])) + radius,
      Math.max(...points.map(p => p[1])) + radius];
    const [u1, v1, u2, v2] = curveBounds(curved);
    if (!(x2 < u1 || u2 < x1 || y2 < v1 || v2 < y1))
      throw new SimulationError("Mixed straight and curved lane paths are not independently disjoint");
    return;
  }
  if (connectedCurves(a, b) || connectedCurves(b, a)) return;
  if ([a.road.edge_id, a.transition.edge_id].some(id => [b.road.edge_id, b.transition.edge_id].includes(id)))
    throw new SimulationError("Road corridors are not independently disjoint");
  const [x1, y1, x2, y2] = curveBounds(first), [u1, v1, u2, v2] = curveBounds(second);
  if (!(x2 < u1 || u2 < x1 || y2 < v1 || v2 < y1))
    throw new SimulationError("Road corridors are not independently disjoint");
}

export class TransportSimulation {
  constructor(actors = []) {
    actors ??= [];
    if (!Array.isArray(actors))
      throw new SimulationError("Actors must be a list");
    if (actors.length > TRANSPORT_MAX_ACTORS)
      throw new SimulationError(`Prototype actor limit exceeded: ${actors.length} > ${TRANSPORT_MAX_ACTORS}`);
    this.actors = new Map();
    for (const source of actors) {
      const vehicle = actor(source);
      if (this.actors.has(vehicle.id)) throw new SimulationError(`Duplicate actor id ${vehicle.id}`);
      const lane = vehicle.lane;
      if (lane?.curve) {
        const [x, y, heading] = curvePose(lane, vehicle.curve_progress);
        if (Math.abs(vehicle.x - x) > 1e-8 || Math.abs(vehicle.y - y) > 1e-8
          || Math.abs(vehicle.heading - heading) > 1e-8
          || (vehicle.curve_progress > 0 && vehicle.curve_progress < 1 && !vehicle.reserved)
          || (vehicle.curve_progress === 1 && !vehicle.reserved && !curveSeamClear(vehicle)))
          throw new SimulationError("Invalid curve actor pose");
        Object.assign(vehicle, { x, y, heading });
      } else if (lane?.transition) {
        let dx = lane.end[0] - lane.start[0], dy = lane.end[1] - lane.start[1];
        const distance = Math.hypot(dx, dy);
        dx /= distance;
        dy /= distance;
        const ox = vehicle.x - lane.start[0], oy = vehicle.y - lane.start[1];
        const progress = ox * dx + oy * dy, seam = lane.transition.at;
        const angle = vehicle.heading - Math.atan2(dy, dx);
        if (Math.abs(Math.sin(angle)) > 1e-8 || Math.cos(angle) < 0
          || Math.abs(-ox * dy + oy * dx) > (lane.road.width - vehicle.width) / 2 + 1e-8
          || progress < vehicle.length / 2 - 1e-8 || progress > distance - vehicle.length / 2 + 1e-8
          || (!vehicle.reserved && progress > seam - vehicle.length / 2 + 1e-8
            && progress < seam + vehicle.length / 2 - 1e-8))
          throw new SimulationError("Invalid transition actor pose");
      }
      if (lane?.corridor && !corridorContains(vehicle))
        throw new SimulationError("Actor does not fit incoming corridor");
      this.actors.set(vehicle.id, vehicle);
    }
    const lanes = [...this.actors.values()].filter(vehicle => vehicle.lane);
    for (let i = 0; i < lanes.length; i++) {
      for (let j = i + 1; j < lanes.length; j++) {
        checkLanePair(lanes[i], lanes[j]);
        if (lanes[i].reserved && lanes[j].reserved && (canonical(lanes[i].lane) === canonical(lanes[j].lane)
          || sameCurveCorridors(lanes[i].lane, lanes[j].lane)))
          throw new SimulationError("Transition reservation already held");
      }
    }
    this.tick = 0;
    this.lastSeq = 0;
    this.paused = false;
    this.events = [];
    this.history = new Map();
    this.pendingBirth = null;
    this.playerRoad = null;
  }

  static fromSnapshot(snapshot) {
    if (![12, 13, 14, 15, 16, 17, 18, 19, 20, TRANSPORT_SIMULATION_VERSION].includes(snapshot.version))
      throw new SimulationError("Simulation snapshot version mismatch");
    if (snapshot.actors.some(source => source.kind === "motorcycle" && !("motorcycle_lifecycle" in source)))
      throw new SimulationError("Motorcycle snapshot missing lifecycle");
    const actors = snapshot.actors.map(source => ({
      ...source,
      speed: Math.hypot(source.vx, source.vy),
    }));
    const simulation = new TransportSimulation(actors);
    for (const source of snapshot.actors) {
      const vehicle = simulation.actors.get(source.id);
      vehicle.vx = source.vx;
      vehicle.vy = source.vy;
    }
    simulation.tick = snapshot.tick;
    simulation.lastSeq = snapshot.seq;
    simulation.paused = snapshot.paused;
    simulation.events = (snapshot.events ?? []).map(event => ({ ...event, actors: [...event.actors] }));
    if ("player_road" in snapshot) {
      const road = snapshot.player_road;
      if (![14, 15, 16, 17, 18, 19, 20, TRANSPORT_SIMULATION_VERSION].includes(snapshot.version) || !road || typeof road !== "object"
        || Array.isArray(road) || Object.keys(road).sort().join(",") !== "deck,edge_id,tick"
        || road.deck !== null || !Number.isSafeInteger(road.tick) || road.tick !== simulation.tick)
        throw new SimulationError("Invalid player road observation");
      simulation.playerRoad = playerRoad(road.edge_id, simulation.tick);
    }
    if ("pending_birth" in snapshot) {
      const pending = snapshot.pending_birth;
      if (!pending || typeof pending !== "object" || Array.isArray(pending)
        || !["actor,player_id,tick", "actor,external,player_id,tick"].includes(Object.keys(pending).sort().join(","))
        || ("external" in pending && pending.external !== true))
        throw new SimulationError("Invalid pending birth");
      const source = pending.actor;
      if (!source || typeof source !== "object" || Array.isArray(source))
        throw new SimulationError("Invalid pending birth actor");
      const fields = ["id", "kind", "length", "width", "mass", "lane"];
      const data = Object.fromEntries(fields.filter(key => key in source).map(key => [key, source[key]]));
      const birth = simulation.prepareBirth({ actor: data, player_id: pending.player_id }, pending.external === true);
      if (!Number.isSafeInteger(pending.tick) || pending.tick !== simulation.tick + 1)
        throw new SimulationError("Invalid pending birth tick");
      for (const field of ["x", "y", "heading", "vx", "vy", "speed"]) {
        if (Math.abs(finite(source[field], "Pending birth actor") - birth.actor[field]) > 1e-8)
          throw new SimulationError("Invalid pending birth pose");
      }
      simulation.pendingBirth = { ...birth, tick: pending.tick };
      if (pending.external === true) simulation.pendingBirth.external = true;
    }
    return simulation;
  }

  snapshot() {
    const result = {
      version: TRANSPORT_SIMULATION_VERSION,
      tick: this.tick,
      seq: this.lastSeq,
      paused: this.paused,
      actors: [...this.actors.keys()].sort().map(id => snapshotActor(this.actors.get(id))),
      events: this.events.map(event => ({ ...event, actors: [...event.actors] })),
    };
    if (this.pendingBirth !== null) result.pending_birth = structuredClone(this.pendingBirth);
    if (this.playerRoad !== null) result.player_road = { ...this.playerRoad };
    return result;
  }

  prepareBirth(source, external = false) {
    if (!source || typeof source !== "object" || Array.isArray(source)
      || Object.keys(source).sort().join(",") !== "actor,player_id")
      throw new SimulationError("Birth must contain actor and player_id");
    const playerId = source.player_id;
    if (external && (playerId !== "__player__" || this.actors.has(playerId)))
      throw new SimulationError("Birth requires an external player");
    if (!external && (typeof playerId !== "string" || !this.actors.has(playerId) || this.actors.get(playerId).lane))
      throw new SimulationError("Birth requires an existing player actor");
    const data = source.actor;
    const allowed = new Set(["id", "kind", "length", "width", "mass", "lane"]);
    if (!data || typeof data !== "object" || Array.isArray(data)
      || Object.keys(data).some(key => !allowed.has(key)))
      throw new SimulationError("Birth actor has invalid fields");
    if ("kind" in data && typeof data.kind !== "string")
      throw new SimulationError("Actor kind must be a string");
    const candidate = actor({ ...data, x: 0, y: 0 });
    if (this.actors.has(candidate.id) || (external && candidate.id === playerId))
      throw new SimulationError("Birth actor id is already in use");
    if (!candidate.lane) throw new SimulationError("Birth actor requires a lane");
    const lane = candidate.lane;
    let dx = lane.end[0] - lane.start[0], dy = lane.end[1] - lane.start[1];
    const length = Math.hypot(dx, dy);
    if (candidate.length > length) throw new SimulationError("Birth actor does not fit the lane");
    dx /= length;
    dy /= length;
    candidate.x = lane.start[0] + dx * candidate.length / 2;
    candidate.y = lane.start[1] + dy * candidate.length / 2;
    candidate.heading = Math.atan2(dy, dx);
    if (lane.curve) [candidate.x, candidate.y, candidate.heading] = curvePose(lane, 0);
    if (lane.corridor && !corridorContains(candidate))
      throw new SimulationError("Birth does not fit incoming corridor");
    for (const existing of this.actors.values()) {
      if (existing.lane) checkLanePair(existing, candidate);
    }
    return { actor: snapshotActor(candidate), player_id: playerId };
  }

  scheduleExternalBirth(source) {
    if (this.paused) throw new SimulationError("Cannot schedule a birth while paused");
    if (this.pendingBirth !== null) throw new SimulationError("A birth is already pending");
    const birth = this.prepareBirth({ actor: source, player_id: "__player__" }, true);
    this.pendingBirth = { ...birth, tick: this.tick + 1, external: true };
  }

  admitBirth(stationaryIds, closedWays) {
    const pending = this.pendingBirth;
    if (pending === null) return [];
    if (pending.external && !stationaryIds.has(pending.player_id))
      throw new SimulationError("External player pose required for admission");
    this.pendingBirth = null;
    const candidate = actor(pending.actor);
    const player = this.actors.get(pending.player_id);
    let outcome = "admitted";
    if (this.actors.size - stationaryIds.size >= TRANSPORT_MAX_ACTORS) outcome = "capacity";
    else if (!player || this.actors.has(candidate.id)) outcome = "unavailable";
    else if (closedWays.has(candidate.lane.road?.way)
      || closedWays.has(candidate.lane.transition?.way)) outcome = "closure";
    else {
      const radius = Math.hypot(candidate.length, candidate.width) / 2;
      for (const other of this.actors.values()) {
        const otherRadius = Math.hypot(other.length, other.width) / 2;
        const clearance = radius + otherRadius + ADMISSION_MARGIN
          + (other.id === pending.player_id ? ADMISSION_VISIBILITY : 0);
        if (Math.hypot(candidate.x - other.x, candidate.y - other.y) <= clearance) {
          outcome = "safety";
          break;
        }
      }
    }
    if (outcome === "admitted") this.actors.set(candidate.id, candidate);
    return [{ type: "admission", actors: [candidate.id], outcome }];
  }

  refreshRoadBlocks() {
    const ids = [...this.actors.keys()].sort();
    if (!ids.some(id => this.actors.get(id).lane?.road)) return;
    const currentPairs = candidatePairs(this.actors, ids).filter(([first, second]) =>
      (this.actors.get(first).lane?.road || this.actors.get(second).lane?.road)
      && overlap(this.actors.get(first), this.actors.get(second)));
    const pairKeys = new Set(currentPairs.map(pair => pair.join("\u0000")));
    for (const id of ids) {
      for (const otherId of this.actors.get(id).blocked_by ?? []) {
        if (!this.actors.has(otherId)) pairKeys.add([id, otherId].sort().join("\u0000"));
      }
    }
    const pairs = [...pairKeys].sort().map(pair => pair.split("\u0000"));
    const blocked = new Set(pairs.flat());
    for (const id of ids) {
      const vehicle = this.actors.get(id);
      if (vehicle.lane?.road) {
        if (blocked.has(id)) {
          vehicle.blocked = true;
          vehicle.blocked_by = pairs.filter(pair => pair.includes(id))
            .map(([first, second]) => first === id ? second : first).sort();
          vehicle.vx = vehicle.vy = 0;
        } else {
          delete vehicle.blocked;
          delete vehicle.blocked_by;
        }
      }
    }
    this.events = this.events.filter(event => event.type !== "blocked");
    this.events.push(...pairs.map(actors => ({ type: "blocked", actors, reason: "unresolved_contact" })));
  }

  refreshExternalBlocks(source) {
    const road = source.id === "__player__" && "road_edge" in source && !this.paused
      ? playerRoad(source.road_edge, this.tick) : null;
    if (![...this.actors.values()].some(vehicle => vehicle.lane?.road)) {
      if (road !== null) this.playerRoad = road;
      return;
    }
    const external = actor(source);
    if (this.actors.has(external.id)) throw new SimulationError("External actor id is already in use");
    this.actors.set(external.id, external);
    try {
      this.refreshRoadBlocks();
    } finally {
      this.actors.delete(external.id);
    }
    if (road !== null) this.playerRoad = road;
  }

  stepCurve(vehicle, ids, stationaryIds, closedWays, step) {
    const lane = vehicle.lane, curve = lane.curve, progress = vehicle.curve_progress;
    if (progress === 1) {
      vehicle.vx = vehicle.vy = 0;
      if (vehicle.reserved && this.actors.has(vehicle.reservation_observer)
        && !closedWays.has(lane.road.way) && !closedWays.has(lane.transition.way)
        && curveSeamClear(vehicle)) {
        delete vehicle.reserved;
        delete vehicle.reservation_observer;
      }
      return;
    }
    const observer = vehicle.reservation_observer;
    const observers = ids.filter(id => !this.actors.get(id).lane).sort();
    // shortcut: reserve the whole curve apart from stopped endpoints; upgrade for moving queues.
    const points = [lane.start, curve.control, lane.end];
    const radius = Math.hypot(vehicle.length, vehicle.width) / 2;
    let clear = true;
    for (const id of ids) {
      if (id === vehicle.id) continue;
      const other = this.actors.get(id);
      const margin = radius + Math.hypot(other.length, other.width) / 2 + MAX_SPEED * TRANSPORT_TICK_SECONDS;
      if (!other.blocked && connectedCurves(other.lane, lane)
        && Math.hypot(vehicle.x - other.x, vehicle.y - other.y) > margin + 2 * MAX_SPEED * step) continue;
      if ((other.lane && canonical(other.lane) === canonical(lane) || sameCurveCorridors(other.lane, lane))
        && !other.reserved && !other.blocked
        && (other.curve_progress === 0 || other.curve_progress === 1)
        && Math.hypot(vehicle.x - other.x, vehicle.y - other.y) > margin + MAX_SPEED * step) continue;
      if (other.x >= Math.min(...points.map(point => point[0])) - margin
        && other.x <= Math.max(...points.map(point => point[0])) + margin
        && other.y >= Math.min(...points.map(point => point[1])) - margin
        && other.y <= Math.max(...points.map(point => point[1])) + margin) {
        clear = false;
        break;
      }
    }
    if (closedWays.has(lane.road.way) || closedWays.has(lane.transition.way)
      || !clear || (observer && !this.actors.has(observer))) {
      vehicle.vx = vehicle.vy = 0;
      return;
    }
    if (!vehicle.reserved) {
      if (!observers.length || [...this.actors.values()].some(other => other.reserved
        && (canonical(other.lane) === canonical(lane) || sameCurveCorridors(other.lane, lane)))) {
        vehicle.vx = vehicle.vy = 0;
        return;
      }
      vehicle.reserved = true;
      vehicle.reservation_observer = stationaryIds.size ? [...stationaryIds].sort()[0] : observers[0];
    }
    let derivative = Math.hypot(...curveDerivative(lane, progress));
    if (derivative === 0)
      derivative = Math.max(Math.hypot(...curveDerivative(lane, 0)), Math.hypot(...curveDerivative(lane, 1)));
    if (!Number.isFinite(derivative) || derivative <= 0) {
      vehicle.vx = vehicle.vy = 0;
      return;
    }
    const speed = Math.min(lane.speed, Math.hypot(vehicle.vx, vehicle.vy) + ACCELERATION * step);
    // Bound this step locally; a whole-curve bound repeatedly drains speed on uneven curves.
    const candidate = Math.min(1, progress + speed * step / derivative);
    derivative = Math.max(derivative, Math.hypot(...curveDerivative(lane, candidate)));
    const next = Math.min(1, progress + speed * step / derivative);
    const x = vehicle.x, y = vehicle.y;
    [vehicle.x, vehicle.y, vehicle.heading] = curvePose(lane, next);
    vehicle.vx = (vehicle.x - x) / step;
    vehicle.vy = (vehicle.y - y) / step;
    vehicle.curve_progress = next;
    if (next === 1 && curveSeamClear(vehicle)) {
      delete vehicle.reserved;
      delete vehicle.reservation_observer;
    }
  }

  stepOnce(input, stationaryIds = new Set(), closedWays = new Set(), clearMotorcycles = new Set()) {
    const step = TRANSPORT_TICK_SECONDS / SUBSTEPS;
    const contacts = new Set();
    const motorcycleImpacts = new Map();
    Object.values(input).forEach(controls);
    const admissions = this.admitBirth(stationaryIds, closedWays);
    const ids = [...this.actors.keys()].sort();
    const actorControls = Object.fromEntries(ids.map(id => [id, controls(input[id])]));
    for (let substep = 0; substep < SUBSTEPS; substep++) {
      const entryAllowed = new Map();
      for (const id of ids) {
        const vehicle = this.actors.get(id);
        if (vehicle.lane || stationaryIds.has(id)) continue;
        if ((vehicle.motorcycle_lifecycle?.phase ?? "riding") !== "riding" || motorcycleImpacts.has(id)) {
          vehicle.vx = vehicle.vy = 0;
          continue;
        }
        const [throttle, steer] = actorControls[id];
        const speed = Math.hypot(vehicle.vx, vehicle.vy);
        const turn = steer * TURN_RATE * step * Math.min(1, speed / 4);
        vehicle.heading += turn;
        const cosine = Math.cos(turn), sine = Math.sin(turn);
        let vx = vehicle.vx * cosine - vehicle.vy * sine;
        let vy = vehicle.vx * sine + vehicle.vy * cosine;
        vx += throttle * ACCELERATION * Math.cos(vehicle.heading) * step;
        vy += throttle * ACCELERATION * Math.sin(vehicle.heading) * step;
        const nextSpeed = Math.hypot(vx, vy);
        if (nextSpeed > MAX_SPEED) {
          vx = vx * MAX_SPEED / nextSpeed;
          vy = vy * MAX_SPEED / nextSpeed;
        }
        vehicle.vx = vx;
        vehicle.vy = vy;
        vehicle.x += vx * step;
        vehicle.y += vy * step;
      }
      const laneIds = ids.filter(id => this.actors.get(id).lane && !stationaryIds.has(id));
      if (laneIds.length) {
        laneIds.sort((a, b) => {
          const first = this.actors.get(a), second = this.actors.get(b);
          const firstLane = first.lane, secondLane = second.lane;
          for (const index of [0, 1]) {
            const firstStart = firstLane.start[index], secondStart = secondLane.start[index];
            if (firstStart !== secondStart) return firstStart - secondStart;
          }
          for (const index of [0, 1]) {
            const firstEnd = firstLane.end[index], secondEnd = secondLane.end[index];
            if (firstEnd !== secondEnd) return firstEnd - secondEnd;
          }
          const progress = vehicle => {
            if (vehicle.lane.curve) return vehicle.curve_progress;
            const dx = vehicle.lane.end[0] - vehicle.lane.start[0];
            const dy = vehicle.lane.end[1] - vehicle.lane.start[1];
            const length = Math.hypot(dx, dy);
            return ((vehicle.x - vehicle.lane.start[0]) * dx
              + (vehicle.y - vehicle.lane.start[1]) * dy) / length;
          };
          return progress(second) - progress(first) || (a < b ? -1 : a > b ? 1 : 0);
        });
        for (const id of laneIds) {
          const vehicle = this.actors.get(id);
          const lane = vehicle.lane;
          let dx = lane.end[0] - lane.start[0], dy = lane.end[1] - lane.start[1];
          const length = Math.hypot(dx, dy);
          dx /= length;
          dy /= length;
          const position = (vehicle.x - lane.start[0]) * dx + (vehicle.y - lane.start[1]) * dy;
          if ((vehicle.motorcycle_lifecycle?.phase ?? "riding") !== "riding" || motorcycleImpacts.has(id)) {
            vehicle.vx = vehicle.vy = 0;
            continue;
          }
          const road = vehicle.lane.road;
          if (vehicle.blocked) {
            if (vehicle.blocked_by.some(otherId => !this.actors.has(otherId))
              || ids.some(otherId => otherId !== id && overlap(vehicle, this.actors.get(otherId)))) {
              vehicle.vx = vehicle.vy = 0;
              continue;
            }
            delete vehicle.blocked;
            delete vehicle.blocked_by;
          }
          if (vehicle.lane.curve) {
            this.stepCurve(vehicle, ids, stationaryIds, closedWays, step);
            continue;
          }
          const lateral = Math.abs(-(vehicle.x - lane.start[0]) * dy + (vehicle.y - lane.start[1]) * dx);
          const transition = vehicle.lane.transition;
          const seam = transition?.at;
          if (vehicle.reservation_observer && !this.actors.has(vehicle.reservation_observer)) {
            vehicle.vx = vehicle.vy = 0;
            entryAllowed.set(id, false);
            continue;
          }
          if (transition && vehicle.reserved && position - vehicle.length / 2 >= seam) {
            delete vehicle.reserved;
            delete vehicle.reservation_observer;
          }
          let receivingClear = true;
          if (transition && vehicle.lane.corridor) {
            entryAllowed.set(id, false);
          } else if (transition && position - vehicle.length / 2 < seam) {
            const observers = ids.filter(otherId => !this.actors.get(otherId).lane);
            for (const otherId of ids) {
              if (otherId === id) continue;
              const other = this.actors.get(otherId);
              const ox = other.x - lane.start[0], oy = other.y - lane.start[1];
              const otherProgress = ox * dx + oy * dy;
              const cosine = Math.cos(other.heading) * dx + Math.sin(other.heading) * dy;
              const sine = -Math.sin(other.heading) * dx + Math.cos(other.heading) * dy;
              const forward = (other.length * Math.abs(cosine) + other.width * Math.abs(sine)) / 2;
              const across = (other.length * Math.abs(sine) + other.width * Math.abs(cosine)) / 2;
              const margin = MAX_SPEED * TRANSPORT_TICK_SECONDS;
              if (Math.abs(-ox * dy + oy * dx) <= vehicle.width / 2 + across + margin
                && otherProgress + forward >= seam - margin
                && otherProgress - forward <= seam + vehicle.length + LANE_GAP + margin) {
                receivingClear = false;
                break;
              }
            }
            if (!vehicle.reserved && position + vehicle.length / 2 <= seam + 1e-8
              && seam - position - vehicle.length / 2 <= LANE_GAP + vehicle.lane.speed ** 2 / (2 * LANE_BRAKING)
              && receivingClear && !closedWays.has(road.way) && !closedWays.has(transition.way)
              && observers.length
              && ![...this.actors.values()].some(other => other.reserved
                && canonical(other.lane) === canonical(vehicle.lane))) {
              vehicle.reserved = true;
              vehicle.reservation_observer = stationaryIds.size ? [...stationaryIds].sort()[0] : observers[0];
            }
            entryAllowed.set(id, Boolean(vehicle.reserved && receivingClear && !closedWays.has(transition.way)));
          }
          const closedHere = road && closedWays.has(road.way) && (!transition || position - vehicle.length / 2 < seam)
            || Boolean(transition && closedWays.has(transition.way) && position + vehicle.length / 2 > seam);
          if (road && (closedHere || lateral > (road.width - vehicle.width) / 2)) {
            vehicle.vx = vehicle.vy = 0;
            continue;
          }
          let available = length - position - vehicle.length / 2;
          if (transition && position - vehicle.length / 2 < seam && !entryAllowed.get(id))
            available = Math.min(available, seam - position - vehicle.length / 2);
          if (transition && vehicle.reserved && entryAllowed.get(id) === false) available = 0;
          for (const otherId of ids) {
            if (otherId === id) continue;
            const other = this.actors.get(otherId);
            const ox = other.x - vehicle.x, oy = other.y - vehicle.y;
            const ahead = ox * dx + oy * dy;
            if (ahead <= 0) continue;
            const cosine = Math.cos(other.heading) * dx + Math.sin(other.heading) * dy;
            const sine = -Math.sin(other.heading) * dx + Math.cos(other.heading) * dy;
            const forwardExtent = (other.length * Math.abs(cosine) + other.width * Math.abs(sine)) / 2;
            const lateralExtent = (other.length * Math.abs(sine) + other.width * Math.abs(cosine)) / 2;
            if (Math.abs(-ox * dy + oy * dx) < vehicle.width / 2 + lateralExtent)
              available = Math.min(available, ahead - vehicle.length / 2 - forwardExtent - LANE_GAP);
          }
          available = Math.max(0, available);
          let speed = Math.max(0, vehicle.vx * dx + vehicle.vy * dy);
          const target = Math.min(vehicle.lane.speed, Math.sqrt(2 * LANE_BRAKING * available));
          speed = speed > target ? Math.max(target, speed - LANE_BRAKING * step)
            : Math.min(target, speed + ACCELERATION * step);
          // Emergency clamp avoids crossing an obstruction but is not physical braking.
          const distance = Math.min(speed * step, available);
          speed = distance / step;
          let moveX = distance * dx, moveY = distance * dy;
          if (vehicle.lane.corridor) {
            [moveX, moveY] = boundedShift(vehicle, moveX, moveY, closedWays, false);
            vehicle.vx = moveX / step;
            vehicle.vy = moveY / step;
          } else {
            vehicle.heading = Math.atan2(dy, dx);
            vehicle.vx = speed * dx;
            vehicle.vy = speed * dy;
          }
          vehicle.x += moveX;
          vehicle.y += moveY;
        }
      }
      for (let pass = 0; pass < 2; pass++) {
        for (const [firstId, secondId] of candidatePairs(this.actors, ids)) {
          const first = this.actors.get(firstId), second = this.actors.get(secondId);
          const collision = overlap(first, second);
          if (!collision) continue;
          const [penetration, nx, ny] = collision;
          contacts.add(`${firstId}\u0000${secondId}`);
          const inverseFirst = 1 / first.mass, inverseSecond = 1 / second.mass;
          const inverseTotal = inverseFirst + inverseSecond;
          const correction = (penetration + CONTACT_SLOP) / inverseTotal;
          if (!first.lane?.road && !second.lane?.road) {
            first.x -= nx * correction * inverseFirst;
            first.y -= ny * correction * inverseFirst;
            second.x += nx * correction * inverseSecond;
            second.y += ny * correction * inverseSecond;
          } else {
            const [firstX, firstY] = boundedShift(first, -nx * correction * inverseFirst, -ny * correction * inverseFirst, closedWays, entryAllowed.get(firstId) ?? false);
            const [secondX, secondY] = boundedShift(second, nx * correction * inverseSecond, ny * correction * inverseSecond, closedWays, entryAllowed.get(secondId) ?? false);
            first.x += firstX;
            first.y += firstY;
            second.x += secondX;
            second.y += secondY;
            let remaining = penetration + CONTACT_SLOP + firstX * nx + firstY * ny - secondX * nx - secondY * ny;
            for (const [vehicle, sign] of [[first, -1], [second, 1]]) {
              if (remaining <= 1e-12) break;
              const [shiftX, shiftY] = boundedShift(vehicle, sign * nx * remaining, sign * ny * remaining, closedWays, entryAllowed.get(vehicle.id) ?? false);
              vehicle.x += shiftX;
              vehicle.y += shiftY;
              remaining -= sign * (shiftX * nx + shiftY * ny);
            }
          }
          const relative = (second.vx - first.vx) * nx + (second.vy - first.vy) * ny;
          if (relative < 0) {
            const impact = -relative;
            if (impact >= FALL_IMPACT_SPEED) {
              for (const vehicle of [first, second]) {
                if (vehicle.kind === "motorcycle")
                  motorcycleImpacts.set(vehicle.id, Math.max(impact, motorcycleImpacts.get(vehicle.id) ?? 0));
              }
            }
            const impulse = -(1 + RESTITUTION) * relative / inverseTotal;
            first.vx -= impulse * inverseFirst * nx;
            first.vy -= impulse * inverseFirst * ny;
            second.vx += impulse * inverseSecond * nx;
            second.vy += impulse * inverseSecond * ny;
          }
        }
      }
    }
    for (const id of ids) {
      const vehicle = this.actors.get(id), lifecycle = vehicle.motorcycle_lifecycle;
      if (!lifecycle || stationaryIds.has(id)) continue;
      const clear = clearMotorcycles.has(id) && this.actors.has("__player__") && [...this.actors.values()].every(other =>
        other.id === id || Math.hypot(other.x - vehicle.x, other.y - vehicle.y)
        > Math.hypot(vehicle.length, vehicle.width) / 2 + Math.hypot(other.length, other.width) / 2
          + 2 + MAX_SPEED * TRANSPORT_TICK_SECONDS);
      vehicle.motorcycle_lifecycle = stepMotorcycleLifecycle(lifecycle,
        { impact_speed: motorcycleImpacts.get(id) ?? null, clear });
      if (lifecycle.phase !== "riding" || motorcycleImpacts.has(id)) vehicle.vx = vehicle.vy = 0;
    }
    this.tick++;
    this.playerRoad = null;
    this.events = admissions.concat([...contacts].sort().map(pair => ({
      type: "contact", actors: pair.split("\u0000"),
    })));
    this.refreshRoadBlocks();
  }

  // Clearance IDs must come from fresh, trusted whole-world checks.
  stepExternalActor(source, input = {}, closedWays = [], clearMotorcycles = []) {
    const external = actor(source);
    const road = external.id === "__player__" ? playerRoad(source.road_edge ?? null, this.tick + 1) : null;
    if (this.actors.has(external.id)) throw new SimulationError("External actor id is already in use");
    if (this.actors.size > TRANSPORT_MAX_ACTORS)
      throw new SimulationError(`Prototype actor limit exceeded: ${this.actors.size} > ${TRANSPORT_MAX_ACTORS}`);
    if (!Array.isArray(closedWays) || closedWays.some(way => !Number.isSafeInteger(way) || way < 1))
      throw new SimulationError("Closed ways must be a list of positive integer ids");
    if (!Array.isArray(clearMotorcycles) || clearMotorcycles.some(id =>
      typeof id !== "string" || this.actors.get(id)?.kind !== "motorcycle"))
      throw new SimulationError("Clearance requires known motorcycle ids");
    if (this.paused) return snapshotActor(external);
    const startX = external.x, startY = external.y;
    this.actors.set(external.id, external);
    try {
      this.stepOnce(input, new Set([external.id]), new Set(closedWays), new Set(clearMotorcycles));
      const dx = external.x - startX, dy = external.y - startY;
      const correction = Math.hypot(dx, dy);
      if (correction > MAX_PLAYER_CORRECTION) {
        external.x = startX + dx * MAX_PLAYER_CORRECTION / correction;
        external.y = startY + dy * MAX_PLAYER_CORRECTION / correction;
      }
      this.refreshRoadBlocks();
      this.playerRoad = road;
      return snapshotActor(external);
    } finally {
      this.actors.delete(external.id);
    }
  }

  execute(command) {
    if (!command || typeof command !== "object" || Array.isArray(command))
      throw new SimulationError("Command must be an object");
    const { seq } = command;
    if (!Number.isSafeInteger(seq) || seq < 1)
      throw new SimulationError("Command sequence must be a positive integer");
    const signature = canonical(command);
    if (seq <= this.lastSeq) {
      const cached = this.history.get(seq);
      if (!cached) throw new SimulationError("Command is older than the replay window");
      if (cached.signature !== signature)
        throw new SimulationError("Command sequence was reused with different content");
      return structuredClone(cached.result);
    }
    if (seq !== this.lastSeq + 1)
      throw new SimulationError(`Expected command sequence ${this.lastSeq + 1}, got ${seq}`);
    const ticks = command.ticks;
    if (!Array.isArray(ticks) || ticks.length > TRANSPORT_MAX_TICKS_PER_COMMAND)
      throw new SimulationError(`Command ticks must be a list of at most ${TRANSPORT_MAX_TICKS_PER_COMMAND} entries`);
    for (const input of ticks) {
      if (!input || typeof input !== "object" || Array.isArray(input))
        throw new SimulationError("Each tick must contain an actor-controls object");
      if (Object.keys(input).some(id => !this.actors.has(id)))
        throw new SimulationError("Tick references an unknown actor");
      for (const [id, value] of Object.entries(input)) {
        if (this.actors.get(id).lane) throw new SimulationError("Lane actors cannot receive controls");
        controls(value);
      }
    }
    if (command.paused !== undefined && typeof command.paused !== "boolean")
      throw new SimulationError("Paused state must be boolean");
    if (this.pendingBirth?.external && ticks.length && !(command.paused ?? this.paused))
      throw new SimulationError("External player pose required for admission");
    let birth = null;
    if ("birth" in command) {
      if (command.paused ?? this.paused) throw new SimulationError("Cannot schedule a birth while paused");
      if (this.pendingBirth !== null) throw new SimulationError("A birth is already pending");
      birth = this.prepareBirth(command.birth);
    }
    const startTick = this.tick;
    if (command.paused !== undefined) this.paused = command.paused;
    const admissions = [];
    if (this.paused) this.events = [];
    else for (const input of ticks) {
      this.stepOnce(input);
      admissions.push(...this.events.filter(event => event.type === "admission"));
    }
    if (birth !== null) this.pendingBirth = { ...birth, tick: this.tick + 1 };
    this.lastSeq = seq;
    const result = {
      ...this.snapshot(),
      ack: { seq, tick_start: startTick, tick_end: this.tick },
    };
    if (admissions.length) result.admissions = structuredClone(admissions);
    this.history.set(seq, { signature, result: structuredClone(result) });
    if (this.history.size > REPLAY_WINDOW) this.history.delete(this.history.keys().next().value);
    return result;
  }
}