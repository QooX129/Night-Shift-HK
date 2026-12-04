"""Deterministic, bounded transport-timeline prototype.

This module is an internal ownership/replay gate, not the live game simulation.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable
import copy
import json
import math
from typing import Any

from motorcycle_lifecycle import FALL_IMPACT_SPEED, new_motorcycle_lifecycle, step_motorcycle_lifecycle

TICK_RATE = 60
# Bump this when motion, contact, or command semantics change.
SIMULATION_VERSION = 21
TICK_SECONDS = 1 / TICK_RATE
MAX_ACTORS = 72
MAX_TICKS_PER_COMMAND = 18
MAX_PLAYER_CORRECTION = 0.5
# Road traffic remains unavailable publicly until the complete release gate passes.
TRAFFIC_RELEASE_ENABLED = False
# Scale representative model dimensions to the existing player taxi.
TAXI_LENGTH = 2.61
TAXI_WIDTH = 1.35
TAXI_HEIGHT = 1.5


def _scaled_vehicle(length: float, width: float, height: float) -> dict[str, float]:
    return {
        "length": length * TAXI_LENGTH / 4.4,
        "width": width * TAXI_WIDTH / 1.695,
        "height": height * TAXI_HEIGHT / 1.88,
    }


TRAFFIC_ARCHETYPE_DIMENSIONS = {
    "sedan": _scaled_vehicle(4.920, 1.840, 1.455),
    "hatchback": _scaled_vehicle(4.089, 1.694, 1.526),
    "taxi": {"length": TAXI_LENGTH, "width": TAXI_WIDTH, "height": TAXI_HEIGHT},
    "bus": _scaled_vehicle(11.300, 2.550, 4.400),
    "green_minibus": _scaled_vehicle(6.990, 2.080, 2.635),
    "red_minibus": _scaled_vehicle(6.990, 2.080, 2.635),
    "van": _scaled_vehicle(5.265, 1.950, 1.990),
    # Height represents the rider as well as the scooter.
    "motorcycle": {**_scaled_vehicle(1.935, 0.740, 1.125), "height": 1.8},
}
REPLAY_WINDOW = 32
SUBSTEPS = 4
MAX_SPEED = 45.0
ACCELERATION = 5.0
TURN_RATE = 1.2
RESTITUTION = 0.08
CONTACT_SLOP = 1e-6
BROADPHASE_CELL_SIZE = 16.0
LANE_GAP = 2.0
LANE_BRAKING = 8.0
MAX_LANE_LENGTH = 10000.0
ADMISSION_VISIBILITY = 300.0
ADMISSION_LOOKAHEAD = MAX_TICKS_PER_COMMAND * TICK_SECONDS + TICK_SECONDS
# shortcut: synthetic visibility and worst-case closing/braking bounds; calibrate before release.
ADMISSION_MARGIN = 2 * MAX_SPEED * ADMISSION_LOOKAHEAD + MAX_SPEED**2 / (2 * LANE_BRAKING)


class SimulationError(ValueError):
    """Raised when a command or simulation actor violates the prototype contract."""


def _finite(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SimulationError(f"{label} must be finite")
    try:
        result = float(value)
    except OverflowError as error:
        raise SimulationError(f"{label} must be finite") from error
    if not math.isfinite(result):
        raise SimulationError(f"{label} must be finite")
    return result


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def birth_clearance_blocked(
    candidate: dict[str, Any], others: Iterable[dict[str, Any]], player_id: str,
    position_uncertainty: float = 0,
) -> bool:
    radius = math.hypot(candidate["length"], candidate["width"]) / 2
    for other in others:
        other_radius = math.hypot(other["length"], other["width"]) / 2
        clearance = radius + other_radius + ADMISSION_MARGIN
        if other["id"] == player_id:
            clearance += ADMISSION_VISIBILITY
        if math.hypot(candidate["x"] - other["x"], candidate["y"] - other["y"]) + position_uncertainty <= clearance:
            return True
    return False


def _player_road(edge_id: Any, tick: int) -> dict[str, Any]:
    if edge_id is not None and (
        not isinstance(edge_id, str) or not edge_id or "\0" in edge_id
    ):
        raise SimulationError("Invalid external player road edge")
    # Graph edge selection is not evidence that a globally unique deck is known.
    return {"tick": tick, "edge_id": edge_id, "deck": None}


def _actor(source: dict[str, Any]) -> dict[str, Any]:
    if (
        not isinstance(source, dict)
        or not isinstance(source.get("id"), str)
        or not source["id"]
        or "\0" in source["id"]
    ):
        raise SimulationError("Actor must have a non-empty string id")
    kind = source.get("kind", "car")
    if not isinstance(kind, str):
        raise SimulationError("Actor kind must be a string")
    length = _finite(source.get("length"), "Actor length")
    width = _finite(source.get("width"), "Actor width")
    mass = _finite(source.get("mass"), "Actor mass")
    if length <= 0 or width <= 0 or mass <= 0:
        raise SimulationError("Actor dimensions and mass must be positive")
    heading = _finite(source.get("heading", 0), "Actor heading")
    speed = _finite(source.get("speed", 0), "Actor speed")
    if abs(speed) > MAX_SPEED:
        raise SimulationError(f"Actor speed must be between {-MAX_SPEED} and {MAX_SPEED}")
    result = {
        "id": source["id"],
        "kind": kind,
        "x": _finite(source.get("x"), "Actor x"),
        "y": _finite(source.get("y"), "Actor y"),
        "heading": heading,
        "vx": speed * math.cos(heading),
        "vy": speed * math.sin(heading),
        "length": length,
        "width": width,
        "mass": mass,
    }
    if kind == "motorcycle":
        try:
            lifecycle = source.get("motorcycle_lifecycle", new_motorcycle_lifecycle(source["id"]))
            lifecycle = step_motorcycle_lifecycle(lifecycle, paused=True)
            if lifecycle["bike_id"] != source["id"]:
                raise ValueError("Motorcycle identity mismatch")
        except ValueError as error:
            raise SimulationError("Invalid motorcycle lifecycle") from error
        result["motorcycle_lifecycle"] = lifecycle
    elif "motorcycle_lifecycle" in source:
        raise SimulationError("Motorcycle lifecycle requires a motorcycle")
    if "lane" in source:
        lane = source["lane"]
        if not isinstance(lane, dict):
            raise SimulationError("Actor lane must be an object")
        if set(lane) - {"start", "end", "speed", "road", "transition", "corridor", "curve"}:
            raise SimulationError("Unsupported lane geometry")
        points = []
        for key in ("start", "end"):
            point = lane.get(key)
            if not isinstance(point, list) or len(point) != 2:
                raise SimulationError("Lane endpoints must be two coordinates")
            points.append([_finite(value, "Lane coordinate") for value in point])
        distance = math.dist(*points)
        cruise = _finite(lane.get("speed"), "Lane speed")
        if not 0 < distance <= MAX_LANE_LENGTH or not 0 < cruise <= MAX_SPEED:
            raise SimulationError("Lane length or speed is out of bounds")
        result["lane"] = {"start": points[0], "end": points[1], "speed": cruise}
        if "road" in lane:
            road = lane["road"]
            if not isinstance(road, dict) or set(road) != {"edge_id", "way", "width", "offset", "estimated"}:
                raise SimulationError("Invalid estimated road lane")
            way = road["way"]
            lane_width = _finite(road["width"], "Road lane width")
            offset = _finite(road["offset"], "Road lane offset")
            if (not isinstance(road["edge_id"], str) or not road["edge_id"] or "\0" in road["edge_id"]
                    or isinstance(way, bool) or not isinstance(way, int) or not 1 <= way <= 2**53 - 1
                    or lane_width < width + .5 or offset < 0 or road["estimated"] is not True):
                raise SimulationError("Invalid estimated road lane")
            result["lane"]["road"] = {
                "edge_id": road["edge_id"], "way": way, "width": lane_width,
                "offset": offset, "estimated": True,
            }
        if "transition" in lane:
            transition = lane["transition"]
            if ("road" not in result["lane"] or not isinstance(transition, dict)
                    or set(transition) != {"at", "edge_id", "way"}):
                raise SimulationError("Invalid lane transition")
            at = _finite(transition["at"], "Transition position")
            way = transition["way"]
            if (not isinstance(transition["edge_id"], str) or not transition["edge_id"]
                    or "\0" in transition["edge_id"] or transition["edge_id"] == road["edge_id"]
                    or isinstance(way, bool) or not isinstance(way, int) or not 1 <= way <= 2**53 - 1
                    or not width + length + LANE_GAP <= distance - at or at < length):
                raise SimulationError("Invalid lane transition")
            result["lane"]["transition"] = {"at": at, "edge_id": transition["edge_id"], "way": way}
        if "corridor" in lane:
            corridor = lane["corridor"]
            if ("transition" not in result["lane"] or not isinstance(corridor, dict)
                    or set(corridor) != {"start", "end", "width"}):
                raise SimulationError("Invalid incoming corridor")
            corridor_points = []
            for key in ("start", "end"):
                point = corridor[key]
                if not isinstance(point, list) or len(point) != 2:
                    raise SimulationError("Invalid incoming corridor")
                corridor_points.append([_finite(value, "Corridor coordinate") for value in point])
            corridor_width = _finite(corridor["width"], "Corridor width")
            corridor_length = math.dist(*corridor_points)
            if not math.isfinite(corridor_length) or corridor_length <= 0 or corridor_width <= 0:
                raise SimulationError("Invalid incoming corridor")
            result["lane"]["corridor"] = {
                "start": corridor_points[0], "end": corridor_points[1], "width": corridor_width,
            }
        if "curve" in lane:
            curve = lane["curve"]
            if (not result["lane"].get("transition") or "corridor" in lane or not isinstance(curve, dict)
                    or set(curve) != {"control", "headings", "corridors", "seam"}):
                raise SimulationError("Unsupported lane geometry")

            def point(value: Any) -> list[float]:
                if not isinstance(value, list) or len(value) != 2:
                    raise SimulationError("Unsupported lane geometry")
                return [_finite(item, "Curve coordinate") for item in value]

            control = point(curve["control"])
            headings = point(curve["headings"])
            seam = _finite(curve["seam"], "Curve seam")
            if not 0 < seam < 1:
                raise SimulationError("Unsupported lane geometry")
            if abs(headings[1] - headings[0]) > math.pi:
                raise SimulationError("Unsupported lane geometry")
            corridors = curve["corridors"]
            if not isinstance(corridors, list) or len(corridors) != 2:
                raise SimulationError("Unsupported lane geometry")
            parsed = []
            for corridor in corridors:
                if not isinstance(corridor, dict) or set(corridor) != {"start", "end", "width"}:
                    raise SimulationError("Unsupported lane geometry")
                start, end = point(corridor["start"]), point(corridor["end"])
                corridor_width = _finite(corridor["width"], "Corridor width")
                segment_length = math.dist(start, end)
                if (not math.isfinite(segment_length) or not 0 < segment_length <= MAX_LANE_LENGTH
                        or corridor_width != result["lane"]["road"]["width"]):
                    raise SimulationError("Unsupported lane geometry")
                parsed.append({"start": start, "end": end, "width": corridor_width})
            result["lane"]["curve"] = {"control": control, "headings": headings, "corridors": parsed, "seam": seam}
            progress = _finite(source.get("curve_progress", 0), "Curve progress")
            if not 0 <= progress <= 1 or not _curve_safe(result):
                raise SimulationError("Curve swept envelope is not proven safe")
            result["curve_progress"] = progress
    if "curve_progress" in source and "curve" not in result.get("lane", {}):
        raise SimulationError("Unsupported lane geometry")
    if "reserved" in source:
        if (source["reserved"] is not True or "transition" not in result.get("lane", {})
                or "corridor" in result["lane"]):
            raise SimulationError("Invalid transition reservation")
        result["reserved"] = True
    if "reservation_observer" in source:
        observer = source["reservation_observer"]
        if (not result.get("reserved") or not isinstance(observer, str) or not observer
                or "\0" in observer or observer == source["id"]):
            raise SimulationError("Invalid transition reservation observer")
        result["reservation_observer"] = observer
    if result.get("reserved") and "reservation_observer" not in result:
        raise SimulationError("Transition reservation requires an observer")
    if "blocked" in source or "blocked_by" in source:
        blockers = source.get("blocked_by")
        if (source.get("blocked") is not True or "road" not in result.get("lane", {})
                or not isinstance(blockers, list) or not blockers
                or any(not isinstance(value, str) or not value or "\0" in value or value == source["id"]
                       for value in blockers) or len(set(blockers)) != len(blockers)):
            raise SimulationError("Invalid road blocked state")
        result["blocked"] = True
        result["blocked_by"] = sorted(blockers)
    return result


def _snapshot_actor(source: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(source)
    result["speed"] = math.hypot(source["vx"], source["vy"])
    return result


def _curve_pose(lane: dict[str, Any], progress: float) -> tuple[float, float, float]:
    start, end, curve = lane["start"], lane["end"], lane["curve"]
    control, headings = curve["control"], curve["headings"]
    u = 1 - progress
    return (u * u * start[0] + 2 * u * progress * control[0] + progress * progress * end[0],
            u * u * start[1] + 2 * u * progress * control[1] + progress * progress * end[1],
            headings[0] + progress * (headings[1] - headings[0]))


def _curve_derivative(lane: dict[str, Any], progress: float) -> tuple[float, float]:
    start, end, control = lane["start"], lane["end"], lane["curve"]["control"]
    return tuple(2 * ((1 - progress) * (control[i] - start[i]) + progress * (end[i] - control[i]))
                 for i in range(2))


def _curve_seam_clear(actor: dict[str, Any]) -> bool:
    lane = actor["lane"]
    x, y, _ = _curve_pose(lane, lane["curve"]["seam"])
    radius = math.hypot(actor["length"], actor["width"]) / 2
    margin = 1e-9 * max(1.0, abs(x), abs(y), abs(actor["x"]), abs(actor["y"]))
    return math.hypot(actor["x"] - x, actor["y"] - y) > radius + lane["road"]["width"] / 2 + margin


def _curve_safe(actor: dict[str, Any]) -> bool:
    lane, curve = actor["lane"], actor["lane"]["curve"]
    radius = math.hypot(actor["length"], actor["width"]) / 2
    coordinates = [*lane["start"], *lane["end"], *curve["control"]]
    for corridor in curve["corridors"]:
        coordinates.extend(corridor["start"] + corridor["end"])
    margin = 1e-9 * max(1.0, *(abs(value) for value in coordinates))

    def clearance(x: float, y: float, corridor: dict[str, Any]) -> float:
        a, b = corridor["start"], corridor["end"]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        dx, dy = dx / length, dy / length
        distance = max(0.0, min(length, (x - a[0]) * dx + (y - a[1]) * dy))
        return corridor["width"] / 2 - math.hypot(x - a[0] - distance * dx, y - a[1] - distance * dy)

    # Each tile is convex and must fit one convex lane capsule throughout the interval.
    intervals = [(0.0, 1.0, 0)]
    while intervals:
        low, high, depth = intervals.pop()
        mid = (low + high) / 2
        x, y, heading = _curve_pose(lane, mid)
        travel = max(math.hypot(*_curve_derivative(lane, low)),
                     math.hypot(*_curve_derivative(lane, high))) * (high - low) / 2
        travel += radius * abs(curve["headings"][1] - curve["headings"][0]) * (high - low) / 2
        cosine, sine = math.cos(heading), math.sin(heading)
        available = math.inf
        for tile in range(8):
            corners = [
                (x + forward * cosine - side * sine, y + forward * sine + side * cosine)
                for forward in (actor["length"] * (tile / 8 - .5),
                                actor["length"] * ((tile + 1) / 8 - .5))
                for side in (-actor["width"] / 2, actor["width"] / 2)
            ]
            tile_clearance = max(min(clearance(px, py, corridor) for px, py in corners)
                                 for corridor in curve["corridors"])
            available = min(available, tile_clearance)
        if not math.isfinite(available) or available < margin:
            return False
        if available >= travel + margin:
            continue
        if depth == 15 or not math.isfinite(travel):
            return False
        intervals.extend(((low, mid, depth + 1), (mid, high, depth + 1)))
    return True


def _controls(source: Any) -> tuple[float, float]:
    if source is None:
        return 0.0, 0.0
    if not isinstance(source, dict):
        raise SimulationError("Actor controls must be an object")
    throttle = _finite(source.get("throttle", 0), "Throttle")
    steer = _finite(source.get("steer", 0), "Steering")
    if not -1 <= throttle <= 1 or not -1 <= steer <= 1:
        raise SimulationError("Throttle and steering must be between -1 and 1")
    return throttle, steer


def _overlap(a: dict[str, Any], b: dict[str, Any]) -> tuple[float, float, float] | None:
    delta_x, delta_y = b["x"] - a["x"], b["y"] - a["y"]
    a_forward = (math.cos(a["heading"]), math.sin(a["heading"]))
    b_forward = (math.cos(b["heading"]), math.sin(b["heading"]))
    a_right = (-a_forward[1], a_forward[0])
    b_right = (-b_forward[1], b_forward[0])
    axes = (a_forward, a_right, b_forward, b_right)
    smallest = math.inf
    normal_x = normal_y = 0.0
    for axis_x, axis_y in axes:
        radius_a = (
            a["length"] * 0.5 * abs(axis_x * a_forward[0] + axis_y * a_forward[1])
            + a["width"] * 0.5 * abs(axis_x * a_right[0] + axis_y * a_right[1])
        )
        radius_b = (
            b["length"] * 0.5 * abs(axis_x * b_forward[0] + axis_y * b_forward[1])
            + b["width"] * 0.5 * abs(axis_x * b_right[0] + axis_y * b_right[1])
        )
        distance = delta_x * axis_x + delta_y * axis_y
        penetration = radius_a + radius_b - abs(distance)
        if penetration <= 0:
            return None
        if penetration < smallest:
            smallest = penetration
            sign = 1.0 if distance > 0 or (distance == 0 and a["id"] < b["id"]) else -1.0
            normal_x, normal_y = axis_x * sign, axis_y * sign
    return smallest, normal_x, normal_y


def _candidate_pairs(
    actors: dict[str, dict[str, Any]], ids: list[str]
) -> list[tuple[str, str]]:
    cells: dict[tuple[int, int], list[str]] = {}
    for actor_id in ids:
        actor = actors[actor_id]
        cosine, sine = abs(math.cos(actor["heading"])), abs(math.sin(actor["heading"]))
        extent_x = actor["length"] * 0.5 * cosine + actor["width"] * 0.5 * sine
        extent_y = actor["length"] * 0.5 * sine + actor["width"] * 0.5 * cosine
        min_x = math.floor((actor["x"] - extent_x) / BROADPHASE_CELL_SIZE)
        max_x = math.floor((actor["x"] + extent_x) / BROADPHASE_CELL_SIZE)
        min_y = math.floor((actor["y"] - extent_y) / BROADPHASE_CELL_SIZE)
        max_y = math.floor((actor["y"] + extent_y) / BROADPHASE_CELL_SIZE)
        for cell_x in range(min_x, max_x + 1):
            for cell_y in range(min_y, max_y + 1):
                cells.setdefault((cell_x, cell_y), []).append(actor_id)
    pairs = set()
    for cell_ids in cells.values():
        for index, first_id in enumerate(cell_ids):
            for second_index in range(index + 1, len(cell_ids)):
                second_id = cell_ids[second_index]
                pairs.add((first_id, second_id))
    return sorted(pairs)


def _bounded_shift(
    actor: dict[str, Any], x: float, y: float, closed_ways: set[int] | None = None,
    can_enter: bool = True,
) -> tuple[float, float]:
    lane = actor.get("lane", {})
    if "curve" in lane:
        return 0.0, 0.0
    road = lane.get("road")
    if road is None:
        return x, y
    dx, dy = lane["end"][0] - lane["start"][0], lane["end"][1] - lane["start"][1]
    length = math.hypot(dx, dy)
    dx, dy = dx / length, dy / length
    cosine = math.cos(actor["heading"]) * dx + math.sin(actor["heading"]) * dy
    sine = -math.sin(actor["heading"]) * dx + math.cos(actor["heading"]) * dy
    forward = (actor["length"] * abs(cosine) + actor["width"] * abs(sine)) / 2
    lateral = (actor["length"] * abs(sine) + actor["width"] * abs(cosine)) / 2
    if 2 * forward > length or 2 * lateral > road["width"]:
        return 0.0, 0.0
    ox, oy = actor["x"] - lane["start"][0], actor["y"] - lane["start"][1]
    progress, side = ox * dx + oy * dy, -ox * dy + oy * dx

    def limit(delta: float, position: float, low: float, high: float) -> float:
        return max(min(0.0, low - position), min(max(0.0, high - position), delta))

    low, high = forward, length - forward
    transition = lane.get("transition")
    if transition:
        seam = transition["at"]
        if not actor.get("reserved"):
            if progress + forward <= seam + 1e-8:
                high = min(high, seam - forward)
            elif progress - forward >= seam - 1e-8:
                low = max(low, seam + forward)
            else:
                low = high = progress
        elif not can_enter:
            high = min(high, max(progress, seam - forward))
        if transition["way"] in (closed_ways or set()):
            high = min(high, max(progress, seam - forward))
        if road["way"] in (closed_ways or set()) and progress - forward < seam:
            high = min(high, progress)
        if road["way"] in (closed_ways or set()) and progress + forward > seam:
            low = max(low, min(progress, seam + forward))
    along = limit(x * dx + y * dy, progress, low, high)
    across = limit(-x * dy + y * dx, side, lateral - road["width"] / 2, road["width"] / 2 - lateral)
    shift_x, shift_y = along * dx - across * dy, along * dy + across * dx
    if "corridor" in lane:
        shift_x, shift_y = _corridor_shift(actor, shift_x, shift_y)
    return shift_x, shift_y


def _corridor_axes(actor: dict[str, Any]) -> tuple:
    corridor = actor["lane"]["corridor"]
    dx = corridor["end"][0] - corridor["start"][0]
    dy = corridor["end"][1] - corridor["start"][1]
    length = math.hypot(dx, dy)
    dx, dy = dx / length, dy / length
    cosine = math.cos(actor["heading"]) * dx + math.sin(actor["heading"]) * dy
    sine = -math.sin(actor["heading"]) * dx + math.cos(actor["heading"]) * dy
    forward = (actor["length"] * abs(cosine) + actor["width"] * abs(sine)) / 2
    lateral = (actor["length"] * abs(sine) + actor["width"] * abs(cosine)) / 2
    ox, oy = actor["x"] - corridor["start"][0], actor["y"] - corridor["start"][1]
    progress, side = ox * dx + oy * dy, -ox * dy + oy * dx
    return (dx, dy, progress, side, forward, length - forward,
            lateral - corridor["width"] / 2, corridor["width"] / 2 - lateral)


def _corridor_shift(actor: dict[str, Any], x: float, y: float) -> tuple[float, float]:
    dx, dy, progress, side, low_progress, high_progress, low_side, high_side = _corridor_axes(actor)
    corridor = actor["lane"]["corridor"]
    margin = 1e-10 * max(1.0, abs(actor["x"]), abs(actor["y"]),
                         *(abs(value) for point in (corridor["start"], corridor["end"]) for value in point))
    scale = 1.0
    for position, delta, low, high in (
        (progress, x * dx + y * dy, low_progress, high_progress),
        (side, -x * dy + y * dx, low_side, high_side),
    ):
        if low > high or position < low or position > high:
            return 0.0, 0.0
        if delta > 0:
            scale = min(scale, max(0.0, high - position - margin) / delta)
        elif delta < 0:
            scale = min(scale, max(0.0, position - low - margin) / -delta)
    return x * scale, y * scale


def _same_curve_corridors(first: dict[str, Any], second: dict[str, Any]) -> bool:
    return bool(
        "curve" in first and "curve" in second
        and first["road"] == second["road"]
        and first["transition"]["edge_id"] == second["transition"]["edge_id"]
        and first["transition"]["way"] == second["transition"]["way"]
        and first["curve"]["corridors"] == second["curve"]["corridors"]
    )


def _connected_curves(upstream: dict[str, Any], downstream: dict[str, Any]) -> bool:
    return bool(
        "curve" in upstream and "curve" in downstream
        and upstream["transition"]["edge_id"] == downstream["road"]["edge_id"]
        and upstream["transition"]["way"] == downstream["road"]["way"]
        and upstream["road"]["edge_id"] != downstream["transition"]["edge_id"]
        and upstream["road"]["offset"] == downstream["road"]["offset"]
        and upstream["curve"]["corridors"][1] == downstream["curve"]["corridors"][0]
    )


def _curve_bounds(actor: dict[str, Any]) -> tuple[float, float, float, float]:
    corridors = actor["lane"]["curve"]["corridors"]
    points = tuple(point for corridor in corridors for point in (corridor["start"], corridor["end"]))
    radius = max(corridor["width"] for corridor in corridors) / 2
    radius += 1e-9 * max(1.0, *(abs(value) for point in points for value in point))
    return (min(p[0] for p in points) - radius, min(p[1] for p in points) - radius,
            max(p[0] for p in points) + radius, max(p[1] for p in points) + radius)


def _check_lane_pair(first: dict[str, Any], second: dict[str, Any]) -> None:
    a, b = first["lane"], second["lane"]
    if _same_curve_corridors(a, b):
        return
    if (a["start"], a["end"]) == (b["start"], b["end"]):
        if ("transition" in a or "transition" in b) and a != b:
            raise SimulationError("Transition actors must share the same lane")
        return
    if "curve" not in a and "curve" not in b:
        if "corridor" in a or "corridor" in b:
            raise SimulationError("Incoming corridor paths are not independently disjoint")

        def bounds(actor: dict[str, Any]) -> tuple[float, float, float, float]:
            # Disjoint swept-body bounds prove the straight paths cannot overlap.
            lane = actor["lane"]
            dx = lane["end"][0] - lane["start"][0]
            dy = lane["end"][1] - lane["start"][1]
            length = math.hypot(dx, dy)
            dx, dy = dx / length, dy / length
            lane_heading = math.atan2(dy, dx)

            def half_extents(heading: float) -> tuple[float, float]:
                cosine, sine = abs(math.cos(heading)), abs(math.sin(heading))
                return ((actor["length"] * cosine + actor["width"] * sine) / 2,
                        (actor["length"] * sine + actor["width"] * cosine) / 2)

            extents = tuple(max(values) for values in zip(
                half_extents(actor["heading"]), half_extents(lane_heading),
            ))
            margin = 1e-9 * max(
                1.0, *(abs(value) for point in (lane["start"], lane["end"]) for value in point),
            )
            return (
                min(lane["start"][0], lane["end"][0]) - extents[0] - margin,
                min(lane["start"][1], lane["end"][1]) - extents[1] - margin,
                max(lane["start"][0], lane["end"][0]) + extents[0] + margin,
                max(lane["start"][1], lane["end"][1]) + extents[1] + margin,
            )

        a_min_x, a_min_y, a_max_x, a_max_y = bounds(first)
        b_min_x, b_min_y, b_max_x, b_max_y = bounds(second)
        if not (a_max_x < b_min_x or b_max_x < a_min_x
                or a_max_y < b_min_y or b_max_y < a_min_y):
            raise SimulationError("Straight lane paths are not independently disjoint")
        return
    if "curve" not in a or "curve" not in b:
        straight, curved = (first, second) if "curve" not in a else (second, first)
        lane = straight["lane"]
        if "road" not in lane:
            raise SimulationError("Mixed straight and curved lane paths are not independently disjoint")
        # Include the current pose as well as the entire road-bounded straight path.
        points = (lane["start"], lane["end"], (straight["x"], straight["y"]))
        radius = (lane["road"]["width"] + math.hypot(straight["length"], straight["width"])) / 2
        radius += 1e-9 * max(1.0, *(abs(value) for point in points for value in point))
        x1, y1 = min(p[0] for p in points) - radius, min(p[1] for p in points) - radius
        x2, y2 = max(p[0] for p in points) + radius, max(p[1] for p in points) + radius
        u1, v1, u2, v2 = _curve_bounds(curved)
        if not (x2 < u1 or u2 < x1 or y2 < v1 or v2 < y1):
            raise SimulationError("Mixed straight and curved lane paths are not independently disjoint")
        return
    if _connected_curves(a, b) or _connected_curves(b, a):
        return
    if {a["road"]["edge_id"], a["transition"]["edge_id"]} & {
        b["road"]["edge_id"], b["transition"]["edge_id"]
    }:
        raise SimulationError("Road corridors are not independently disjoint")

    x1, y1, x2, y2 = _curve_bounds(first)
    u1, v1, u2, v2 = _curve_bounds(second)
    if not (x2 < u1 or u2 < x1 or y2 < v1 or v2 < y1):
        raise SimulationError("Road corridors are not independently disjoint")


class TransportSimulation:
    """Small deterministic server/client prototype for fixed-tick ownership."""

    def __init__(self, actors: list[dict[str, Any]] | None = None):
        actors = [] if actors is None else actors
        if not isinstance(actors, list):
            raise SimulationError("Actors must be a list")
        if len(actors) > MAX_ACTORS:
            raise SimulationError(f"Prototype actor limit exceeded: {len(actors)} > {MAX_ACTORS}")
        self.actors: dict[str, dict[str, Any]] = {}
        for source in actors:
            actor = _actor(source)
            if actor["id"] in self.actors:
                raise SimulationError(f"Duplicate actor id {actor['id']}")
            lane = actor.get("lane", {})
            if "curve" in lane:
                x, y, heading = _curve_pose(lane, actor["curve_progress"])
                if (abs(actor["x"] - x) > 1e-8 or abs(actor["y"] - y) > 1e-8
                        or abs(actor["heading"] - heading) > 1e-8
                        or (0 < actor["curve_progress"] < 1 and not actor.get("reserved"))
                        or (actor["curve_progress"] == 1 and not actor.get("reserved")
                            and not _curve_seam_clear(actor))):
                    raise SimulationError("Invalid curve actor pose")
                actor["x"], actor["y"], actor["heading"] = x, y, heading
            elif "transition" in lane:
                dx, dy = lane["end"][0] - lane["start"][0], lane["end"][1] - lane["start"][1]
                distance = math.hypot(dx, dy)
                dx, dy = dx / distance, dy / distance
                ox, oy = actor["x"] - lane["start"][0], actor["y"] - lane["start"][1]
                progress = ox * dx + oy * dy
                seam = lane["transition"]["at"]
                if (abs(math.sin(actor["heading"] - math.atan2(dy, dx))) > 1e-8
                        or math.cos(actor["heading"] - math.atan2(dy, dx)) < 0
                        or abs(-ox * dy + oy * dx) > (lane["road"]["width"] - actor["width"]) / 2 + 1e-8
                        or not actor["length"] / 2 - 1e-8 <= progress <= distance - actor["length"] / 2 + 1e-8
                        or (not actor.get("reserved") and seam - actor["length"] / 2 + 1e-8 < progress
                            < seam + actor["length"] / 2 - 1e-8)):
                    raise SimulationError("Invalid transition actor pose")
            if "corridor" in lane:
                _, _, progress, side, low_progress, high_progress, low_side, high_side = _corridor_axes(actor)
                if not low_progress <= progress <= high_progress or not low_side <= side <= high_side:
                    raise SimulationError("Actor does not fit incoming corridor")
            self.actors[actor["id"]] = actor
        lanes = [actor for actor in self.actors.values() if "lane" in actor]
        for index, first in enumerate(lanes):
            for second in lanes[index + 1:]:
                _check_lane_pair(first, second)
                if (first.get("reserved") and second.get("reserved")
                        and (first["lane"] == second["lane"]
                             or _same_curve_corridors(first["lane"], second["lane"]))):
                    raise SimulationError("Transition reservation already held")
        self.tick = 0
        self.last_seq = 0
        self.paused = False
        self.events: list[dict[str, Any]] = []
        self.history: OrderedDict[int, tuple[str, dict[str, Any]]] = OrderedDict()
        self.pending_birth: dict[str, Any] | None = None
        self.player_road: dict[str, Any] | None = None

    @classmethod
    def from_snapshot(cls, snapshot: dict[str, Any]) -> TransportSimulation:
        if snapshot.get("version") not in (12, 13, 14, 15, 16, 17, 18, 19, 20, SIMULATION_VERSION):
            raise SimulationError("Simulation snapshot version mismatch")
        actors = []
        for source in snapshot["actors"]:
            if source.get("kind") == "motorcycle" and "motorcycle_lifecycle" not in source:
                raise SimulationError("Motorcycle snapshot missing lifecycle")
            actor = copy.deepcopy(source)
            actor["speed"] = math.hypot(actor["vx"], actor["vy"])
            actors.append(actor)
        simulation = cls(actors)
        for source, actor in zip(snapshot["actors"], simulation.actors.values()):
            actor["vx"], actor["vy"] = source["vx"], source["vy"]
        simulation.tick = snapshot["tick"]
        simulation.last_seq = snapshot["seq"]
        simulation.paused = snapshot["paused"]
        simulation.events = copy.deepcopy(snapshot.get("events", []))
        if "player_road" in snapshot:
            road = snapshot["player_road"]
            if (snapshot["version"] not in (14, 15, 16, 17, 18, 19, 20, SIMULATION_VERSION) or not isinstance(road, dict)
                    or set(road) != {"tick", "edge_id", "deck"} or road["deck"] is not None
                    or isinstance(road["tick"], bool) or not isinstance(road["tick"], int)
                    or road["tick"] != simulation.tick):
                raise SimulationError("Invalid player road observation")
            simulation.player_road = _player_road(road["edge_id"], simulation.tick)
        if "pending_birth" in snapshot:
            pending = snapshot["pending_birth"]
            if not isinstance(pending, dict) or set(pending) not in (
                {"actor", "player_id", "tick"}, {"actor", "player_id", "tick", "external"}
            ):
                raise SimulationError("Invalid pending birth")
            external = pending.get("external", False)
            if "external" in pending and external is not True:
                raise SimulationError("Invalid pending birth")
            source = pending["actor"]
            if not isinstance(source, dict):
                raise SimulationError("Invalid pending birth actor")
            fields = ("id", "kind", "length", "width", "mass", "lane")
            birth = simulation._prepare_birth({
                "actor": {key: source[key] for key in fields if key in source},
                "player_id": pending["player_id"],
            }, external=external)
            tick = pending["tick"]
            if isinstance(tick, bool) or not isinstance(tick, int) or tick != simulation.tick + 1:
                raise SimulationError("Invalid pending birth tick")
            for field in ("x", "y", "heading", "vx", "vy", "speed"):
                if abs(_finite(source.get(field), "Pending birth actor") - birth["actor"][field]) > 1e-8:
                    raise SimulationError("Invalid pending birth pose")
            simulation.pending_birth = {**birth, "tick": tick}
            if external:
                simulation.pending_birth["external"] = True
        return simulation

    def snapshot(self) -> dict[str, Any]:
        result = {
            "version": SIMULATION_VERSION,
            "tick": self.tick,
            "seq": self.last_seq,
            "paused": self.paused,
            "actors": [_snapshot_actor(self.actors[key]) for key in sorted(self.actors)],
            "events": copy.deepcopy(self.events),
        }
        if self.pending_birth is not None:
            result["pending_birth"] = copy.deepcopy(self.pending_birth)
        if self.player_road is not None:
            result["player_road"] = copy.deepcopy(self.player_road)
        return result

    def _prepare_birth(self, source: Any, *, external: bool = False) -> dict[str, Any]:
        if not isinstance(source, dict) or set(source) != {"actor", "player_id"}:
            raise SimulationError("Birth must contain actor and player_id")
        player_id = source["player_id"]
        if external:
            if player_id != "__player__" or player_id in self.actors:
                raise SimulationError("Birth requires an external player")
        elif not isinstance(player_id, str) or player_id not in self.actors or "lane" in self.actors[player_id]:
            raise SimulationError("Birth requires an existing player actor")
        data = source["actor"]
        if not isinstance(data, dict) or set(data) - {"id", "kind", "length", "width", "mass", "lane"}:
            raise SimulationError("Birth actor has invalid fields")
        candidate = _actor({**data, "x": 0, "y": 0})
        if candidate["id"] in self.actors or (external and candidate["id"] == player_id):
            raise SimulationError("Birth actor id is already in use")
        if "lane" not in candidate:
            raise SimulationError("Birth actor requires a lane")
        lane = candidate["lane"]
        dx, dy = lane["end"][0] - lane["start"][0], lane["end"][1] - lane["start"][1]
        length = math.hypot(dx, dy)
        if candidate["length"] > length:
            raise SimulationError("Birth actor does not fit the lane")
        dx, dy = dx / length, dy / length
        candidate["x"] = lane["start"][0] + dx * candidate["length"] / 2
        candidate["y"] = lane["start"][1] + dy * candidate["length"] / 2
        candidate["heading"] = math.atan2(dy, dx)
        if "curve" in lane:
            candidate["x"], candidate["y"], candidate["heading"] = _curve_pose(lane, 0)
        if "corridor" in lane:
            _, _, progress, side, low_progress, high_progress, low_side, high_side = _corridor_axes(candidate)
            if not low_progress <= progress <= high_progress or not low_side <= side <= high_side:
                raise SimulationError("Birth does not fit incoming corridor")
        for existing in self.actors.values():
            if "lane" in existing:
                _check_lane_pair(existing, candidate)
        return {"actor": _snapshot_actor(candidate), "player_id": player_id}

    def schedule_external_birth(self, actor: dict[str, Any]) -> None:
        """Schedule one internal birth for the next authoritative player tick."""
        if self.paused:
            raise SimulationError("Cannot schedule a birth while paused")
        if self.pending_birth is not None:
            raise SimulationError("A birth is already pending")
        birth = self._prepare_birth({"actor": actor, "player_id": "__player__"}, external=True)
        self.pending_birth = {**birth, "tick": self.tick + 1, "external": True}

    def _admit_birth(self, stationary_ids: set[str], closed_ways: set[int]) -> list[dict[str, Any]]:
        pending = self.pending_birth
        if pending is None:
            return []
        if pending.get("external") and pending["player_id"] not in stationary_ids:
            raise SimulationError("External player pose required for admission")
        self.pending_birth = None
        candidate = _actor(pending["actor"])
        player = self.actors.get(pending["player_id"])
        reason = "admitted"
        if len(self.actors) - len(stationary_ids) >= MAX_ACTORS:
            reason = "capacity"
        elif player is None or candidate["id"] in self.actors:
            reason = "unavailable"
        elif (candidate["lane"].get("road", {}).get("way") in closed_ways
              or candidate["lane"].get("transition", {}).get("way") in closed_ways):
            reason = "closure"
        elif birth_clearance_blocked(candidate, self.actors.values(), pending["player_id"]):
            reason = "safety"
        if reason == "admitted":
            self.actors[candidate["id"]] = candidate
        return [{"type": "admission", "actors": [candidate["id"]], "outcome": reason}]

    def _refresh_road_blocks(self) -> None:
        ids = sorted(self.actors)
        if not any("road" in self.actors[key].get("lane", {}) for key in ids):
            return
        pairs = {
            (first, second) for first, second in _candidate_pairs(self.actors, ids)
            if ("road" in self.actors[first].get("lane", {}) or "road" in self.actors[second].get("lane", {}))
            and _overlap(self.actors[first], self.actors[second]) is not None
        }
        for actor_id in ids:
            actor = self.actors[actor_id]
            for other_id in actor.get("blocked_by", []):
                if other_id not in self.actors:
                    pairs.add(tuple(sorted((actor_id, other_id))))
        pairs = sorted(pairs)
        blocked = {actor_id for pair in pairs for actor_id in pair}
        for actor_id in ids:
            actor = self.actors[actor_id]
            if "road" in actor.get("lane", {}):
                if actor_id in blocked:
                    actor["blocked"] = True
                    actor["blocked_by"] = sorted(second if first == actor_id else first
                                                 for first, second in pairs if actor_id in (first, second))
                    actor["vx"] = actor["vy"] = 0.0
                else:
                    actor.pop("blocked", None)
                    actor.pop("blocked_by", None)
        self.events = [event for event in self.events if event["type"] != "blocked"]
        self.events.extend({"type": "blocked", "actors": list(pair), "reason": "unresolved_contact"} for pair in pairs)

    def refresh_external_blocks(self, source: dict[str, Any]) -> None:
        """Recheck unresolved road contact after the external player is constrained."""
        road = None
        if source.get("id") == "__player__" and "road_edge" in source and not self.paused:
            road = _player_road(source["road_edge"], self.tick)
        if not any("road" in vehicle.get("lane", {}) for vehicle in self.actors.values()):
            if road is not None:
                self.player_road = road
            return
        external = _actor(source)
        if external["id"] in self.actors:
            raise SimulationError("External actor id is already in use")
        self.actors[external["id"]] = external
        try:
            self._refresh_road_blocks()
        finally:
            del self.actors[external["id"]]
        if road is not None:
            self.player_road = road

    def _step_curve(
        self, actor: dict[str, Any], ids: list[str], stationary_ids: set[str],
        closed_ways: set[int], step: float,
    ) -> None:
        lane, curve = actor["lane"], actor["lane"]["curve"]
        progress = actor["curve_progress"]
        if progress == 1:
            actor["vx"] = actor["vy"] = 0.0
            if (actor.get("reserved") and actor.get("reservation_observer") in self.actors
                    and lane["road"]["way"] not in closed_ways and lane["transition"]["way"] not in closed_ways
                    and _curve_seam_clear(actor)):
                actor.pop("reserved")
                actor.pop("reservation_observer", None)
            return
        observer = actor.get("reservation_observer")
        observers = sorted(other for other in ids if "lane" not in self.actors[other])
        # shortcut: reserve the whole curve apart from stopped endpoints; upgrade for moving queues.
        points = (lane["start"], curve["control"], lane["end"])
        radius = math.hypot(actor["length"], actor["width"]) / 2
        clear = True
        for other_id in ids:
            if other_id == actor["id"]:
                continue
            other = self.actors[other_id]
            margin = radius + math.hypot(other["length"], other["width"]) / 2 + MAX_SPEED * TICK_SECONDS
            other_lane = other.get("lane", {})
            if (not other.get("blocked") and _connected_curves(other_lane, lane)
                    and math.hypot(actor["x"] - other["x"], actor["y"] - other["y"])
                    > margin + 2 * MAX_SPEED * step):
                continue
            if ((other_lane == lane or _same_curve_corridors(other_lane, lane))
                    and not other.get("reserved") and not other.get("blocked")
                    and other.get("curve_progress") in (0, 1)
                    and math.hypot(actor["x"] - other["x"], actor["y"] - other["y"])
                    > margin + MAX_SPEED * step):
                continue
            if (min(point[0] for point in points) - margin <= other["x"] <= max(point[0] for point in points) + margin
                    and min(point[1] for point in points) - margin <= other["y"] <= max(point[1] for point in points) + margin):
                clear = False
                break
        if (lane["road"]["way"] in closed_ways or lane["transition"]["way"] in closed_ways
                or not clear or (observer and observer not in self.actors)):
            actor["vx"] = actor["vy"] = 0.0
            return
        if not actor.get("reserved"):
            if not observers or any(other.get("reserved")
                                    and (other.get("lane") == lane
                                         or _same_curve_corridors(other.get("lane", {}), lane))
                                    for other in self.actors.values()):
                actor["vx"] = actor["vy"] = 0.0
                return
            actor["reserved"] = True
            actor["reservation_observer"] = min(stationary_ids) if stationary_ids else observers[0]
        derivative = math.hypot(*_curve_derivative(lane, progress))
        if derivative == 0:
            derivative = max(math.hypot(*_curve_derivative(lane, 0)), math.hypot(*_curve_derivative(lane, 1)))
        if not math.isfinite(derivative) or derivative <= 0:
            actor["vx"] = actor["vy"] = 0.0
            return
        speed = min(lane["speed"], math.hypot(actor["vx"], actor["vy"]) + ACCELERATION * step)
        # Bound this step locally; a whole-curve bound repeatedly drains speed on uneven curves.
        candidate = min(1.0, progress + speed * step / derivative)
        derivative = max(derivative, math.hypot(*_curve_derivative(lane, candidate)))
        next_progress = min(1.0, progress + speed * step / derivative)
        old_x, old_y = actor["x"], actor["y"]
        actor["x"], actor["y"], actor["heading"] = _curve_pose(lane, next_progress)
        actor["vx"], actor["vy"] = (actor["x"] - old_x) / step, (actor["y"] - old_y) / step
        actor["curve_progress"] = next_progress
        if next_progress == 1 and _curve_seam_clear(actor):
            actor.pop("reserved", None)
            actor.pop("reservation_observer", None)

    def _step_once(
        self, controls: dict[str, Any], stationary_ids: set[str] | None = None,
        closed_ways: set[int] | None = None, clear_motorcycles: set[str] | None = None,
    ) -> None:
        step = TICK_SECONDS / SUBSTEPS
        contacts: set[tuple[str, str]] = set()
        motorcycle_impacts: dict[str, float] = {}
        stationary_ids = stationary_ids or set()
        closed_ways = closed_ways or set()
        clear_motorcycles = clear_motorcycles or set()
        for value in controls.values():
            _controls(value)
        admissions = self._admit_birth(stationary_ids, closed_ways)
        ids = sorted(self.actors)
        actor_controls = {actor_id: _controls(controls.get(actor_id)) for actor_id in ids}
        for _ in range(SUBSTEPS):
            entry_allowed: dict[str, bool] = {}
            for actor_id in ids:
                if actor_id in stationary_ids or "lane" in self.actors[actor_id]:
                    continue
                actor = self.actors[actor_id]
                if (actor.get("motorcycle_lifecycle", {}).get("phase", "riding") != "riding"
                        or actor_id in motorcycle_impacts):
                    actor["vx"] = actor["vy"] = 0.0
                    continue
                throttle, steer = actor_controls[actor_id]
                speed = math.hypot(actor["vx"], actor["vy"])
                turn = steer * TURN_RATE * step * min(1.0, speed / 4.0)
                actor["heading"] += turn
                cosine, sine = math.cos(turn), math.sin(turn)
                vx = actor["vx"] * cosine - actor["vy"] * sine
                vy = actor["vx"] * sine + actor["vy"] * cosine
                vx += throttle * ACCELERATION * math.cos(actor["heading"]) * step
                vy += throttle * ACCELERATION * math.sin(actor["heading"]) * step
                speed = math.hypot(vx, vy)
                if speed > MAX_SPEED:
                    vx, vy = vx * MAX_SPEED / speed, vy * MAX_SPEED / speed
                actor["vx"], actor["vy"] = vx, vy
                actor["x"] += vx * step
                actor["y"] += vy * step
            lane_ids = [actor_id for actor_id in ids if "lane" in self.actors[actor_id]
                        and actor_id not in stationary_ids]
            if lane_ids:
                def lane_order(actor_id: str) -> tuple:
                    actor = self.actors[actor_id]
                    lane = actor["lane"]
                    if "curve" in lane:
                        progress = actor["curve_progress"]
                    else:
                        dx = lane["end"][0] - lane["start"][0]
                        dy = lane["end"][1] - lane["start"][1]
                        length = math.hypot(dx, dy)
                        progress = ((actor["x"] - lane["start"][0]) * dx
                                    + (actor["y"] - lane["start"][1]) * dy) / length
                    return (*lane["start"], *lane["end"], -progress, actor_id)

                lane_ids.sort(key=lane_order)
                for actor_id in lane_ids:
                    actor = self.actors[actor_id]
                    lane = actor["lane"]
                    dx = lane["end"][0] - lane["start"][0]
                    dy = lane["end"][1] - lane["start"][1]
                    length = math.hypot(dx, dy)
                    dx, dy = dx / length, dy / length
                    if (actor.get("motorcycle_lifecycle", {}).get("phase", "riding") != "riding"
                            or actor_id in motorcycle_impacts):
                        actor["vx"] = actor["vy"] = 0.0
                        continue
                    road = actor["lane"].get("road")
                    if actor.get("blocked"):
                        if (any(other_id not in self.actors for other_id in actor["blocked_by"])
                                or any(_overlap(actor, self.actors[other_id]) is not None
                                       for other_id in ids if other_id != actor_id)):
                            actor["vx"] = actor["vy"] = 0.0
                            continue
                        actor.pop("blocked", None)
                        actor.pop("blocked_by", None)
                    if "curve" in actor["lane"]:
                        self._step_curve(actor, ids, stationary_ids, closed_ways, step)
                        continue
                    lateral = abs(-(actor["x"] - lane["start"][0]) * dy
                                  + (actor["y"] - lane["start"][1]) * dx)
                    progress = (actor["x"] - lane["start"][0]) * dx + (actor["y"] - lane["start"][1]) * dy
                    transition = actor["lane"].get("transition")
                    seam = transition["at"] if transition else None
                    if actor.get("reservation_observer") and actor["reservation_observer"] not in self.actors:
                        actor["vx"] = actor["vy"] = 0.0
                        entry_allowed[actor_id] = False
                        continue
                    if transition and actor.get("reserved") and progress - actor["length"] / 2 >= seam:
                        actor.pop("reserved")
                        actor.pop("reservation_observer", None)
                    receiving_clear = True
                    if transition and "corridor" in actor["lane"]:
                        entry_allowed[actor_id] = False
                    elif transition and progress - actor["length"] / 2 < seam:
                        observers = sorted(other_id for other_id in ids if "lane" not in self.actors[other_id])
                        for other_id in ids:
                            if other_id == actor_id:
                                continue
                            other = self.actors[other_id]
                            ox, oy = other["x"] - lane["start"][0], other["y"] - lane["start"][1]
                            other_progress = ox * dx + oy * dy
                            cosine = math.cos(other["heading"]) * dx + math.sin(other["heading"]) * dy
                            sine = -math.sin(other["heading"]) * dx + math.cos(other["heading"]) * dy
                            forward = (other["length"] * abs(cosine) + other["width"] * abs(sine)) / 2
                            across = (other["length"] * abs(sine) + other["width"] * abs(cosine)) / 2
                            margin = MAX_SPEED * TICK_SECONDS
                            if (abs(-ox * dy + oy * dx) <= actor["width"] / 2 + across + margin
                                    and other_progress + forward >= seam - margin
                                    and other_progress - forward <= seam + actor["length"] + LANE_GAP + margin):
                                receiving_clear = False
                                break
                        if (not actor.get("reserved") and progress + actor["length"] / 2 <= seam + 1e-8
                                and seam - progress - actor["length"] / 2 <= LANE_GAP + actor["lane"]["speed"]**2 / (2 * LANE_BRAKING)
                                and receiving_clear and road["way"] not in closed_ways
                                and transition["way"] not in closed_ways
                                and observers
                                and not any(other.get("reserved") and other.get("lane") == actor["lane"]
                                            for other in self.actors.values())):
                            actor["reserved"] = True
                            actor["reservation_observer"] = (min(stationary_ids) if stationary_ids else observers[0])
                        entry_allowed[actor_id] = bool(actor.get("reserved") and receiving_clear
                                                       and transition["way"] not in closed_ways)
                    closed_here = road and road["way"] in closed_ways and (not transition or progress - actor["length"] / 2 < seam)
                    closed_here = closed_here or bool(transition and transition["way"] in closed_ways
                                                       and progress + actor["length"] / 2 > seam)
                    if road and (closed_here or lateral > (road["width"] - actor["width"]) / 2):
                        actor["vx"] = actor["vy"] = 0.0
                        continue
                    available = length - progress - actor["length"] / 2
                    if transition and progress - actor["length"] / 2 < seam and not entry_allowed.get(actor_id):
                        available = min(available, seam - progress - actor["length"] / 2)
                    if transition and actor.get("reserved") and not entry_allowed.get(actor_id, True):
                        available = 0
                    for other_id in ids:
                        if other_id == actor_id:
                            continue
                        other = self.actors[other_id]
                        ox, oy = other["x"] - actor["x"], other["y"] - actor["y"]
                        ahead = ox * dx + oy * dy
                        if ahead <= 0:
                            continue
                        cosine = math.cos(other["heading"]) * dx + math.sin(other["heading"]) * dy
                        sine = -math.sin(other["heading"]) * dx + math.cos(other["heading"]) * dy
                        forward_extent = (other["length"] * abs(cosine) + other["width"] * abs(sine)) / 2
                        lateral_extent = (other["length"] * abs(sine) + other["width"] * abs(cosine)) / 2
                        if abs(-ox * dy + oy * dx) < actor["width"] / 2 + lateral_extent:
                            available = min(available, ahead - actor["length"] / 2 - forward_extent - LANE_GAP)
                    available = max(0.0, available)
                    speed = max(0.0, actor["vx"] * dx + actor["vy"] * dy)
                    target = min(actor["lane"]["speed"], math.sqrt(2 * LANE_BRAKING * available))
                    speed = max(target, speed - LANE_BRAKING * step) if speed > target else min(target, speed + ACCELERATION * step)
                    # Emergency clamp avoids crossing an obstruction but is not physical braking.
                    distance = min(speed * step, available)
                    speed = distance / step
                    if "corridor" in actor["lane"]:
                        move_x, move_y = _bounded_shift(actor, distance * dx, distance * dy, closed_ways, False)
                    else:
                        actor["heading"] = math.atan2(dy, dx)
                        move_x, move_y = distance * dx, distance * dy
                    actor["vx"], actor["vy"] = speed * dx, speed * dy
                    if "corridor" in actor["lane"]:
                        actor["vx"], actor["vy"] = move_x / step, move_y / step
                    actor["x"] += move_x
                    actor["y"] += move_y
            for _ in range(2):
                for first_id, second_id in _candidate_pairs(self.actors, ids):
                    first, second = self.actors[first_id], self.actors[second_id]
                    collision = _overlap(first, second)
                    if collision is None:
                        continue
                    penetration, nx, ny = collision
                    contacts.add((first_id, second_id))
                    inverse_first, inverse_second = 1 / first["mass"], 1 / second["mass"]
                    inverse_total = inverse_first + inverse_second
                    correction = (penetration + CONTACT_SLOP) / inverse_total
                    if "road" not in first.get("lane", {}) and "road" not in second.get("lane", {}):
                        first["x"] -= nx * correction * inverse_first
                        first["y"] -= ny * correction * inverse_first
                        second["x"] += nx * correction * inverse_second
                        second["y"] += ny * correction * inverse_second
                    else:
                        first_x, first_y = _bounded_shift(first, -nx * correction * inverse_first, -ny * correction * inverse_first, closed_ways, entry_allowed.get(first_id, False))
                        second_x, second_y = _bounded_shift(second, nx * correction * inverse_second, ny * correction * inverse_second, closed_ways, entry_allowed.get(second_id, False))
                        first["x"] += first_x
                        first["y"] += first_y
                        second["x"] += second_x
                        second["y"] += second_y
                        remaining = penetration + CONTACT_SLOP + first_x * nx + first_y * ny - second_x * nx - second_y * ny
                        for vehicle, sign in ((first, -1), (second, 1)):
                            if remaining <= 1e-12:
                                break
                            shift_x, shift_y = _bounded_shift(vehicle, sign * nx * remaining, sign * ny * remaining, closed_ways, entry_allowed.get(vehicle["id"], False))
                            vehicle["x"] += shift_x
                            vehicle["y"] += shift_y
                            remaining -= sign * (shift_x * nx + shift_y * ny)
                    relative = (second["vx"] - first["vx"]) * nx + (second["vy"] - first["vy"]) * ny
                    if relative < 0:
                        impact = -relative
                        if impact >= FALL_IMPACT_SPEED:
                            for vehicle in (first, second):
                                if vehicle["kind"] == "motorcycle":
                                    motorcycle_impacts[vehicle["id"]] = max(
                                        impact, motorcycle_impacts.get(vehicle["id"], 0.0))
                        impulse = -(1 + RESTITUTION) * relative / inverse_total
                        first["vx"] -= impulse * inverse_first * nx
                        first["vy"] -= impulse * inverse_first * ny
                        second["vx"] += impulse * inverse_second * nx
                        second["vy"] += impulse * inverse_second * ny
        for actor_id in ids:
            actor = self.actors[actor_id]
            lifecycle = actor.get("motorcycle_lifecycle")
            if lifecycle is None or actor_id in stationary_ids:
                continue
            clear = actor_id in clear_motorcycles and "__player__" in self.actors and all(
                math.hypot(other["x"] - actor["x"], other["y"] - actor["y"])
                > math.hypot(actor["length"], actor["width"]) / 2
                + math.hypot(other["length"], other["width"]) / 2 + 2 + MAX_SPEED * TICK_SECONDS
                for other_id, other in self.actors.items() if other_id != actor_id
            )
            actor["motorcycle_lifecycle"] = step_motorcycle_lifecycle(
                lifecycle, impact_speed=motorcycle_impacts.get(actor_id), clear=clear)
            if lifecycle["phase"] != "riding" or actor_id in motorcycle_impacts:
                actor["vx"] = actor["vy"] = 0.0
        self.tick += 1
        self.player_road = None
        self.events = admissions + [{"type": "contact", "actors": list(pair)} for pair in sorted(contacts)]
        self._refresh_road_blocks()

    def step_external_actor(
        self, source: dict[str, Any], controls: dict[str, Any] | None = None,
        closed_ways: set[int] | None = None, clear_motorcycles: set[str] | None = None,
    ) -> dict[str, Any]:
        """Advance once; clearance IDs require fresh, trusted whole-world checks."""
        external = _actor(source)
        player_road = _player_road(source.get("road_edge"), self.tick + 1) if external["id"] == "__player__" else None
        if external["id"] in self.actors:
            raise SimulationError("External actor id is already in use")
        if len(self.actors) > MAX_ACTORS:
            raise SimulationError(
                f"Prototype actor limit exceeded: {len(self.actors)} > {MAX_ACTORS}"
            )
        if closed_ways is not None and (
            not isinstance(closed_ways, set)
            or any(isinstance(way, bool) or not isinstance(way, int) or not 1 <= way <= 2**53 - 1 for way in closed_ways)
        ):
            raise SimulationError("Closed ways must be a set of positive integer ids")
        if clear_motorcycles is not None and (
            not isinstance(clear_motorcycles, set)
            or any(not isinstance(actor_id, str) or actor_id not in self.actors
                   or self.actors[actor_id]["kind"] != "motorcycle" for actor_id in clear_motorcycles)
        ):
            raise SimulationError("Clearance requires known motorcycle ids")
        if self.paused:
            return _snapshot_actor(external)
        start = external["x"], external["y"]
        self.actors[external["id"]] = external
        try:
            self._step_once(controls or {}, {external["id"]}, closed_ways, clear_motorcycles)
            correction_x = external["x"] - start[0]
            correction_y = external["y"] - start[1]
            correction = math.hypot(correction_x, correction_y)
            if correction > MAX_PLAYER_CORRECTION:
                scale = MAX_PLAYER_CORRECTION / correction
                external["x"] = start[0] + correction_x * scale
                external["y"] = start[1] + correction_y * scale
            self._refresh_road_blocks()
            self.player_road = player_road
            return _snapshot_actor(external)
        finally:
            del self.actors[external["id"]]

    def execute(self, command: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(command, dict):
            raise SimulationError("Command must be an object")
        seq = command.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int) or not 1 <= seq <= 2**53 - 1:
            raise SimulationError("Command sequence must be a positive integer")
        signature = _canonical(command)
        if seq <= self.last_seq:
            cached = self.history.get(seq)
            if cached is None:
                raise SimulationError("Command is older than the replay window")
            if cached[0] != signature:
                raise SimulationError("Command sequence was reused with different content")
            return copy.deepcopy(cached[1])
        if seq != self.last_seq + 1:
            raise SimulationError(f"Expected command sequence {self.last_seq + 1}, got {seq}")
        ticks = command.get("ticks")
        if not isinstance(ticks, list) or len(ticks) > MAX_TICKS_PER_COMMAND:
            raise SimulationError(f"Command ticks must be a list of at most {MAX_TICKS_PER_COMMAND} entries")
        for controls in ticks:
            if not isinstance(controls, dict):
                raise SimulationError("Each tick must contain an actor-controls object")
            if set(controls) - self.actors.keys():
                raise SimulationError("Tick references an unknown actor")
            for actor_id, value in controls.items():
                if "lane" in self.actors[actor_id]:
                    raise SimulationError("Lane actors cannot receive controls")
                _controls(value)
        if "paused" in command:
            if not isinstance(command["paused"], bool):
                raise SimulationError("Paused state must be boolean")
        if (self.pending_birth and self.pending_birth.get("external") and ticks
                and not command.get("paused", self.paused)):
            raise SimulationError("External player pose required for admission")
        birth = None
        if "birth" in command:
            if command.get("paused", self.paused):
                raise SimulationError("Cannot schedule a birth while paused")
            if self.pending_birth is not None:
                raise SimulationError("A birth is already pending")
            birth = self._prepare_birth(command["birth"])
        start_tick = self.tick
        if "paused" in command:
            self.paused = command["paused"]
        admissions = []
        if self.paused:
            self.events = []
        else:
            for controls in ticks:
                self._step_once(controls)
                admissions.extend(event for event in self.events if event["type"] == "admission")
        if birth is not None:
            self.pending_birth = {**birth, "tick": self.tick + 1}
        self.last_seq = seq
        result = self.snapshot()
        result["ack"] = {"seq": seq, "tick_start": start_tick, "tick_end": self.tick}
        if admissions:
            result["admissions"] = copy.deepcopy(admissions)
        self.history[seq] = (signature, copy.deepcopy(result))
        while len(self.history) > REPLAY_WINDOW:
            self.history.popitem(last=False)
        return result