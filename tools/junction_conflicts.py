"""Standalone junction-yield prototype; not connected to live traffic or game sessions.

Callers must supply all movements, conservative swept-disk radii and deck
attestations, actor dimensions, receiving-space state and authoritative current
occupancy. This does not certify those inputs or infer signals. Reservations never expire by time:
release requires a current full-body clearance proof past the movement and
every supplied movement path.
"""

import math

MAX_SAFE_TICK = (1 << 53) - 1
MAX_GEOMETRY_VALUE = 1e9


def _number(value, label):
    try:
        finite = math.isfinite(value)
    except (OverflowError, TypeError):
        finite = False
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or not finite
            or abs(value) > MAX_GEOMETRY_VALUE):
        raise ValueError(f"{label} must be a finite number in bounds")
    return float(value)


def _tick(value, label):
    if (isinstance(value, bool) or not isinstance(value, int)
            or value < 0 or value > MAX_SAFE_TICK):
        raise ValueError(f"{label} must be a nonnegative safe integer")
    return value


def _path(value, label):
    if not isinstance(value, list) or len(value) < 2:
        raise ValueError(f"{label} requires at least two points")
    points = []
    for point in value:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError(f"{label} contains an invalid point")
        points.append((_number(point[0], f"{label} x"),
                       _number(point[1], f"{label} y")))
    if any(math.dist(a, b) < 1e-6 for a, b in zip(points, points[1:])):
        raise ValueError(f"{label} contains a zero-length or unresolvable segment")
    return points


def _body(value, label):
    if not isinstance(value, dict) or set(value) != {"length", "width"}:
        raise ValueError(f"{label} requires body dimensions")
    length = _number(value["length"], f"{label} body length")
    width = _number(value["width"], f"{label} body width")
    if length <= 0 or width <= 0 or not math.isfinite(math.hypot(length, width)):
        raise ValueError(f"{label} has invalid body dimensions")
    return {"length": length, "width": width}


def quadratic_sweep_radius(start, control, end, body):
    """Bound a quadratic vehicle sweep by a disk around its endpoint chord."""
    start, end = _path([start, end], "curve chord")
    if not isinstance(control, (list, tuple)) or len(control) != 2:
        raise ValueError("curve control requires two coordinates")
    control = tuple(_number(value, "curve control coordinate") for value in control)
    body = _body(body, "curve")
    midpoint = tuple((start[index] + end[index]) / 2 for index in range(2))
    margin = 1e-9 * max(1.0, *(abs(value) for point in (start, control, end) for value in point))
    radius = math.hypot(body["length"], body["width"]) / 2 + math.dist(control, midpoint) / 2 + margin
    return _number(radius, "curve sweep radius")


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _orientation(a, b, c):
    value = _cross(a, b, c)
    scale = max(1.0, math.dist(a, b) * math.dist(a, c))
    if abs(value) <= 1e-12 * scale:
        return 0
    return 1 if value > 0 else -1


def _on_segment(point, a, b):
    epsilon = 1e-12 * max(1.0, *(abs(value) for value in (*point, *a, *b)))
    return (min(a[0], b[0]) - epsilon <= point[0] <= max(a[0], b[0]) + epsilon
            and min(a[1], b[1]) - epsilon <= point[1] <= max(a[1], b[1]) + epsilon)


def _segments_intersect(a, b, c, d):
    ab_c, ab_d = _orientation(a, b, c), _orientation(a, b, d)
    cd_a, cd_b = _orientation(c, d, a), _orientation(c, d, b)
    if ab_c * ab_d < 0 and cd_a * cd_b < 0:
        return True
    return ((ab_c == 0 and _on_segment(c, a, b))
            or (ab_d == 0 and _on_segment(d, a, b))
            or (cd_a == 0 and _on_segment(a, c, d))
            or (cd_b == 0 and _on_segment(b, c, d)))


def _point_segment_distance(point, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length_squared = dx * dx + dy * dy
    fraction = max(0.0, min(1.0, ((point[0] - a[0]) * dx
                                  + (point[1] - a[1]) * dy) / length_squared))
    return math.dist(point, (a[0] + fraction * dx, a[1] + fraction * dy))


def _path_distance(first, second):
    return min(
        0.0 if _segments_intersect(a, b, c, d) else min(
            _point_segment_distance(a, c, d),
            _point_segment_distance(b, c, d),
            _point_segment_distance(c, a, b),
            _point_segment_distance(d, a, b),
        )
        for a, b in zip(first, first[1:])
        for c, d in zip(second, second[1:])
    )


def _reservation(value, movement_paths, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    actor = value.get("actor_id")
    movement = value.get("movement_id")
    if not isinstance(actor, str) or not actor:
        raise ValueError(f"{label} requires actor_id")
    if not isinstance(movement, str):
        raise ValueError(f"{label} requires a movement_id")
    if movement not in movement_paths:
        raise ValueError(f"{label} references an unknown movement")
    start = _tick(value.get("start_tick"), f"{label} start_tick")
    release = _tick(value.get("release_tick"), f"{label} release_tick")
    if release <= start:
        raise ValueError(f"{label} release_tick must be after start_tick")
    result = {
        "actor_id": actor, "movement_id": movement,
        "start_tick": start, "release_tick": release,
    }
    if "body" in value:
        result["body"] = _body(value["body"], label)
    if "occupancy" in value:
        occupancy = value["occupancy"]
        if not isinstance(occupancy, dict) or set(occupancy) != {
            "tick", "x", "y", "length", "width", "deck_proven", "sweep_proven"
        }:
            raise ValueError(f"{label} has invalid occupancy")
        tick = _tick(occupancy["tick"], f"{label} occupancy tick")
        x, y = (_number(occupancy[key], f"{label} occupancy {key}") for key in ("x", "y"))
        length, width = (_number(occupancy[key], f"{label} occupancy {key}") for key in ("length", "width"))
        if length <= 0 or width <= 0 or type(occupancy["deck_proven"]) is not bool or type(occupancy["sweep_proven"]) is not bool:
            raise ValueError(f"{label} has invalid occupancy")
        result["occupancy"] = {"tick": tick, "x": x, "y": y, "length": length, "width": width,
                               "deck_proven": occupancy["deck_proven"], "sweep_proven": occupancy["sweep_proven"]}
    return result


def _cleared(reservation, tick, movement_paths, movement_radii, conflict_distance):
    occupancy = reservation.get("occupancy")
    body = reservation.get("body")
    if (not occupancy or occupancy["tick"] != tick or tick < reservation["start_tick"]
            or not occupancy["deck_proven"] or not occupancy["sweep_proven"]
            or not body or occupancy["length"] != body["length"] or occupancy["width"] != body["width"]):
        return False
    point = (occupancy["x"], occupancy["y"])
    radius = math.hypot(occupancy["length"], occupancy["width"]) / 2
    path = movement_paths[reservation["movement_id"]]
    a, b = path[-2:]
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    margin = 1e-9 * max(1.0, abs(point[0]), abs(point[1]), *(abs(v) for p in path for v in p))
    if (point[0] - b[0]) * dx / length + (point[1] - b[1]) * dy / length <= radius + margin:
        return False
    return all(_point_segment_distance(point, a, b) > radius + max(conflict_distance, movement_radii[key]) + margin
               for key, path in movement_paths.items() for a, b in zip(path, path[1:]))


def decide_junction(requests, movements, conflict_distance_m, active_reservations=None):
    """Resolve supplied requests in stable tick/actor order using path conflicts.

    Duration is an estimate, never a release deadline. Occupancy must be current
    at the decision tick; callers must prevent a released actor from re-entering.
    """
    if not isinstance(movements, dict) or not movements:
        raise ValueError("movements must be a nonempty object keyed by movement id")
    conflict_distance = _number(conflict_distance_m, "conflict_distance_m")
    if conflict_distance <= 0:
        raise ValueError("conflict_distance_m must be positive")

    movement_paths = {}
    movement_radii = {}
    proven = True
    for movement_id, movement in movements.items():
        if not isinstance(movement_id, str) or not movement_id:
            raise ValueError("movement ids must be nonempty strings")
        if not isinstance(movement, dict):
            raise ValueError(f"movement {movement_id} must be an object")
        provenance = movement.get("provenance")
        if not isinstance(provenance, str) or not provenance.strip():
            raise ValueError(f"movement {movement_id} requires path provenance")
        movement_paths[movement_id] = _path(
            movement.get("path"), f"movement {movement_id} path")
        sweep_radius = movement.get("sweep_radius_m")
        if sweep_radius is not None:
            sweep_radius = _number(sweep_radius, f"movement {movement_id} sweep radius")
            if sweep_radius <= 0:
                raise ValueError(f"movement {movement_id} sweep radius must be positive")
        movement_radii[movement_id] = sweep_radius
        proven = (proven and movement.get("deck_proven") is True
                  and movement.get("sweep_proven") is True and sweep_radius is not None)

    movement_ids = sorted(movement_paths)
    conflicts = {movement_id: {movement_id} for movement_id in movement_ids}
    conflict_pairs = [[movement_id, movement_id] for movement_id in movement_ids]
    for index, first_id in enumerate(movement_ids):
        for second_id in movement_ids[index + 1:]:
            first, second = movement_paths[first_id], movement_paths[second_id]
            margin = 1e-9 * max(1.0, *(abs(value) for point in first + second for value in point))
            first_radius, second_radius = movement_radii[first_id], movement_radii[second_id]
            threshold = (float("inf") if first_radius is None or second_radius is None
                         else max(conflict_distance, first_radius + second_radius) + margin)
            if _path_distance(first, second) <= threshold:
                conflicts[first_id].add(second_id)
                conflicts[second_id].add(first_id)
                conflict_pairs.append([first_id, second_id])

    if not isinstance(requests, list):
        raise ValueError("requests must be a list")
    normalized_requests = []
    seen_actors = set()
    for request in requests:
        if not isinstance(request, dict):
            raise ValueError("each request must be an object")
        actor = request.get("actor_id")
        movement = request.get("movement_id")
        if not isinstance(actor, str) or not actor:
            raise ValueError("each request requires actor_id")
        if actor in seen_actors:
            raise ValueError(f"actor {actor} has more than one request in this batch")
        seen_actors.add(actor)
        if not isinstance(movement, str):
            raise ValueError(f"request for {actor} requires a movement_id")
        if movement not in movement_paths:
            raise ValueError(f"request for {actor} references an unknown movement")
        tick = _tick(request.get("tick"), f"request {actor} tick")
        duration = request.get("duration_ticks")
        if (isinstance(duration, bool) or not isinstance(duration, int)
                or duration <= 0 or duration > MAX_SAFE_TICK):
            raise ValueError(f"request {actor} duration_ticks must be a positive safe integer")
        receiving_space = request.get("receiving_space_available")
        if not isinstance(receiving_space, bool):
            raise ValueError(f"request {actor} requires receiving-space availability")
        occupancy_proven = request.get("occupancy_proven", False)
        if not isinstance(occupancy_proven, bool):
            raise ValueError(f"request {actor} has invalid occupancy evidence")
        normalized_requests.append({
            "actor_id": actor, "movement_id": movement, "tick": tick,
            "duration_ticks": duration,
            "receiving_space_available": receiving_space,
            "occupancy_proven": occupancy_proven,
            "body": _body(request["body"], f"request {actor}") if "body" in request else None,
        })
    normalized_requests.sort(key=lambda item: (item["tick"], item["actor_id"]))

    if active_reservations is not None and not isinstance(active_reservations, list):
        raise ValueError("active_reservations must be a list")
    reservations = [
        _reservation(value, movement_paths, f"active reservation {index}")
        for index, value in enumerate(active_reservations or [])
    ]
    for reservation in reservations:
        body = reservation.get("body")
        radius = movement_radii[reservation["movement_id"]]
        if not body or radius is None or math.hypot(body["length"], body["width"]) / 2 > radius:
            proven = False
    for index, first in enumerate(reservations):
        for second in reservations[index + 1:]:
            if (first["actor_id"] == second["actor_id"]
                    or second["movement_id"] in conflicts[first["movement_id"]]):
                raise ValueError("Conflicting active reservations")
    decisions = []
    for request in normalized_requests:
        tick = request["tick"]
        release_tick = tick + request["duration_ticks"]
        if release_tick > MAX_SAFE_TICK:
            raise ValueError(f"request {request['actor_id']} release_tick exceeds safe range")
        decision = {
            "actor_id": request["actor_id"], "movement_id": request["movement_id"],
            "tick": tick, "release_tick": release_tick,
        }
        occupancy_proven = all(item["occupancy_proven"] for item in normalized_requests if item["tick"] == tick)
        if proven and occupancy_proven:
            reservations = [reservation for reservation in reservations
                            if not _cleared(reservation, tick, movement_paths, movement_radii, conflict_distance)]
        if not proven:
            decision.update(status="yield", reason="movement_evidence_unavailable")
        elif not occupancy_proven:
            decision.update(status="yield", reason="occupancy_evidence_unavailable")
        elif (not request["body"] or math.hypot(request["body"]["length"], request["body"]["width"]) / 2
              > movement_radii[request["movement_id"]]):
            decision.update(status="yield", reason="actor_sweep_evidence_unavailable")
        elif not request["receiving_space_available"]:
            decision.update(status="yield", reason="receiving_space_unavailable")
        else:
            actor_reservations = [
                reservation for reservation in reservations
                if reservation["actor_id"] == request["actor_id"]
            ]
            actor_reservations.sort(key=lambda item: (
                item["start_tick"], item["release_tick"], item["movement_id"]))
            covering = next((
                reservation for reservation in actor_reservations
                if reservation["movement_id"] == request["movement_id"]
                and reservation["start_tick"] <= tick
            ), None)
            if covering:
                if covering["body"] != request["body"]:
                    decision.update(status="yield", reason="actor_body_mismatch")
                    decisions.append(decision)
                    continue
                decision.update(
                    status="already_reserved",
                    reason="existing_reservation_covers_request",
                    reservation_release_tick=covering["release_tick"])
                decisions.append(decision)
                continue
            if actor_reservations:
                decision.update(
                    status="yield", reason="actor_has_overlapping_reservation",
                    blocked_by=request["actor_id"],
                    reservation_movement_id=actor_reservations[0]["movement_id"])
                decisions.append(decision)
                continue
            blockers = [
                reservation for reservation in reservations
                if reservation["movement_id"] in conflicts[request["movement_id"]]
            ]
            blockers.sort(key=lambda item: (
                item["start_tick"], item["actor_id"], item["movement_id"]))
            if blockers:
                decision.update(
                    status="yield", reason="conflicting_reservation",
                    blocked_by=blockers[0]["actor_id"])
            else:
                decision.update(status="reserved", reason="clear_and_receiving_space_available")
                reservations.append({
                    "actor_id": request["actor_id"],
                    "movement_id": request["movement_id"],
                    "start_tick": tick, "release_tick": release_tick,
                    "body": request["body"].copy(),
                })
        decisions.append(decision)

    return {
        "mode": "deterministic_yield_reservation_prototype",
        "live_integration": False,
        "signal_phases": "not_modeled_or_inferred",
        "conflict_distance_m": conflict_distance,
        "movement_conflicts": conflict_pairs,
        "decisions": decisions,
        "reservations": reservations,
    }
