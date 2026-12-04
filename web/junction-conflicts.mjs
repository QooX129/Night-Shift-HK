/**
 * Standalone junction reservation prototype; intentionally not wired to live traffic.
 * Paths, conservative swept-disk radii, actor dimensions, deck attestations,
 * receiving-space state and authoritative occupancy are inputs; this module does not certify them.
 * Reservations never expire by time.
 */

const compareText = (a, b) => {
  const left = Array.from(a, character => character.codePointAt(0));
  const right = Array.from(b, character => character.codePointAt(0));
  for (let i = 0; i < Math.min(left.length, right.length); i++) {
    if (left[i] !== right[i]) return left[i] - right[i];
  }
  return left.length - right.length;
};

const finiteNumber = (value, label) => {
  if (typeof value !== "number" || !Number.isFinite(value) || Math.abs(value) > 1e9) {
    throw new TypeError(`${label} must be a finite number in bounds`);
  }
  return value;
};

const tickValue = (value, label) => {
  if (!Number.isSafeInteger(value) || value < 0) {
    throw new TypeError(`${label} must be a nonnegative safe integer`);
  }
  return value;
};

const parsePath = (value, label) => {
  if (!Array.isArray(value) || value.length < 2) {
    throw new TypeError(`${label} requires at least two points`);
  }
  const points = value.map(point => {
    if (!Array.isArray(point) || point.length !== 2) {
      throw new TypeError(`${label} contains an invalid point`);
    }
    return [
      finiteNumber(point[0], `${label} x`),
      finiteNumber(point[1], `${label} y`),
    ];
  });
  if (points.some((point, index) => index > 0
      && Math.hypot(point[0] - points[index - 1][0], point[1] - points[index - 1][1]) < 1e-6)) {
    throw new TypeError(`${label} contains a zero-length or unresolvable segment`);
  }
  return points;
};

const parseBody = (value, label) => {
  if (!value || typeof value !== "object" || Array.isArray(value)
    || Object.keys(value).sort().join(",") !== "length,width")
    throw new TypeError(`${label} requires body dimensions`);
  const length = finiteNumber(value.length, `${label} body length`);
  const width = finiteNumber(value.width, `${label} body width`);
  if (length <= 0 || width <= 0 || !Number.isFinite(Math.hypot(length, width)))
    throw new TypeError(`${label} has invalid body dimensions`);
  return { length, width };
};

export function quadraticSweepRadius(start, control, end, body) {
  [start, end] = parsePath([start, end], "curve chord");
  if (!Array.isArray(control) || control.length !== 2)
    throw new TypeError("curve control requires two coordinates");
  control = control.map(value => finiteNumber(value, "curve control coordinate"));
  body = parseBody(body, "curve");
  const midpoint = start.map((value, i) => (value + end[i]) / 2);
  const margin = 1e-9 * Math.max(1, ...start.map(Math.abs), ...control.map(Math.abs), ...end.map(Math.abs));
  const radius = Math.hypot(body.length, body.width) / 2
    + Math.hypot(control[0] - midpoint[0], control[1] - midpoint[1]) / 2 + margin;
  return finiteNumber(radius, "curve sweep radius");
}

const cross = (a, b, c) =>
  (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);

const distance = (a, b) => Math.hypot(b[0] - a[0], b[1] - a[1]);

const orientation = (a, b, c) => {
  const value = cross(a, b, c);
  const scale = Math.max(1, distance(a, b) * distance(a, c));
  if (Math.abs(value) <= 1e-12 * scale) return 0;
  return value > 0 ? 1 : -1;
};

const onSegment = (point, a, b) => {
  const epsilon = 1e-12 * Math.max(1, ...point.map(Math.abs), ...a.map(Math.abs),
    ...b.map(Math.abs));
  return point[0] >= Math.min(a[0], b[0]) - epsilon
    && point[0] <= Math.max(a[0], b[0]) + epsilon
    && point[1] >= Math.min(a[1], b[1]) - epsilon
    && point[1] <= Math.max(a[1], b[1]) + epsilon;
};

const segmentsIntersect = (a, b, c, d) => {
  const abC = orientation(a, b, c), abD = orientation(a, b, d);
  const cdA = orientation(c, d, a), cdB = orientation(c, d, b);
  if (abC * abD < 0 && cdA * cdB < 0) return true;
  return (abC === 0 && onSegment(c, a, b))
    || (abD === 0 && onSegment(d, a, b))
    || (cdA === 0 && onSegment(a, c, d))
    || (cdB === 0 && onSegment(b, c, d));
};

const pointSegmentDistance = (point, a, b) => {
  const dx = b[0] - a[0], dy = b[1] - a[1];
  const lengthSquared = dx * dx + dy * dy;
  const fraction = Math.max(0, Math.min(1,
    ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / lengthSquared));
  return distance(point, [a[0] + fraction * dx, a[1] + fraction * dy]);
};

const pathDistance = (first, second) => {
  let minimum = Infinity;
  for (let i = 1; i < first.length; i++) {
    const a = first[i - 1], b = first[i];
    for (let j = 1; j < second.length; j++) {
      const c = second[j - 1], d = second[j];
      const gap = segmentsIntersect(a, b, c, d) ? 0 : Math.min(
        pointSegmentDistance(a, c, d),
        pointSegmentDistance(b, c, d),
        pointSegmentDistance(c, a, b),
        pointSegmentDistance(d, a, b),
      );
      minimum = Math.min(minimum, gap);
    }
  }
  return minimum;
};

const normalizeReservation = (value, movementPaths, label) => {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new TypeError(`${label} must be an object`);
  }
  if (typeof value.actor_id !== "string" || !value.actor_id) {
    throw new TypeError(`${label} requires actor_id`);
  }
  if (typeof value.movement_id !== "string") {
    throw new TypeError(`${label} requires a movement_id`);
  }
  if (!movementPaths.has(value.movement_id)) {
    throw new TypeError(`${label} references an unknown movement`);
  }
  const start = tickValue(value.start_tick, `${label} start_tick`);
  const release = tickValue(value.release_tick, `${label} release_tick`);
  if (release <= start) throw new TypeError(`${label} release_tick must be after start_tick`);
  const result = {
    actor_id: value.actor_id, movement_id: value.movement_id,
    start_tick: start, release_tick: release,
  };
  if ("body" in value) result.body = parseBody(value.body, label);
  if ("occupancy" in value) {
    const occupancy = value.occupancy;
    if (!occupancy || typeof occupancy !== "object" || Array.isArray(occupancy)
      || Object.keys(occupancy).sort().join(",") !== "deck_proven,length,sweep_proven,tick,width,x,y")
      throw new TypeError(`${label} has invalid occupancy`);
    const tick = tickValue(occupancy.tick, `${label} occupancy tick`);
    const x = finiteNumber(occupancy.x, `${label} occupancy x`);
    const y = finiteNumber(occupancy.y, `${label} occupancy y`);
    const length = finiteNumber(occupancy.length, `${label} occupancy length`);
    const width = finiteNumber(occupancy.width, `${label} occupancy width`);
    if (length <= 0 || width <= 0 || typeof occupancy.deck_proven !== "boolean"
      || typeof occupancy.sweep_proven !== "boolean")
      throw new TypeError(`${label} has invalid occupancy`);
    result.occupancy = { tick, x, y, length, width,
      deck_proven: occupancy.deck_proven, sweep_proven: occupancy.sweep_proven };
  }
  return result;
};

const cleared = (reservation, tick, movementPaths, movementRadii, conflictDistance) => {
  const occupancy = reservation.occupancy, body = reservation.body;
  if (!occupancy || occupancy.tick !== tick || tick < reservation.start_tick
    || !occupancy.deck_proven || !occupancy.sweep_proven || !body
    || occupancy.length !== body.length || occupancy.width !== body.width) return false;
  const point = [occupancy.x, occupancy.y], radius = Math.hypot(occupancy.length, occupancy.width) / 2;
  const path = movementPaths.get(reservation.movement_id);
  const [a, b] = path.slice(-2), dx = b[0] - a[0], dy = b[1] - a[1];
  const length = Math.hypot(dx, dy);
  const margin = 1e-9 * Math.max(1, ...point.map(Math.abs), ...path.flat().map(Math.abs));
  if ((point[0] - b[0]) * dx / length + (point[1] - b[1]) * dy / length <= radius + margin)
    return false;
  return [...movementPaths.entries()].every(([id, points]) => points.slice(1).every((end, i) =>
    pointSegmentDistance(point, points[i], end) > radius + Math.max(conflictDistance, movementRadii.get(id)) + margin));
};

export function decideJunction(requests, movements, conflictDistanceM, activeReservations = []) {
  if (!movements || typeof movements !== "object" || Array.isArray(movements)
      || Object.keys(movements).length === 0) {
    throw new TypeError("movements must be a nonempty object keyed by movement id");
  }
  const conflictDistance = finiteNumber(conflictDistanceM, "conflict_distance_m");
  if (conflictDistance <= 0) throw new TypeError("conflict_distance_m must be positive");

  const movementPaths = new Map();
  const movementRadii = new Map();
  let proven = true;
  for (const [movementId, movement] of Object.entries(movements)) {
    if (!movementId) throw new TypeError("movement ids must be nonempty strings");
    if (!movement || typeof movement !== "object" || Array.isArray(movement)) {
      throw new TypeError(`movement ${movementId} must be an object`);
    }
    if (typeof movement.provenance !== "string" || !movement.provenance.trim()) {
      throw new TypeError(`movement ${movementId} requires path provenance`);
    }
    movementPaths.set(movementId, parsePath(movement.path, `movement ${movementId} path`));
    const radius = movement.sweep_radius_m == null ? null
      : finiteNumber(movement.sweep_radius_m, `movement ${movementId} sweep radius`);
    if (radius !== null && radius <= 0)
      throw new TypeError(`movement ${movementId} sweep radius must be positive`);
    movementRadii.set(movementId, radius);
    proven &&= movement.deck_proven === true && movement.sweep_proven === true && radius !== null;
  }

  const movementIds = [...movementPaths.keys()].sort(compareText);
  const conflicts = new Map(movementIds.map(id => [id, new Set([id])]));
  const conflictPairs = movementIds.map(id => [id, id]);
  for (let i = 0; i < movementIds.length; i++) {
    const firstId = movementIds[i];
    for (const secondId of movementIds.slice(i + 1)) {
      const first = movementPaths.get(firstId), second = movementPaths.get(secondId);
      const margin = 1e-9 * Math.max(1, ...first.flat().map(Math.abs), ...second.flat().map(Math.abs));
      const firstRadius = movementRadii.get(firstId), secondRadius = movementRadii.get(secondId);
      const threshold = firstRadius === null || secondRadius === null ? Infinity
        : Math.max(conflictDistance, firstRadius + secondRadius) + margin;
      if (pathDistance(first, second) <= threshold) {
        conflicts.get(firstId).add(secondId);
        conflicts.get(secondId).add(firstId);
        conflictPairs.push([firstId, secondId]);
      }
    }
  }

  if (!Array.isArray(requests)) throw new TypeError("requests must be a list");
  const seenActors = new Set();
  const normalizedRequests = requests.map(request => {
    if (!request || typeof request !== "object" || Array.isArray(request)) {
      throw new TypeError("each request must be an object");
    }
    const actor = request.actor_id, movement = request.movement_id;
    if (typeof actor !== "string" || !actor) throw new TypeError("each request requires actor_id");
    if (seenActors.has(actor)) {
      throw new TypeError(`actor ${actor} has more than one request in this batch`);
    }
    seenActors.add(actor);
    if (typeof movement !== "string") {
      throw new TypeError(`request for ${actor} requires a movement_id`);
    }
    if (!movementPaths.has(movement)) {
      throw new TypeError(`request for ${actor} references an unknown movement`);
    }
    const tick = tickValue(request.tick, `request ${actor} tick`);
    if (!Number.isSafeInteger(request.duration_ticks) || request.duration_ticks <= 0) {
      throw new TypeError(`request ${actor} duration_ticks must be a positive safe integer`);
    }
    if (typeof request.receiving_space_available !== "boolean") {
      throw new TypeError(`request ${actor} requires receiving-space availability`);
    }
    if ("occupancy_proven" in request && typeof request.occupancy_proven !== "boolean")
      throw new TypeError(`request ${actor} has invalid occupancy evidence`);
    return {
      actor_id: actor, movement_id: movement, tick,
      duration_ticks: request.duration_ticks,
      receiving_space_available: request.receiving_space_available,
      occupancy_proven: request.occupancy_proven === true,
      body: "body" in request ? parseBody(request.body, `request ${actor}`) : null,
    };
  });
  normalizedRequests.sort((a, b) => a.tick - b.tick || compareText(a.actor_id, b.actor_id));

  activeReservations ??= [];
  if (!Array.isArray(activeReservations)) {
    throw new TypeError("active_reservations must be a list");
  }
  let reservations = activeReservations.map((reservation, index) =>
    normalizeReservation(reservation, movementPaths, `active reservation ${index}`));
  for (const reservation of reservations) {
    const body = reservation.body, radius = movementRadii.get(reservation.movement_id);
    if (!body || radius === null || Math.hypot(body.length, body.width) / 2 > radius) proven = false;
  }
  for (let i = 0; i < reservations.length; i++) {
    for (let j = i + 1; j < reservations.length; j++) {
      if (reservations[i].actor_id === reservations[j].actor_id
        || conflicts.get(reservations[i].movement_id).has(reservations[j].movement_id))
        throw new TypeError("Conflicting active reservations");
    }
  }
  const decisions = [];

  for (const request of normalizedRequests) {
    const { actor_id: actor, movement_id: movement, tick } = request;
    const releaseTick = tick + request.duration_ticks;
    if (!Number.isSafeInteger(releaseTick)) {
      throw new TypeError(`request ${actor} release_tick exceeds safe range`);
    }
    const decision = {
      actor_id: actor, movement_id: movement, tick, release_tick: releaseTick,
    };
    const occupancyProven = normalizedRequests.filter(item => item.tick === tick)
      .every(item => item.occupancy_proven);
    if (proven && occupancyProven)
      reservations = reservations.filter(reservation =>
        !cleared(reservation, tick, movementPaths, movementRadii, conflictDistance));
    if (!proven) {
      Object.assign(decision, { status: "yield", reason: "movement_evidence_unavailable" });
    } else if (!occupancyProven) {
      Object.assign(decision, { status: "yield", reason: "occupancy_evidence_unavailable" });
    } else if (!request.body || Math.hypot(request.body.length, request.body.width) / 2 > movementRadii.get(movement)) {
      Object.assign(decision, { status: "yield", reason: "actor_sweep_evidence_unavailable" });
    } else if (!request.receiving_space_available) {
      Object.assign(decision, { status: "yield", reason: "receiving_space_unavailable" });
    } else {
      const actorReservations = reservations.filter(reservation => reservation.actor_id === actor);
      actorReservations.sort((a, b) => a.start_tick - b.start_tick
        || a.release_tick - b.release_tick
        || compareText(a.movement_id, b.movement_id));
      const covering = actorReservations.find(reservation =>
        reservation.movement_id === movement && reservation.start_tick <= tick
      );
      if (covering) {
        if (covering.body.length !== request.body.length || covering.body.width !== request.body.width) {
          Object.assign(decision, { status: "yield", reason: "actor_body_mismatch" });
          decisions.push(decision);
          continue;
        }
        Object.assign(decision, {
          status: "already_reserved",
          reason: "existing_reservation_covers_request",
          reservation_release_tick: covering.release_tick,
        });
        decisions.push(decision);
        continue;
      }
      if (actorReservations.length) {
        Object.assign(decision, {
          status: "yield",
          reason: "actor_has_overlapping_reservation",
          blocked_by: actor,
          reservation_movement_id: actorReservations[0].movement_id,
        });
        decisions.push(decision);
        continue;
      }
      const blockers = reservations.filter(reservation =>
        conflicts.get(movement).has(reservation.movement_id));
      blockers.sort((a, b) => a.start_tick - b.start_tick
        || compareText(a.actor_id, b.actor_id)
        || compareText(a.movement_id, b.movement_id));
      if (blockers.length) {
        Object.assign(decision, {
          status: "yield", reason: "conflicting_reservation",
          blocked_by: blockers[0].actor_id,
        });
      } else {
        Object.assign(decision, {
          status: "reserved", reason: "clear_and_receiving_space_available",
        });
        reservations.push({
          actor_id: actor, movement_id: movement,
          start_tick: tick, release_tick: releaseTick,
          body: { ...request.body },
        });
      }
    }
    decisions.push(decision);
  }

  return {
    mode: "deterministic_yield_reservation_prototype",
    live_integration: false,
    signal_phases: "not_modeled_or_inferred",
    conflict_distance_m: conflictDistance,
    movement_conflicts: conflictPairs,
    decisions,
    reservations,
  };
}
