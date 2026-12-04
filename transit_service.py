"""Internal fixed-tick transit service over validated route-package paths.

Headway, dwell, and running speed are gameplay estimates, not a published
Transport Department timetable. Passenger loads are deterministic gameplay
estimates, not observed demand or verified vehicle capacities. This prototype
is not connected to live traffic.
"""

from __future__ import annotations

from bisect import bisect_right
import hashlib
import json
import math


TICKS_PER_SECOND = 60
ESTIMATED_MIDNIGHT_HEADWAY_SECONDS = 15 * 60
ESTIMATED_STOP_DWELL_SECONDS = 20
ESTIMATED_CRUISE_SPEED_MPS = 8.0
ESTIMATED_BOARDING_DEMAND_PER_STOP = 8
ESTIMATED_PASSENGER_CAPACITY_BY_MODE = {"bus": 40, "gmb": 16}
MAX_SERVICE_ROUTES = 8
MAX_ACTIVE_VEHICLES = 16
MAX_ROUTE_VERTICES = 10_000
MAX_ROUTE_STOPS = 2_000
MAX_ROUTE_LENGTH_M = 120_000
MAX_TICKS_PER_ADVANCE = 100_000
MAX_RECORDED_EVENTS = 256
_EPSILON = 1e-7


class TransitServiceError(ValueError):
    """Raised when a route package or service command violates its contract."""


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TransitServiceError(f"{label} must be finite")
    try:
        result = float(value)
    except OverflowError as error:
        raise TransitServiceError(f"{label} must be finite") from error
    if not math.isfinite(result):
        raise TransitServiceError(f"{label} must be finite")
    return result


def _route_key(value):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise TransitServiceError("Route keys must be (mode, route_id, direction)")
    mode, route_id, direction = value
    if mode not in ("bus", "gmb"):
        raise TransitServiceError("Only validated bus and GMB routes can be serviced")
    for label, item in (("route_id", route_id), ("direction", direction)):
        if (isinstance(item, bool) or not isinstance(item, (str, int))
                or item == "" or (isinstance(item, str) and "\0" in item)):
            raise TransitServiceError(f"Route {label} is invalid")
    return mode, route_id, direction


def _scope_key(value):
    if not isinstance(value, dict):
        raise TransitServiceError("Package selected route must be an object")
    return _route_key((value.get("mode"), value.get("route_id"), value.get("direction")))


def _validate_package_version(package):
    version = package.get("version")
    if not isinstance(version, str) or not version:
        raise TransitServiceError("Validated package is missing its version hash")
    content = {key: value for key, value in package.items() if key != "version"}
    try:
        canonical = json.dumps(content, sort_keys=True, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as error:
        raise TransitServiceError("Package content cannot be hashed") from error
    expected = hashlib.sha256(canonical).hexdigest()
    if version != expected:
        raise TransitServiceError("Package version hash mismatch")


def _route(source, key):
    path = source.get("path")
    if not isinstance(path, list) or not 2 <= len(path) <= MAX_ROUTE_VERTICES:
        raise TransitServiceError(f"Route {key} has an invalid path")
    points = []
    chainages = [0.0]
    for point in path:
        if not isinstance(point, list) or len(point) != 2:
            raise TransitServiceError(f"Route {key} has an invalid coordinate")
        points.append((_number(point[0], "Route x"), _number(point[1], "Route y")))
        if len(points) > 1:
            segment = math.dist(points[-2], points[-1])
            if not math.isfinite(segment):
                raise TransitServiceError(f"Route {key} has an invalid segment")
            chainages.append(chainages[-1] + segment)
    length = chainages[-1]
    if not 0 < length <= MAX_ROUTE_LENGTH_M:
        raise TransitServiceError(f"Route {key} length is out of bounds")

    stops = source.get("stops")
    if not isinstance(stops, list) or not 1 <= len(stops) <= MAX_ROUTE_STOPS:
        raise TransitServiceError(f"Route {key} has invalid stops")
    normalized_stops = []
    previous_distance = -math.inf
    for sequence, stop in enumerate(stops, 1):
        if (not isinstance(stop, dict) or type(stop.get("stop_sequence")) is not int
                or stop["stop_sequence"] != sequence):
            raise TransitServiceError(f"Route {key} stop order is invalid")
        stop_id = stop.get("stop_id")
        if (isinstance(stop_id, bool) or not isinstance(stop_id, (int, str))
                or stop_id == ""):
            raise TransitServiceError(f"Route {key} has an invalid stop id")
        distance = _number(stop.get("distance_m"), "Stop distance")
        if (distance < -_EPSILON or distance > length + _EPSILON
                or distance <= previous_distance):
            raise TransitServiceError(f"Route {key} stop chainage is invalid")
        normalized_stops.append({
            "stop_id": stop_id,
            "stop_sequence": sequence,
            "distance_m": min(length, max(0.0, distance)),
        })
        previous_distance = distance

    portals = source.get("portals")
    if not isinstance(portals, list):
        raise TransitServiceError(f"Route {key} has invalid portals")
    normalized_portals = []
    previous_distance = -math.inf
    for portal in portals:
        if not isinstance(portal, dict) or portal.get("kind") not in ("entry", "exit"):
            raise TransitServiceError(f"Route {key} has an invalid portal")
        distance = _number(portal.get("distance_m"), "Portal distance")
        if (distance < -_EPSILON or distance > length + _EPSILON
                or distance <= previous_distance):
            raise TransitServiceError(f"Route {key} portal order is invalid")
        normalized_portals.append({
            "kind": portal["kind"],
            "distance_m": min(length, max(0.0, distance)),
        })
        previous_distance = distance

    sections = source.get("district_sections")
    if not isinstance(sections, list) or not sections:
        raise TransitServiceError(f"Route {key} has invalid district sections")
    normalized_sections = []
    previous_end = -math.inf
    for section in sections:
        if not isinstance(section, dict):
            raise TransitServiceError(f"Route {key} has an invalid district section")
        start = _number(section.get("start_m"), "District section start")
        end = _number(section.get("end_m"), "District section end")
        if (start < -_EPSILON or end > length + _EPSILON
                or start >= end or start < previous_end - _EPSILON):
            raise TransitServiceError(f"Route {key} district sections are out of order")
        normalized_sections.append((max(0.0, start), min(length, end)))
        previous_end = end

    return {
        "key": key,
        "points": points,
        "chainages": chainages,
        "length": length,
        "stops": normalized_stops,
        "stop_distances": [stop["distance_m"] for stop in normalized_stops],
        "portals": normalized_portals,
        "portal_distances": [portal["distance_m"] for portal in normalized_portals],
        "sections": normalized_sections,
    }


def _point_at(route, distance):
    if distance <= 0:
        return route["points"][0]
    if distance >= route["length"]:
        return route["points"][-1]
    index = bisect_right(route["chainages"], distance) - 1
    start, end = route["chainages"][index:index + 2]
    if end <= start:
        return route["points"][index + 1]
    ratio = (distance - start) / (end - start)
    first, second = route["points"][index:index + 2]
    return (
        first[0] + (second[0] - first[0]) * ratio,
        first[1] + (second[1] - first[1]) * ratio,
    )


def _in_district(route, distance):
    return any(start - _EPSILON <= distance <= end + _EPSILON
               for start, end in route["sections"])


class TransitService:
    """Deterministic midnight departures for an explicit, bounded route subset."""

    def __init__(self, package, route_keys):
        if (not isinstance(package, dict)
                or type(package.get("schema_version")) is not int
                or package["schema_version"] != 1):
            raise TransitServiceError("A schema-v1 validated route package is required")
        _validate_package_version(package)
        scope = package.get("route_scope")
        if not isinstance(scope, dict) or scope.get("kind") != "explicit":
            raise TransitServiceError("An explicitly scoped validated package is required")
        approved_routes = scope.get("selected_routes")
        if not isinstance(approved_routes, list):
            raise TransitServiceError("Package scope must list selected routes")
        approved = {_scope_key(key) for key in approved_routes}
        if len(approved) != len(approved_routes):
            raise TransitServiceError("Package scope contains duplicate routes")

        if not isinstance(route_keys, list) or not 1 <= len(route_keys) <= MAX_SERVICE_ROUTES:
            raise TransitServiceError(
                f"Select between 1 and {MAX_SERVICE_ROUTES} routes for this prototype")
        keys = [_route_key(key) for key in route_keys]
        if len(set(keys)) != len(keys):
            raise TransitServiceError("Duplicate service route key")
        if any(key not in approved for key in keys):
            raise TransitServiceError("Service route is not approved by the package scope")

        package_routes = package.get("routes")
        if not isinstance(package_routes, list):
            raise TransitServiceError("Package routes must be a list")
        source_routes = {}
        for item in package_routes:
            if not isinstance(item, dict):
                raise TransitServiceError("Package route entry must be an object")
            key = _route_key((item.get("mode"), item.get("route_id"), item.get("direction")))
            if key in source_routes:
                raise TransitServiceError(f"Duplicate route in package: {key}")
            source_routes[key] = item
        missing = [key for key in keys if key not in source_routes]
        if missing:
            raise TransitServiceError(f"Package route data missing: {missing[0]}")

        self.routes = {
            key: _route(source_routes[key], key)
            for key in sorted(keys, key=lambda value: json.dumps(value, ensure_ascii=False))
        }
        self.tick = 0
        self.paused = False
        self.vehicles = {}
        self.events = []
        self.next_departure_tick = {key: 0 for key in self.routes}
        self.departure_index = {key: 0 for key in self.routes}
        self._dispatch_due()

    def _emit(self, event_type, vehicle=None, **details):
        event = {"type": event_type, "tick": self.tick, **details}
        if vehicle is not None:
            event.update({
                "vehicle_id": vehicle["id"],
                "mode": vehicle["mode"],
                "route_id": vehicle["route_id"],
                "direction": vehicle["direction"],
            })
        self.events.append(event)
        if len(self.events) > MAX_RECORDED_EVENTS:
            del self.events[:len(self.events) - MAX_RECORDED_EVENTS]

    def _new_vehicle(self, key, departure_index):
        route = self.routes[key]
        vehicle_id = json.dumps([*key, departure_index], separators=(",", ":"),
                                ensure_ascii=False)
        distance = 0.0
        x, y = _point_at(route, distance)
        return {
            "id": vehicle_id,
            "mode": key[0],
            "route_id": key[1],
            "direction": key[2],
            "distance_m": distance,
            "x": x,
            "y": y,
            "status": "moving",
            "dwell_ticks_remaining": 0,
            "estimated_onboard_passengers": 0,
            "estimated_passenger_capacity": ESTIMATED_PASSENGER_CAPACITY_BY_MODE[key[0]],
            "next_stop": 0,
            "next_portal": bisect_right(route["portal_distances"], _EPSILON),
            "in_district": _in_district(route, distance),
        }

    def _exchange_passengers(self, vehicle, route, stop):
        onboard = vehicle["estimated_onboard_passengers"]
        capacity = vehicle["estimated_passenger_capacity"]
        terminal = stop["stop_sequence"] == len(route["stops"])
        alighted = onboard if terminal else min(onboard, (onboard + 2) // 3)
        remaining = onboard - alighted
        boarded = 0 if terminal else min(
            ESTIMATED_BOARDING_DEMAND_PER_STOP, capacity - remaining)
        vehicle["estimated_onboard_passengers"] = remaining + boarded
        self._emit(
            "passenger_exchange", vehicle,
            stop_id=stop["stop_id"],
            stop_sequence=stop["stop_sequence"],
            estimated_boarded=boarded,
            estimated_alighted=alighted,
            estimated_onboard_passengers=vehicle["estimated_onboard_passengers"],
            estimated_passenger_capacity=capacity,
        )

    def _dispatch_due(self):
        headway_ticks = ESTIMATED_MIDNIGHT_HEADWAY_SECONDS * TICKS_PER_SECOND
        for key in self.routes:
            if self.tick < self.next_departure_tick[key]:
                continue
            departure_index = self.departure_index[key]
            self.departure_index[key] += 1
            self.next_departure_tick[key] += headway_ticks
            if len(self.vehicles) >= MAX_ACTIVE_VEHICLES:
                self._emit("departure_skipped", mode=key[0], route_id=key[1],
                           direction=key[2], reason="active_vehicle_cap")
                continue
            vehicle = self._new_vehicle(key, departure_index)
            self.vehicles[vehicle["id"]] = vehicle
            self._emit("departure", vehicle)

    def _step_vehicle(self, vehicle):
        if vehicle["dwell_ticks_remaining"]:
            vehicle["dwell_ticks_remaining"] -= 1
            if not vehicle["dwell_ticks_remaining"]:
                vehicle["status"] = "moving"
            return False

        route = self.routes[(vehicle["mode"], vehicle["route_id"], vehicle["direction"])]
        target = min(route["length"],
                     vehicle["distance_m"] + ESTIMATED_CRUISE_SPEED_MPS / TICKS_PER_SECOND)
        while True:
            stop_distance = (
                route["stop_distances"][vehicle["next_stop"]]
                if vehicle["next_stop"] < len(route["stops"]) else math.inf
            )
            portal_distance = (
                route["portal_distances"][vehicle["next_portal"]]
                if vehicle["next_portal"] < len(route["portals"]) else math.inf
            )
            if min(stop_distance, portal_distance) > target + _EPSILON:
                break
            if portal_distance <= stop_distance:
                portal = route["portals"][vehicle["next_portal"]]
                vehicle["next_portal"] += 1
                vehicle["distance_m"] = portal["distance_m"]
                vehicle["in_district"] = portal["kind"] == "entry"
                vehicle["x"], vehicle["y"] = _point_at(route, vehicle["distance_m"])
                self._emit("portal", vehicle, portal=portal["kind"],
                           distance_m=vehicle["distance_m"])
                continue
            stop = route["stops"][vehicle["next_stop"]]
            vehicle["next_stop"] += 1
            vehicle["distance_m"] = stop["distance_m"]
            vehicle["x"], vehicle["y"] = _point_at(route, vehicle["distance_m"])
            vehicle["status"] = "dwelling"
            vehicle["dwell_ticks_remaining"] = (
                ESTIMATED_STOP_DWELL_SECONDS * TICKS_PER_SECOND
            )
            self._emit("stop_arrival", vehicle, stop_id=stop["stop_id"],
                       stop_sequence=stop["stop_sequence"],
                       estimated_onboard_passengers=vehicle["estimated_onboard_passengers"],
                       estimated_passenger_capacity=vehicle["estimated_passenger_capacity"])
            self._exchange_passengers(vehicle, route, stop)
            return False

        vehicle["distance_m"] = target
        vehicle["x"], vehicle["y"] = _point_at(route, target)
        vehicle["in_district"] = _in_district(route, target)
        if target >= route["length"] - _EPSILON:
            self._emit("trip_complete", vehicle)
            return True
        return False

    def advance(self, ticks):
        if (isinstance(ticks, bool) or not isinstance(ticks, int)
                or not 0 <= ticks <= MAX_TICKS_PER_ADVANCE):
            raise TransitServiceError(
                f"Advance ticks must be an integer from 0 to {MAX_TICKS_PER_ADVANCE}")
        if self.paused:
            return self.snapshot()
        for _ in range(ticks):
            self.tick += 1
            for vehicle_id in sorted(tuple(self.vehicles)):
                vehicle = self.vehicles[vehicle_id]
                if self._step_vehicle(vehicle):
                    del self.vehicles[vehicle_id]
            self._dispatch_due()
        return self.snapshot()

    def pause(self):
        self.paused = True
        return self.snapshot()

    def resume(self):
        self.paused = False
        return self.snapshot()

    def snapshot(self):
        estimates = {
            "basis": "game_estimate_not_published_schedule",
            "published_schedule": False,
            "start": "midnight_tick_zero",
            "headway_seconds": ESTIMATED_MIDNIGHT_HEADWAY_SECONDS,
            "dwell_seconds": ESTIMATED_STOP_DWELL_SECONDS,
            "cruise_speed_mps": ESTIMATED_CRUISE_SPEED_MPS,
            "passenger_model": "deterministic_game_estimate_not_observed_demand",
            "boarding_demand_per_nonterminal_stop": ESTIMATED_BOARDING_DEMAND_PER_STOP,
            "alighting_rule": (
                "ceil_one_third_at_intermediate_stops_all_at_final_stop"),
            "passenger_capacity_by_mode": dict(ESTIMATED_PASSENGER_CAPACITY_BY_MODE),
            "capacity_basis": "game_estimate_not_verified_vehicle_capacity",
        }
        return {
            "tick": self.tick,
            "paused": self.paused,
            "estimates": estimates,
            "routes": [
                {"mode": mode, "route_id": route_id, "direction": direction}
                for mode, route_id, direction in self.routes
            ],
            "vehicles": [
                {key: value for key, value in vehicle.items()
                 if key not in ("next_stop", "next_portal")}
                for _, vehicle in sorted(self.vehicles.items())
            ],
            "events": [dict(event) for event in self.events],
            "next_departure_ticks": [
                {"mode": key[0], "route_id": key[1], "direction": key[2],
                 "tick": self.next_departure_tick[key]}
                for key in self.routes
            ],
        }
