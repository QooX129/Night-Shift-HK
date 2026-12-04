"""Session rules. Browser movement is an arcade simulation, not anti-cheat."""

from dataclasses import dataclass, field, replace
from collections.abc import Iterator
from copy import deepcopy
import json
import logging
import math
import random
import time
from uuid import uuid4

from roads import DRIVING, Edge, Point, RoadMap, project
from transport_simulation import LANE_GAP, MAX_ACTORS, MAX_TICKS_PER_COMMAND, TRAFFIC_ARCHETYPE_DIMENSIONS, SimulationError, TransportSimulation, birth_clearance_blocked
from pedestrians import CITIZEN_CELL_SIZE, Sidewalks, advance_walk, path_distance, path_pose, segment_distance
from passenger_profiles import PassengerTraits, generate_passenger
from taxi_bays import TaxiQueue, DEPARTURE_SECONDS, QUEUE_SPACING, point_in_bay, taxi_overlap
from stand_queues import BOARDING_SECONDS, GROUP_MEMBER_DELAY, MEMBER_SPACING, WALK_SPEED, StandPassenger, StandQueue, stand_layout
from travel_time_congestion import TravelTimeCongestion
from walking_network import CROSSINGS_FILE, WalkingNetwork, pedestrian_green

CITIZEN_RADIUS = 220
CITIZEN_SPAWN_INTERVAL = 0.5
# Keep the preload edge beyond the 2D fade and normal 3D fog while driving.
CITIZEN_PRELOAD_RADIUS = 400
CITIZEN_HAIL_PROBABILITY = 0.04
CITIZEN_TWO_LUGGAGE_HAIL_PROBABILITY = 0.20
CITIZEN_HAIL_COOLDOWN = 300
CITIZEN_HAIL_DISTANCE = 80
CITIZEN_HAIL_DURATION = (45, 120)
PEDESTRIAN_COLLISION_RADIUS = .35
RIVAL_TAXI_CAPACITY = 72
RIVAL_TAXI_SPEED = 9.0
RIVAL_TAXI_ACCELERATION = 3.0
RIVAL_TAXI_STAND_SPEED = 3.0
RIVAL_TAXI_STEP = .1
RIVAL_HAIL_RETRY_SECONDS = 5
CONGESTION_ROUTE_REFRESH_SECONDS = 10
METER_BASE_DISTANCE = 500
METER_INCREMENT_DISTANCE = 200
METER_WAIT_SECONDS = 60
STOP_ENDPOINT_CLEARANCE = 5
FLYOVER_CLEARANCE = 30
PLACE_STOP_RADIUS = 100
TAXI_STAND_STOP_RADIUS = 30
MAPPED_STOP_CLEARANCE = 10
INTERNAL_POPULATION_INTERVAL_TICKS = 300
INTERNAL_POPULATION_SCAN_LIMIT = 32
INTERNAL_POPULATION_MAX_PAIR_LENGTH = 150.0
INTERNAL_POPULATION_CAP = 48
INTERNAL_POPULATION_FLEET = (
    ("taxi", 1500), ("hatchback", 1200), ("sedan", 1200), ("van", 1500),
    ("bus", 9000), ("green_minibus", 3000), ("red_minibus", 3000), ("motorcycle", 200),
)

logger = logging.getLogger(__name__)

ROAD_POPULARITY = {
    "primary": 1.6,
    "secondary": 1.4,
    "tertiary": 1.2,
    "residential": 1.0,
    "unclassified": 1.0,
    "living_street": 0.9,
}


def urban_meter(units: float) -> float:
    increments = max(0, math.floor(units + 1e-9))
    return (290 + min(increments, 35) * 21 + max(0, increments - 35) * 14) / 10


def initial_drive_state() -> dict[str, float | bool]:
    return {
        "slip": 0.0, "grip": 1.0, "drift_entry": 0.0, "handbrake_down": False,
        "brake_time": 0.0, "steering_input": 0.0, "steering_target": 0.0,
        "steering_start": 0.0, "steering_elapsed": 0.0,
    }


class RuleError(ValueError):
    pass


class MovementBoundaryError(RuleError):
    def __init__(self, point: Point, heading: float, edge: str, trail_index: int):
        super().__init__("The taxi footprint must remain on a connected road.")
        self.sample = {
            "x": point[0],
            "y": point[1],
            "heading": heading,
            "edge": edge,
            "trail_index": trail_index,
        }


class NoReachableTrip(RuleError):
    pass


@dataclass(frozen=True)
class Stop:
    id: str
    name: str
    zh: str
    edge: str
    point: Point
    popularity: float = 1.0
    anchor: Point | None = None
    radius: float | None = None
    group: str | None = None
    fixed: bool = False


@dataclass
class Order:
    id: str
    pickup: str
    destination: str
    passenger: dict[str, str]
    fare: float
    expires: float
    source: str = "phone"
    deadline: float | None = None
    pickup_point: Point | None = None
    destination_point: Point | None = None
    customer_point: Point | None = None
    traits: PassengerTraits = field(default_factory=PassengerTraits)
    route: list[str] | None = None
    route_key: tuple | None = None
    members: list[StandPassenger] = field(default_factory=list)

    @property
    def charges(self) -> dict:
        charges = self.traits.charges(self.source)
        if self.members:
            member_charges = [member.traits.charges("street") for member in self.members]
            for kind in ("luggage", "animal"):
                charges[kind] = sum(member[kind] for member in member_charges)
        return charges

    @property
    def extra_fare(self) -> int:
        return sum(self.charges.values())


@dataclass
class Citizen:
    id: str
    stop: str
    fraction: float
    direction: int
    passenger: dict[str, str]
    expires: float
    hailing: bool
    approached: bool = False
    path: tuple[Point, ...] = ()
    distance: float = 0
    speed: float = 1.1
    side: int = 1
    next_hail: float = 0
    seeking_curb: bool = False
    hail_until: float | None = None
    resume_walk: tuple[tuple[Point, ...], float, int] | None = None
    returning_to_walk: bool = False
    path_length: float = 0
    traits: PassengerTraits = field(default_factory=PassengerTraits)
    cell: tuple[int, int] | None = None
    walk_link: int | None = None
    walk_origin: int | None = None
    walk_next: int | None = None
    walk_home: Point | None = None
    walk_lane: float = 0
    walk_turns: int = 0
    waiting: bool = False
    traffic_waiting: bool = False
    hit: dict | None = None
    retreating: bool = False
    claimed_by: str | None = None
    claim_tick: int | None = None


@dataclass
class RivalTaxi:
    id: str
    edge: str
    point: Point
    heading: float
    fraction: float
    history: tuple[int, ...]
    target_stop: str
    target_point: Point
    route: list[str]
    target_fraction: float
    route_index: int = 0
    speed: float = 0
    phase: str = "occupied"
    passenger_count: int = 0
    citizen_id: str | None = None
    boarding_until: float | None = None
    claim_tick: int | None = None
    retry_at: float = 0
    hail_retries: dict[str, float] = field(default_factory=dict)


@dataclass
class Session:
    id: str
    point: Point
    heading: float
    edge: str
    history: tuple[int, ...]
    speed: float = 0
    pedestrian_collision: bool = False
    paused: bool = True
    elapsed: float = 0
    fuel: float = 100
    money: float = 120
    trips: int = 0
    upgrades: list[str] = field(default_factory=list)
    phase: str = "available"
    pickup: str = ""
    destination: str = ""
    pickup_point: Point | None = None
    destination_point: Point | None = None
    passenger: dict[str, str] = field(init=False)
    fare: float = 0
    extra_fare: int = 0
    traits: PassengerTraits = field(default_factory=PassengerTraits)
    input_tick: int = 0
    drive_state: dict[str, float | bool] = field(default_factory=initial_drive_state)
    meter_distance: float = 0
    meter_units: float = 0
    seq: int = 0
    last_seen: float = field(default_factory=time.monotonic)
    last_response: dict | None = None
    last_request: tuple | None = None
    closed: set[int] = field(default_factory=set)
    incident: int = 0
    selected_exit: str | None = None
    selected_junction: str | None = None
    warning: str = ""
    route: list[str] | None = None
    route_key: tuple | None = None
    route_point: Point | None = None
    dialogue: str = "welcome"
    offers: list[Order] = field(default_factory=list)
    queue: list[Order] = field(default_factory=list)
    order: Order | None = None
    citizens: list[Citizen] = field(default_factory=list)
    citizen_cells: dict[tuple[int, int], list[Citizen | None]] = field(default_factory=dict)
    active_citizen_cells: set[tuple[int, int]] = field(default_factory=set)
    citizen_cell_updated: dict[tuple[int, int], float] = field(default_factory=dict)
    rng: random.Random = field(default_factory=random.Random)
    # Stand arrivals must not perturb street-hail or order randomness.
    stand_rng: random.Random = field(default_factory=random.Random)
    next_offer: float = 0
    next_citizen: float = 0
    boarding: dict | None = None
    cancelled_orders: int = 0
    last_boundary_log: float = -math.inf
    boundary_logs_suppressed: int = 0
    taxi_queues: dict[str, TaxiQueue] = field(default_factory=dict)
    stand_queues: dict[str, StandQueue] = field(default_factory=dict)
    taxi_queue: str | None = None
    rival_taxis: dict[str, RivalTaxi] = field(default_factory=dict)
    rival_trips: dict[str, dict] = field(default_factory=dict)
    rival_rng: random.Random = field(default_factory=random.Random)
    rival_reservations: dict[str, tuple[float, str]] = field(default_factory=dict)
    transport: TransportSimulation = field(default_factory=TransportSimulation)
    _synthetic_birth: dict | None = None
    _population_next_tick: int = 0
    _population_birth_number: int = 0
    _population_fleet_index: int = 0
    _population_fleet_scanned: int = 0
    _population_scan_cursor: int = 0
    travel_times: TravelTimeCongestion = field(default_factory=TravelTimeCongestion)
    _traffic_waits: dict[str, tuple[str, bool]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.passenger = generate_passenger(self.rng)


class Game:
    def __init__(self, roads: RoadMap):
        self.roads = roads
        self._travel_time_integration_enabled = False
        self._synthetic_transport_prototype_enabled = False
        self._road_population_prototype_enabled = False
        self._traffic_wait_corridors: dict[tuple, bool] = {}
        self._road_population_candidates: tuple[tuple[str, str], ...] | None = None
        prepared = WalkingNetwork.load(roads)
        self.sidewalks = Sidewalks(roads, prepared.paths if prepared else None)
        self.walking = prepared or WalkingNetwork.build(
            roads, self.sidewalks, json.loads(CROSSINGS_FILE.read_text(encoding="utf-8"))["crossings"])
        self.sessions: dict[str, Session] = {}
        self.flyover_edges = [
            edge
            for edge in roads.edges.values()
            if edge.tunnel == "no"
            and (
                edge.bridge != "no"
                or (edge.layer != "0" and not edge.layer.startswith("-"))
            )
        ]
        self.flyover_grid: dict[tuple[int, int], list[Edge]] = {}
        for edge in self.flyover_edges:
            a, b = roads.nodes[edge.a], roads.nodes[edge.b]
            for x in range(
                math.floor((min(a[0], b[0]) - FLYOVER_CLEARANCE) / 100),
                math.floor((max(a[0], b[0]) + FLYOVER_CLEARANCE) / 100) + 1,
            ):
                for y in range(
                    math.floor((min(a[1], b[1]) - FLYOVER_CLEARANCE) / 100),
                    math.floor((max(a[1], b[1]) + FLYOVER_CLEARANCE) / 100) + 1,
                ):
                    self.flyover_grid.setdefault((x, y), []).append(edge)
        self.street_edges = [
            edge
            for edge in roads.edges.values()
            if not edge.wrongway
            and not edge.restricted
            and edge.way not in roads.no_stopping_ways
            and edge.length >= 30
            and edge.layer == "0"
            and edge.bridge == "no"
            and edge.tunnel == "no"
            and edge.kind
            not in {
                "service",
                "motorway",
                "trunk",
                "motorway_link",
                "trunk_link",
                "primary_link",
                "secondary_link",
                "tertiary_link",
            }
        ]
        anchors = [
            ("market", "Near Yau Ma Tei market", "油麻地街市附近", 22.3102, 114.1702),
            ("temple", "Near Temple Street", "廟街附近", 22.3075, 114.1703),
            ("cinema", "Near Yau Ma Tei Theatre", "油麻地戲院附近", 22.3130, 114.1707),
            ("mongkok", "Near Mong Kok station", "旺角站附近", 22.3191, 114.1693),
            ("ladies", "Near Tung Choi Street", "通菜街附近", 22.3180, 114.1711),
            ("waterloo", "Near Waterloo Road", "窩打老道附近", 22.3135, 114.1730),
            ("depot", "Taxi rest stop", "的士休息站", 22.3105, 114.1694),
        ]
        self.stops: dict[str, Stop] = {}
        lat, lon = roads.document["origin"]
        for key, name, zh, stop_lat, stop_lon in anchors:
            x = (stop_lon - lon) * 111_320 * math.cos(math.radians(lat))
            y = (lat - stop_lat) * 111_320
            nearest = self.nearest_road_stop((x, y), PLACE_STOP_RADIUS)
            if nearest is None:
                edge = min(
                    self.street_edges,
                    key=lambda e: project((x, y), roads.nodes[e.a], roads.nodes[e.b])[
                        1
                    ],
                )
                point = self.midpoint(edge)
            else:
                edge, point, _ = nearest
            self.stops[key] = Stop(
                key,
                name,
                zh,
                edge.id,
                point,
                self.road_popularity(edge),
                anchor=(x, y),
                radius=PLACE_STOP_RADIUS,
                group=key,
            )
        self.depot = self.stops["depot"]
        for edge in self.street_edges:
            key = f"street-{edge.id}"
            self.stops[key] = Stop(
                key,
                edge.name,
                edge.zh,
                edge.id,
                self.midpoint(edge),
                self.road_popularity(edge),
                group=key,
            )
        self.street_stops = [s for s in self.stops.values() if s.id != "depot"]
        place_stops: list[Stop] = []
        place_destinations: list[Stop] = []
        for place in roads.places:
            location = tuple(place["point"])
            nearest = self.nearest_road_stop(location, PLACE_STOP_RADIUS)
            if nearest is None:
                continue
            edge, point, _ = nearest
            if any(
                s.name == f"Near {place['name']}" and math.dist(s.point, point) < 40
                for s in place_stops
            ):
                continue
            stop = Stop(
                place["id"],
                f"Near {place['name']}",
                f"{place['zh']}附近",
                edge.id,
                point,
                float(place["popularity"]),
                anchor=location,
                radius=PLACE_STOP_RADIUS,
                group=place["id"],
            )
            self.stops[stop.id] = stop
            place_stops.append(stop)
            entrances = place["parking_entrances"]
            parking_stop = None
            for index, entrance in enumerate(entrances):
                parking_location = tuple(entrance)
                nearest = self.nearest_road_stop(
                    parking_location, TAXI_STAND_STOP_RADIUS
                )
                if nearest is None:
                    continue
                parking_edge, parking_point, _ = nearest
                parking_stop = Stop(
                    f"{place['id']}:parking:{index}",
                    stop.name,
                    stop.zh,
                    parking_edge.id,
                    parking_point,
                    stop.popularity,
                    anchor=parking_location,
                    radius=TAXI_STAND_STOP_RADIUS,
                    group=place["id"],
                    fixed=True,
                )
                self.stops[parking_stop.id] = parking_stop
                break
            place_destinations.append(parking_stop or stop)
        if roads.places and not place_stops:
            logger.warning(
                "No named places are close enough to an eligible surface street"
            )
        taxi_stops = []
        self.taxi_bays = {bay["id"]: bay for bay in roads.taxi_bays}
        self.stand_layouts = {key: stand_layout(roads, self.sidewalks, bay)
                              for key, bay in self.taxi_bays.items()}
        stands = {stand["id"]: stand for stand in roads.taxi_stands}
        stands.update(self.taxi_bays)
        for taxi_stand in stands.values():
            location = tuple(taxi_stand["point"])
            if taxi_stand["id"] in self.taxi_bays:
                edge, point = roads.edges[taxi_stand["edge"]], location
            else:
                nearest = self.nearest_road_stop(location, TAXI_STAND_STOP_RADIUS)
                if nearest is None:
                    continue
                edge, point, _ = nearest
            stop = Stop(
                taxi_stand["id"],
                taxi_stand["name"],
                taxi_stand["zh"],
                edge.id,
                point,
                5.0,
                anchor=location,
                radius=TAXI_STAND_STOP_RADIUS,
                group=taxi_stand["id"],
                fixed=True,
            )
            self.stops[stop.id] = stop
            taxi_stops.append(stop)
        self.pickup_stops = [*self.street_stops, *place_stops, *taxi_stops]
        self.destination_stops = [*self.street_stops, *place_destinations]
        incident_exclusions = random.Random(29).sample(
            self.street_edges, min(96, len(self.street_edges))
        )
        self.incident_ways = sorted(
            {
                e.way
                for e in roads.edges.values()
                if e.kind == "residential"
                and e.name != "Local road"
                and e.way != roads.edges[self.depot.edge].way
                and all(stop_edge.way != e.way for stop_edge in incident_exclusions)
            }
        )

    def road_popularity(self, edge: Edge) -> float:
        return ROAD_POPULARITY.get(edge.kind, 1.0)

    def nearest_road_stop(
        self, location: Point, radius: float
    ) -> tuple[Edge, Point, float] | None:
        nearest = None
        for edge in self.street_edges:
            a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
            _, distance, fraction = project(location, a, b)
            margin = STOP_ENDPOINT_CLEARANCE / math.dist(a, b)
            fraction = max(margin, min(1 - margin, fraction))
            point = (a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction)
            distance = math.dist(location, point)
            if distance > radius or (nearest is not None and distance >= nearest[2]):
                continue
            if not self.flyover_clear(point):
                continue
            nearest = edge, point, distance
        return nearest

    def flyover_clear(self, point: Point) -> bool:
        cell = (math.floor(point[0] / 100), math.floor(point[1] / 100))
        return all(
            project(point, self.roads.nodes[edge.a], self.roads.nodes[edge.b])[1]
            >= FLYOVER_CLEARANCE
            for edge in self.flyover_grid.get(cell, [])
        ) and all(
            math.dist(point, restricted) >= MAPPED_STOP_CLEARANCE
            for restricted in self.roads.no_stopping_points
        )

    def randomized_stop_point(self, session: Session, stop: Stop) -> Point | None:
        if stop.fixed:
            return stop.point
        edge = self.roads.edges[stop.edge]
        a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
        length = math.dist(a, b)
        margin = STOP_ENDPOINT_CLEARANCE / length
        low, high = margin, 1 - margin
        if stop.anchor is not None:
            _, distance, fraction = project(stop.anchor, a, b)
            radius = stop.radius or 0
            if distance > radius:
                return None
            reach = math.sqrt(max(0, radius * radius - distance * distance)) / length
            low, high = max(low, fraction - reach), min(high, fraction + reach)
        if low > high:
            return None
        for _ in range(12):
            fraction = session.rng.uniform(low, high)
            point = (a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction)
            if self.flyover_clear(point):
                return point
        if self.flyover_clear(stop.point) and (
            stop.anchor is None
            or math.dist(stop.point, stop.anchor) <= (stop.radius or 0)
        ):
            return stop.point
        return None

    @staticmethod
    def weighted_stops(session: Session, stops: list[Stop]) -> Iterator[Stop]:
        remaining = list(stops)
        while remaining:
            index = session.rng.choices(
                range(len(remaining)),
                weights=[stop.popularity for stop in remaining],
                k=1,
            )[0]
            yield remaining.pop(index)

    def midpoint(self, edge: Edge) -> Point:
        a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
        return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)

    def create(self) -> dict:
        now = time.monotonic()
        self.sessions = {
            key: value
            for key, value in self.sessions.items()
            if now - value.last_seen < 3600
        }
        if len(self.sessions) >= 200:
            raise RuleError("The prototype is busy. Please try again later.")
        edge = self.roads.edges[self.depot.edge]
        session = Session(
            uuid4().hex, self.depot.point, self.roads.angle(edge), edge.id, (edge.way,)
        )
        session.rival_rng.seed(int(session.id[:16], 16))
        session.transport.paused = session.paused
        session.taxi_queues = {key: TaxiQueue.create(bay) for key, bay in self.taxi_bays.items()}
        session.stand_queues = {key: StandQueue.create(layout, session.stand_rng)
                               for key, layout in self.stand_layouts.items()}
        self.offer(session)
        session.next_offer = session.rng.uniform(120, 180)
        self.sync_citizens(session)
        session.next_citizen = CITIZEN_SPAWN_INTERVAL
        self.sessions[session.id] = session
        return self.snapshot(session)

    def offer(self, session: Session) -> None:
        order = self.make_order(session)
        session.offers.append(order)
        if session.phase == "available":
            self.display_order(session, session.offers[0], "available", "offer")

    def make_order(self, session: Session, pickup: Stop | None = None) -> Order:
        start_edge = self.roads.edges[session.edge]
        candidates = (
            [pickup] if pickup else self.weighted_stops(session, self.pickup_stops)
        )
        for origin in candidates:
            edge = self.roads.edges[origin.edge]
            origin_point = (
                origin.point
                if pickup or origin.group is None
                else self.randomized_stop_point(session, origin)
            )
            if origin_point is None:
                continue
            bay = self.taxi_bays.get(origin.id)
            customer_point = (None if pickup else tuple(bay["sign_point"]) if bay
                              else self.phone_customer_point(edge, origin_point))
            if not pickup and customer_point is None:
                continue
            start_route = self._route(session, start_edge, edge, session.history)
            if not start_route:
                continue
            if not pickup and len(start_route) == 1:
                taxi_fraction = project(
                    session.point, self.roads.nodes[edge.a], self.roads.nodes[edge.b]
                )[2]
                origin_fraction = project(
                    origin_point, self.roads.nodes[edge.a], self.roads.nodes[edge.b]
                )[2]
                if origin_fraction < taxi_fraction:
                    continue
            for destination in self.weighted_stops(session, self.destination_stops):
                if destination.id == origin.id or (
                    destination.group is not None and destination.group == origin.group
                ):
                    continue
                destination_point = (
                    self.randomized_stop_point(session, destination)
                    if destination.group is not None
                    else destination.point
                )
                if (
                    destination_point is None
                    or math.dist(destination_point, origin_point) < 60
                ):
                    continue
                route = self._route(
                    session, edge, self.roads.edges[destination.edge], (edge.way,)
                )
                if not route:
                    continue
                last = self.roads.edges[route[-1]]
                start = project(
                    origin_point, self.roads.nodes[edge.a], self.roads.nodes[edge.b]
                )[2]
                end = project(
                    destination_point,
                    self.roads.nodes[last.a],
                    self.roads.nodes[last.b],
                )[2]
                if len(route) == 1 and end < start:
                    continue
                start_length = math.dist(
                    self.roads.nodes[edge.a], self.roads.nodes[edge.b]
                )
                end_length = math.dist(
                    self.roads.nodes[last.a], self.roads.nodes[last.b]
                )
                if len(route) == 1:
                    distance = abs(end - start) * start_length
                else:
                    distance = (
                        (1 - start) * start_length
                        + end * end_length
                        + sum(
                            math.dist(
                                self.roads.nodes[self.roads.edges[key].a],
                                self.roads.nodes[self.roads.edges[key].b],
                            )
                            for key in route[1:-1]
                        )
                    )
                traits = PassengerTraits.generate(session.rng)
                return Order(
                    uuid4().hex,
                    origin.id,
                    destination.id,
                    generate_passenger(session.rng),
                    urban_meter(
                        max(0, distance - METER_BASE_DISTANCE)
                        / METER_INCREMENT_DISTANCE
                    )
                    + sum(traits.charges("phone").values()),
                    session.elapsed + session.rng.uniform(30, 180),
                    pickup_point=origin_point,
                    destination_point=destination_point,
                    customer_point=customer_point,
                    traits=traits,
                )
        raise NoReachableTrip(
            "No reachable passenger trip. Clear the closure or return to the depot."
        )

    def phone_customer_point(self, edge: Edge, pickup: Point) -> Point | None:
        a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
        for side, path in self.sidewalks.paths(edge):
            if side != 1:
                continue
            point = project(pickup, *path)[0]
            centre = project(point, a, b)[0]
            if math.dist(centre, pickup) < 1e-6 and self.flyover_clear(point):
                return point
        return None

    def display_order(
        self, session: Session, order: Order, phase: str, dialogue: str
    ) -> None:
        session.pickup, session.destination = order.pickup, order.destination
        session.pickup_point, session.destination_point = (
            order.pickup_point,
            order.destination_point,
        )
        session.passenger, session.fare = order.passenger, order.fare
        session.traits, session.extra_fare = order.traits, order.extra_fare
        session.phase, session.dialogue = phase, dialogue
        if phase == "pickup":
            session.route, session.route_key = order.route, order.route_key

    def activate_next(self, session: Session) -> None:
        session.order = session.queue.pop(0) if session.queue else None
        if session.order:
            self.display_order(session, session.order, "pickup", "accepted")
        else:
            session.phase, session.dialogue = "available", "offer"
            session.route_key = None
            if session.offers:
                self.display_order(session, session.offers[0], "available", "offer")

    def spawn_citizen(self, session: Session, candidates: list | None = None) -> Citizen | None:
        if candidates is None:
            candidates = self.sidewalks.nearby(session.point, CITIZEN_RADIUS)
        if not candidates:
            return None
        edge, side, path, low, high = session.rng.choices(
            candidates, weights=[high - low for _, _, _, low, high in candidates], k=1
        )[0]
        key = f"pedestrian-{edge.id}"
        if key not in self.stops:
            self.stops[key] = Stop(
                key, edge.name, edge.zh, edge.id, self.midpoint(edge)
            )
        citizen = Citizen(
            uuid4().hex,
            key,
            0.5,
            session.rng.choice([-1, 1]),
            generate_passenger(session.rng),
            session.elapsed + session.rng.uniform(80, 150),
            False,
            path=path,
            distance=session.rng.uniform(low, high),
            speed=session.rng.uniform(0.85, 1.35),
            side=side,
            traits=PassengerTraits.generate(session.rng),
            path_length=sum(math.dist(a, b) for a, b in zip(path, path[1:])),
        )
        session.citizens.append(citizen)
        location = path_pose(citizen.path, citizen.distance)
        link_index = self.walking.locate(edge.id, side, location)
        if link_index is not None:
            link = self.walking.links[link_index]
            citizen.walk_home = location
            citizen.walk_lane = random.Random(citizen.id).uniform(-1, 1)
            origin = link["a"] if citizen.direction > 0 else link["b"]
            points = self.walking.route(link_index, origin, citizen.walk_lane, self.sidewalks)
            self.set_walking_link(citizen, link_index, origin, points)
            citizen.distance = path_distance(points, location)
        return citizen

    def set_walking_link(self, citizen: Citizen, index: int, origin: int, points: tuple) -> None:
        link = self.walking.links[index]
        citizen.walk_link, citizen.walk_origin, citizen.walk_next = index, origin, None
        citizen.path, citizen.distance, citizen.direction = points, 0, 1
        citizen.path_length = sum(math.dist(a, b) for a, b in zip(points, points[1:]))
        citizen.waiting = citizen.retreating = False
        edge = self.roads.edges[link["edge"]]
        citizen.stop = f"pedestrian-{edge.id}"
        citizen.side = link["side"] or citizen.side
        if citizen.stop not in self.stops:
            self.stops[citizen.stop] = Stop(citizen.stop, edge.name, edge.zh, edge.id, self.midpoint(edge))

    def crossing_clear(self, session: Session, crossing: dict, speed: float) -> bool:
        duration = math.dist(*crossing["points"]) / speed
        if not pedestrian_green(crossing, session.elapsed, duration):
            return False
        vehicles = [
            {"point": session.point, "heading": session.heading, "edge": session.edge, "speed": abs(session.speed)},
            *({**pose, "speed": 1.5} for pose in self.taxi_queue_poses(session)),
        ]
        road = self.roads.edges[crossing["edge"]]
        crossing_height = self.roads.surface(road, tuple(crossing["point"]), 0)["height"]
        for vehicle in vehicles:
            point = tuple(vehicle["point"])
            if math.dist(point, crossing["point"]) > 120:
                continue
            edge = self.roads.edges[vehicle["edge"]]
            if abs(self.roads.surface(edge, point, vehicle["heading"])["height"] - crossing_height) > .35:
                continue
            if project(point, *crossing["points"])[1] < DRIVING["taxi_length"] / 2 + 1:
                return False
            if crossing["signalized"]:
                continue
            horizon = duration + 2
            end = (point[0] + math.cos(vehicle["heading"]) * vehicle["speed"] * horizon,
                   point[1] + math.sin(vehicle["heading"]) * vehicle["speed"] * horizon)
            if segment_distance(point, end, *crossing["points"]) < DRIVING["taxi_width"] / 2 + .5:
                return False
        return True

    def advance_walking(self, session: Session, citizen: Citizen, dt: float, catch_up: bool) -> None:
        if dt <= 0 or session.paused:
            return
        if citizen.hit:
            if session.elapsed < citizen.hit["until"]:
                citizen.waiting = True
                return
            if not citizen.retreating:
                dt = min(dt, session.elapsed - citizen.hit["until"])
            citizen.waiting = False
            citizen.retreating, citizen.direction = True, -1
        if catch_up:
            # shortcut: keep offscreen motion local; traverse fully only if remote routes affect gameplay.
            citizen.waiting, citizen.walk_next = False, None
            if citizen.hit or self.walking.links[citizen.walk_link]["kind"] == "crossing":
                citizen.distance = max(0, min(citizen.path_length,
                                             citizen.distance + citizen.direction * citizen.speed * dt))
            else:
                citizen.distance, citizen.direction = advance_walk(
                    citizen.distance, citizen.direction, citizen.speed * dt, citizen.path_length)
            return
        for _ in range(64):
            remaining = citizen.path_length - citizen.distance if citizen.direction > 0 else citizen.distance
            travel = min(remaining, citizen.speed * dt)
            if (travel > 0 and self.rival_taxis_enabled()
                    and not self.pedestrian_path_clear(
                        session, citizen, citizen.distance + travel * citizen.direction
                    )):
                citizen.traffic_waiting = True
                return
            citizen.distance += travel * citizen.direction
            dt -= travel / citizen.speed
            if remaining > travel + 1e-8:
                return
            link = self.walking.links[citizen.walk_link]
            node = (link["b"] if citizen.walk_origin == link["a"] else link["a"]) \
                if citizen.direction > 0 else citizen.walk_origin
            point = self.citizen_point(citizen)
            rng = random.Random(f"{citizen.id}:{citizen.walk_turns}")
            # Keep roaming inside the 400 m preload / 320 m fade buffer.
            options = [index for index in self.walking.adjacent[node]
                       if all(math.dist(point, citizen.walk_home) <= 70
                              for point in self.walking.links[index]["points"])]
            rng.shuffle(options)
            options.sort(key=lambda index: index == citizen.walk_link)
            if citizen.walk_next in options:
                options.remove(citizen.walk_next)
                options.insert(0, citizen.walk_next)
            selected = False
            for index in options:
                candidate = self.walking.links[index]
                lane = max(-1, min(1, citizen.walk_lane + rng.uniform(-.2, .2)))
                points = self.walking.route(index, node, lane, self.sidewalks, point)
                if points is None:
                    continue
                if candidate["kind"] == "crossing" and not self.crossing_clear(
                        session, self.walking.crossings[candidate["crossing"]], citizen.speed):
                    citizen.walk_next, citizen.waiting = index, True
                    return
                self.set_walking_link(citizen, index, node, points)
                citizen.walk_turns += 1
                citizen.walk_lane, citizen.hit = lane, None
                selected = True
                break
            if not selected:
                citizen.waiting = True
                return
            if dt <= 1e-8:
                return
        raise RuntimeError("Pedestrian walking network contains excessively short connected paths")

    def hit_crossing_citizens(self, session: Session, trail: list[Point], before: dict) -> None:
        total = sum(math.dist(a, b) for a, b in zip(trail, trail[1:]))
        if abs(session.speed) <= .5 or total <= .01:
            return
        candidates = dict(before)
        for citizen in session.citizens:
            if citizen.walk_link is not None and self.walking.links[citizen.walk_link]["kind"] == "crossing":
                candidates.setdefault(citizen.id, (citizen, self.citizen_point(citizen),
                                                   (citizen.walk_link, citizen.walk_origin, citizen.path)))
        half_length = max(0, (DRIVING["taxi_length"] - DRIVING["taxi_width"]) / 2)
        radius = DRIVING["taxi_width"] / 2 + PEDESTRIAN_COLLISION_RADIUS
        for citizen, previous, navigation in candidates.values():
            if citizen.hit or citizen.walk_link is None:
                continue
            link = self.walking.links[navigation[0]]
            point = self.citizen_point(citizen)
            height = self.roads.surface(self.roads.edges[link["edge"]], point, 0)["height"]
            car_edge = self.roads.edges[session.edge]
            closest = project(point, self.roads.nodes[car_edge.a], self.roads.nodes[car_edge.b])[0]
            car_height = self.roads.surface(car_edge, closest, session.heading)["height"]
            if abs(height - car_height) > .35:
                continue
            cursor = 0.0
            for a, b in zip(trail, trail[1:]):
                length = math.dist(a, b)
                ux, uy = ((b[0] - a[0]) / length, (b[1] - a[1]) / length) if length else (
                    math.cos(session.heading), math.sin(session.heading))
                first = tuple(previous[i] + (point[i] - previous[i]) * cursor / total - a[i]
                              for i in (0, 1))
                cursor += length
                last = tuple(previous[i] + (point[i] - previous[i]) * cursor / total - b[i]
                             for i in (0, 1))
                if segment_distance(first, last, (-ux * half_length, -uy * half_length),
                                    (ux * half_length, uy * half_length)) < radius:
                    along = project((0, 0), first, last)[2] if first != last else 0
                    fraction = (cursor - length + along * length) / total
                    impact = tuple(previous[i] + (point[i] - previous[i]) * fraction for i in (0, 1))
                    self.set_walking_link(citizen, *navigation)
                    citizen.distance = path_distance(citizen.path, impact)
                    citizen.hailing = citizen.seeking_curb = citizen.returning_to_walk = False
                    citizen.resume_walk = citizen.hail_until = None
                    citizen.hit = {"at": session.elapsed, "until": session.elapsed + 3}
                    citizen.waiting = True
                    session.pedestrian_collision = True
                    break
        if session.pedestrian_collision:
            session.speed *= .6

    def curb_point(self, stop: Stop, fraction: float | None = None) -> Point:
        edge = self.roads.edges[stop.edge]
        a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
        if fraction is None:
            fraction = project(stop.point, a, b)[2]
        angle = self.roads.angle(edge)
        offset = DRIVING["widths"].get(edge.kind, 10) / 2 + 0.8
        return (
            a[0] + (b[0] - a[0]) * fraction - math.sin(angle) * offset,
            a[1] + (b[1] - a[1]) * fraction + math.cos(angle) * offset,
        )

    def citizen_point(self, citizen: Citizen) -> Point:
        if citizen.path:
            return path_pose(citizen.path, citizen.distance)
        return self.curb_point(self.stops[citizen.stop], citizen.fraction)

    def sync_citizens(self, session: Session) -> None:
        x, y = session.point
        radius = CITIZEN_PRELOAD_RADIUS
        size = CITIZEN_CELL_SIZE
        cells = set()
        for cx in range(math.floor((x - radius) / size), math.floor((x + radius) / size) + 1):
            for cy in range(math.floor((y - radius) / size), math.floor((y + radius) / size) + 1):
                dx = max(cx * size - x, 0, x - (cx + 1) * size)
                dy = max(cy * size - y, 0, y - (cy + 1) * size)
                cell = (cx, cy)
                if dx * dx + dy * dy <= radius * radius and cell in self.sidewalks.citizen_cells:
                    cells.add(cell)
        leaving = session.active_citizen_cells - cells
        for cell in leaving:
            session.citizen_cell_updated[cell] = session.elapsed
        if leaving:
            for citizen in session.citizens:
                if citizen.cell not in leaving or citizen.claimed_by is None:
                    continue
                taxi = session.rival_taxis.get(citizen.claimed_by)
                if taxi is not None and taxi.citizen_id == citizen.id:
                    self.rival_release_hail(session, taxi)
                else:
                    logger.warning("Releasing stale rival claim on citizen %s", citizen.id)
                    citizen.claimed_by = None
                    citizen.claim_tick = None
            session.citizens = [c for c in session.citizens if c.cell not in leaving]
        deferred = set()
        for cell in sorted(cells - session.active_citizen_cells):
            first = len(session.citizens)
            candidates = [self.sidewalks.citizen_cells[cell]]
            popular = self.sidewalks.popular_citizen_cells.get(cell)
            if popular:
                candidates.append(popular)
            count = 9 if popular else 4 + sum(cell) % 2
            candidates = [candidates[index % len(candidates)] for index in range(count)]
            residents = session.citizen_cells.setdefault(cell, [None] * len(candidates))
            for index, paths in enumerate(candidates):
                citizen = residents[index]
                if citizen is None:
                    citizen = self.spawn_citizen(session, paths)
                    if citizen is None:
                        raise RuntimeError(f"No sidewalk path for citizen cell {cell}")
                    citizen.cell = cell
                    citizen.distance, citizen.direction = advance_walk(
                        citizen.distance, citizen.direction, citizen.speed * session.elapsed, citizen.path_length
                    )
                    residents[index] = citizen
                else:
                    elapsed = session.elapsed - session.citizen_cell_updated[cell]
                    self.advance_citizen(session, citizen, elapsed, catch_up=True)
                    session.citizens.append(citizen)
            if self.rival_taxis_enabled() and any(
                not self.pedestrian_taxi_clear(
                    session, self.citizen_point(citizen), self.citizen_point(citizen),
                    self.stops[citizen.stop].edge,
                )
                for citizen in session.citizens[first:]
            ):
                del session.citizens[first:]
                session.citizen_cell_updated[cell] = session.elapsed
                deferred.add(cell)
        session.active_citizen_cells = cells - deferred

    def advance_citizen(self, session: Session, citizen: Citizen, dt: float, catch_up: bool = False) -> None:
        now = session.elapsed
        start = now - dt
        if not session.paused:
            citizen.traffic_waiting = False
        if (not catch_up and not session.paused and not citizen.hailing and self.rival_taxis_enabled()
                and (citizen.walk_link is None or citizen.seeking_curb or citizen.returning_to_walk)):
            point = self.citizen_point(citizen)
            citizen.traffic_waiting = not self.pedestrian_taxi_clear(
                session, point, point, self.stops[citizen.stop].edge, max(0, citizen.speed * dt)
            )
            if citizen.traffic_waiting and citizen.path and not citizen.hit:
                travel = max(0, citizen.speed * dt)
                direction = 1 if citizen.seeking_curb else -1 if citizen.returning_to_walk else citizen.direction
                end_distance = citizen.distance + direction * travel
                lengths = [math.dist(a, b) for a, b in zip(citizen.path, citizen.path[1:])]
                length = sum(lengths)
                if citizen.seeking_curb:
                    end_distance = min(length, end_distance)
                elif citizen.returning_to_walk and citizen.resume_walk is not None:
                    end_distance = max(0, end_distance)
                if (travel > 0 and 0 <= citizen.distance <= length and 0 <= end_distance <= length
                        and (citizen.seeking_curb
                             or (citizen.returning_to_walk and citizen.resume_walk is not None)
                             or 0 < end_distance < length)
                        and (not citizen.path_length or abs(citizen.path_length - length) < 1e-8)):
                    citizen.traffic_waiting = not self.pedestrian_path_clear(session, citizen, end_distance)
            if citizen.traffic_waiting:
                return
        if citizen.seeking_curb and citizen.path:
            length = citizen.path_length or sum(math.dist(a, b) for a, b in zip(citizen.path, citizen.path[1:]))
            travel_time = max(0, length - citizen.distance) / citizen.speed
            if travel_time > dt:
                citizen.distance += dt * citizen.speed
                return
            citizen.distance = length
            citizen.hailing, citizen.seeking_curb = True, False
            start += travel_time
            citizen.hail_until = (start if catch_up else now) + session.rng.uniform(*CITIZEN_HAIL_DURATION)
            if not catch_up:
                return
        if citizen.hailing:
            rival = session.rival_taxis.get(citizen.claimed_by) if citizen.claimed_by else None
            if (
                self.rival_taxis_enabled() and rival is not None and rival.citizen_id == citizen.id
                and rival.phase == "hail_boarding" and rival.boarding_until is not None
            ):
                return
            if citizen.hail_until is None:
                citizen.hail_until = now + session.rng.uniform(*CITIZEN_HAIL_DURATION)
            if now < citizen.hail_until:
                return
            start = max(start, citizen.hail_until)
            citizen.hailing = False
            citizen.next_hail = citizen.hail_until + CITIZEN_HAIL_COOLDOWN
            citizen.hail_until = None
            citizen.returning_to_walk = citizen.resume_walk is not None
            citizen.direction = -1
            if not catch_up:
                return
        dt = max(0, now - start)
        if citizen.path:
            length = citizen.path_length or sum(math.dist(a, b) for a, b in zip(citizen.path, citizen.path[1:]))
            if citizen.returning_to_walk:
                travel_time = citizen.distance / citizen.speed
                if travel_time > dt:
                    citizen.distance -= dt * citizen.speed
                    return
                dt -= travel_time
                if citizen.resume_walk is not None:
                    citizen.path, citizen.distance, citizen.direction = citizen.resume_walk
                    citizen.resume_walk = None
                    citizen.returning_to_walk = False
                    length = citizen.path_length = sum(
                        math.dist(a, b) for a, b in zip(citizen.path, citizen.path[1:])
                    )
                    if not catch_up:
                        return
            if citizen.walk_link is not None:
                self.advance_walking(session, citizen, dt, catch_up)
            else:
                citizen.distance, citizen.direction = advance_walk(
                    citizen.distance, citizen.direction, dt * citizen.speed, length
                )
        else:
            edge = self.roads.edges[self.stops[citizen.stop].edge]
            citizen.fraction += citizen.direction * dt * citizen.speed / edge.length
            if not 0.15 <= citizen.fraction <= 0.85:
                citizen.fraction = max(0.15, min(0.85, citizen.fraction))
                citizen.direction *= -1

    def advance_city(
        self, session: Session, dt: float, visible_citizens: list[str] | None = None
    ) -> None:
        self.advance_taxi_queues(session, dt, dt)
        session.offers = [o for o in session.offers if o.expires > session.elapsed]
        expired = [
            o
            for o in session.queue
            if o.deadline is not None and o.deadline <= session.elapsed
        ]
        session.cancelled_orders += len(expired)
        session.queue = [o for o in session.queue if o not in expired]
        if (
            session.order
            and session.phase == "pickup"
            and session.order.deadline is not None
            and session.order.deadline <= session.elapsed
        ):
            session.cancelled_orders += 1
            self.activate_next(session)
        if session.elapsed >= session.next_offer:
            try:
                self.offer(session)
            except NoReachableTrip:
                logger.warning(
                    "Scheduled passenger offer deferred: no reachable trip from edge %s",
                    session.edge,
                )
            session.next_offer = session.elapsed + session.rng.uniform(45, 180)
        for citizen in session.citizens:
            self.advance_citizen(session, citizen, dt)
        if session.elapsed >= session.next_citizen:
            self.sync_citizens(session)
            session.next_citizen = session.elapsed + CITIZEN_SPAWN_INTERVAL
        pending_phone = (
            session.order is not None
            and session.order.source == "phone"
            and session.phase == "pickup"
        ) or any(o.source == "phone" for o in session.queue)
        if (
            not session.paused
            and not session.boarding
            and not pending_phone
            and session.phase not in {"onboard", "boarding"}
        ):
            visible = set(visible_citizens or ())
            for citizen in session.citizens:
                point = self.citizen_point(citizen)
                if (
                    citizen.id not in visible
                    or citizen.hailing
                    or citizen.seeking_curb
                    or citizen.returning_to_walk
                    or citizen.waiting or citizen.traffic_waiting
                    or citizen.hit
                    or (citizen.walk_link is not None
                        and self.walking.links[citizen.walk_link]["kind"] == "crossing")
                    or session.elapsed < citizen.next_hail
                    or math.dist(session.point, point) > CITIZEN_HAIL_DISTANCE
                ):
                    continue
                citizen.next_hail = session.elapsed + CITIZEN_HAIL_COOLDOWN
                hail_probability = (CITIZEN_TWO_LUGGAGE_HAIL_PROBABILITY
                                    if citizen.traits.luggage == 2 else CITIZEN_HAIL_PROBABILITY)
                if session.rng.random() >= hail_probability:
                    continue
                edge = self.roads.edges[self.stops[citizen.stop].edge]
                centre = project(
                    point, self.roads.nodes[edge.a], self.roads.nodes[edge.b]
                )[0]
                if not self.street_pickup_allowed(edge, centre):
                    continue
                angle = self.roads.angle(edge)
                offset = (edge.width or DRIVING["widths"].get(edge.kind, 10)) / 2 + 0.8
                curb = (
                    centre[0] - math.sin(angle) * offset * citizen.side,
                    centre[1] + math.cos(angle) * offset * citizen.side,
                )
                if not self.sidewalks.safe(point, curb):
                    continue
                citizen.resume_walk = (
                    citizen.path,
                    citizen.distance,
                    citizen.direction,
                )
                citizen.path = (point, curb)
                citizen.distance, citizen.direction, citizen.seeking_curb = 0, 1, True
                citizen.path_length = math.dist(point, curb)
        if session.boarding and session.elapsed >= session.boarding["ends"]:
            alighting = session.boarding.get("alighting")
            session.boarding = None
            if not alighting:
                session.phase, session.dialogue = "onboard", "pickup"
                session.route_key = None
                session.meter_distance = session.meter_units = 0
                session.extra_fare = session.order.extra_fare
                session.fare = urban_meter(0) + session.extra_fare
        if session.phase == "available" and session.offers:
            self.display_order(session, session.offers[0], "available", "offer")

    def street_pickup_allowed(self, edge: Edge, point: Point) -> bool:
        a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
        return (
            edge.way not in self.roads.no_stopping_ways
            and edge.layer == "0"
            and edge.bridge == "no"
            and edge.tunnel == "no"
            and edge.kind
            not in {
                "service",
                "motorway",
                "trunk",
                "motorway_link",
                "trunk_link",
                "primary_link",
                "secondary_link",
                "tertiary_link",
            }
            and math.dist(point, a) >= STOP_ENDPOINT_CLEARANCE
            and math.dist(point, b) >= STOP_ENDPOINT_CLEARANCE
            and self.flyover_clear(point)
        )

    def rival_taxis_enabled(self) -> bool:
        return bool(self.roads.document.get("transport_simulation", {}).get("enabled"))

    def rival_route_plan(
        self, session: Session, start: Edge, point: Point, history: tuple[int, ...],
        target: Stop, target_point: Point | None = None,
    ) -> dict | None:
        end_point = target_point or target.point
        route = self._route(session, start, self.roads.edges[target.edge], history)
        if not route:
            return None
        start_fraction = project(point, self.roads.nodes[start.a], self.roads.nodes[start.b])[2]
        end_edge = self.roads.edges[route[-1]]
        end_fraction = project(
            end_point, self.roads.nodes[end_edge.a], self.roads.nodes[end_edge.b]
        )[2]
        if len(route) == 1 and end_fraction <= start_fraction + 1e-6:
            return None
        return {
            "route": route,
            "fraction": start_fraction,
            "target_fraction": end_fraction,
            "point": end_point,
        }

    def rival_destination(
        self, session: Session, edge: Edge, point: Point, history: tuple[int, ...],
        origin: Stop | None = None,
    ) -> tuple[Stop, dict] | None:
        remaining = list(self.destination_stops)
        while remaining:
            index = session.rival_rng.choices(
                range(len(remaining)), weights=[stop.popularity for stop in remaining], k=1
            )[0]
            stop = remaining.pop(index)
            if origin and (
                stop.id == origin.id
                or (stop.group is not None and stop.group == origin.group)
            ):
                continue
            if math.dist(point, stop.point) < 60:
                continue
            plan = self.rival_route_plan(session, edge, point, history, stop)
            if plan is not None:
                return stop, plan
        return None

    def rival_queue_point(self, session: Session, bay: dict) -> Point:
        queue = session.taxi_queues[bay["id"]]
        distance = (
            queue.taxis[-1]["distance"] + QUEUE_SPACING if queue.taxis
            else QUEUE_SPACING if queue.departing
            else 0
        )
        return (
            bay["point"][0] - math.cos(bay["heading"]) * distance,
            bay["point"][1] - math.sin(bay["heading"]) * distance,
        )

    def rival_stand_destination(
        self, session: Session, edge: Edge, point: Point, history: tuple[int, ...],
    ) -> tuple[dict, dict] | None:
        candidates = []
        for bay in self.taxi_bays.values():
            queue = session.taxi_queues[bay["id"]]
            if queue.player or len(queue.taxis) + bool(queue.departing) >= bay["capacity"] - 1:
                continue
            target_point = self.rival_queue_point(session, bay)
            plan = self.rival_route_plan(
                session, edge, point, history, self.stops[bay["id"]], target_point
            )
            if plan is not None:
                candidates.append((bay, plan))
        if not candidates:
            return None
        return session.rival_rng.choice(candidates)

    def taxi_queue_target(self, session: Session, bay: dict) -> Point:
        queue = session.taxi_queues[bay["id"]]
        distance = (queue.taxis[-1]["distance"] + QUEUE_SPACING if queue.taxis
                    else QUEUE_SPACING if queue.departing else 0)
        return (bay["point"][0] - math.cos(bay["heading"]) * distance,
                bay["point"][1] - math.sin(bay["heading"]) * distance)

    def taxi_queue_front(self, session: Session, bay: dict) -> bool:
        queue = session.taxi_queues[bay["id"]]
        return (session.taxi_queue == bay["id"] and not queue.taxis and not queue.departing
                and abs(session.speed) <= .6 and math.dist(session.point, bay["point"]) <= 1.2
                and math.cos(session.heading - bay["heading"]) >= .85)

    def rival_lane_point(self, edge: Edge, fraction: float) -> Point:
        a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        offset = min(1.6, max(0, (edge.width or 10) / 4))
        return (
            a[0] + dx * fraction + dy / length * offset,
            a[1] + dy * fraction - dx / length * offset,
        )

    def rival_set_target(self, taxi: RivalTaxi, stop: Stop, plan: dict, phase: str) -> None:
        taxi.target_stop = stop.id
        taxi.target_point = plan["point"]
        taxi.route = plan["route"]
        taxi.route_index = 0
        taxi.target_fraction = plan["target_fraction"]
        taxi.phase = phase
        taxi.retry_at = 0

    def rival_choose_empty_target(self, session: Session, taxi: RivalTaxi) -> None:
        edge = self.roads.edges[taxi.edge]
        stand = self.rival_stand_destination(session, edge, taxi.point, taxi.history)
        if stand is not None:
            bay, plan = stand
            self.rival_set_target(taxi, self.stops[bay["id"]], plan, "stand")
            return
        destination = self.rival_destination(session, edge, taxi.point, taxi.history)
        if destination is None:
            taxi.route = []
            taxi.speed = 0
            taxi.phase = "cruising"
            taxi.retry_at = session.elapsed + 5
            return
        stop, plan = destination
        self.rival_set_target(taxi, stop, plan, "cruising")

    def rival_release_hail(self, session: Session, taxi: RivalTaxi, retry_at: float | None = None) -> None:
        if retry_at is not None and taxi.citizen_id is not None:
            taxi.hail_retries[taxi.citizen_id] = retry_at
        citizen = next(
            (person for person in session.citizens if person.id == taxi.citizen_id), None
        )
        if citizen is not None and citizen.claimed_by == taxi.id:
            citizen.claimed_by = None
            citizen.claim_tick = None
        taxi.citizen_id = None
        taxi.boarding_until = None
        taxi.claim_tick = None
        self.rival_choose_empty_target(session, taxi)

    def rival_hail_reachable(self, taxi: RivalTaxi, citizen: Citizen) -> bool:
        return (
            self.stops[citizen.stop].edge == taxi.edge
            and math.dist(taxi.point, self.citizen_point(citizen)) <= 13
        )

    def rival_phone_order_pending(self, session: Session) -> bool:
        return (
            session.phase != "available"
            or session.boarding is not None
            or session.order is not None
            or bool(session.queue)
        )

    def rival_claim_hails(self, session: Session, tick: int) -> None:
        if self.rival_phone_order_pending(session):
            return
        hails_by_edge: dict[str, list[tuple[Citizen, Point, float]]] = {}
        for citizen in session.citizens:
            if (
                not citizen.hailing or citizen.claimed_by is not None
                or citizen.seeking_curb or citizen.waiting or citizen.hit
                or (citizen.hail_until is not None and citizen.hail_until <= tick / 60)
            ):
                continue
            stop = self.stops[citizen.stop]
            edge = self.roads.edges[stop.edge]
            if not self.street_pickup_allowed(edge, stop.point):
                continue
            road_point, _, fraction = project(
                self.citizen_point(citizen),
                self.roads.nodes[edge.a], self.roads.nodes[edge.b],
            )
            hails_by_edge.setdefault(edge.id, []).append((citizen, road_point, fraction))
        for taxi in sorted(session.rival_taxis.values(), key=lambda actor: actor.id):
            if taxi.phase not in {"stand", "cruising"} or taxi.passenger_count:
                continue
            taxi.hail_retries = {
                citizen_id: until for citizen_id, until in taxi.hail_retries.items()
                if until > tick / 60
            }
            candidates = []
            for citizen, road_point, fraction in hails_by_edge.get(taxi.edge, ()):
                if (citizen.claimed_by is not None or fraction < taxi.fraction - 1e-6
                        or citizen.id in taxi.hail_retries):
                    continue
                distance = math.dist(taxi.point, road_point)
                if distance <= 40:
                    candidates.append((distance, citizen.id, citizen, road_point, fraction))
            if not candidates:
                continue
            _, _, citizen, point, fraction = min(candidates, key=lambda item: (item[0], item[1]))
            origin = self.stops[citizen.stop]
            citizen.claimed_by = taxi.id
            citizen.claim_tick = tick
            taxi.citizen_id = citizen.id
            taxi.claim_tick = tick
            taxi.target_stop = origin.id
            taxi.target_point = point
            taxi.route = [taxi.edge]
            taxi.route_index = 0
            taxi.target_fraction = fraction
            taxi.phase = "hail_approach"

    def advance_rival_taxis(
        self, session: Session, dt: float, end_time: float | None = None,
        pedestrian_horizon: float = 0,
    ) -> None:
        if not self.rival_taxis_enabled() or session.paused:
            return
        steps = max(1, math.ceil(dt / RIVAL_TAXI_STEP))
        step = dt / steps
        pedestrian_horizon = max(step, pedestrian_horizon)
        start_time = (session.elapsed if end_time is None else end_time) - dt
        for step_index in range(steps):
            now = start_time + (step_index + 1) * step
            tick = max(0, round(now * 60))
            phone_pending = self.rival_phone_order_pending(session)
            for taxi in sorted(session.rival_taxis.values(), key=lambda actor: actor.id):
                if taxi.citizen_id is None:
                    continue
                citizen = next(
                    (person for person in session.citizens if person.id == taxi.citizen_id),
                    None,
                )
                if (
                    phone_pending or citizen is None or citizen.claimed_by != taxi.id
                    or not citizen.hailing
                    or (taxi.phase != "hail_boarding"
                        and citizen.hail_until is not None and citizen.hail_until <= now)
                ):
                    self.rival_release_hail(session, taxi)
                elif taxi.phase == "hail_boarding" and not self.rival_hail_reachable(taxi, citizen):
                    self.rival_release_hail(session, taxi, now + RIVAL_HAIL_RETRY_SECONDS)
                elif taxi.phase == "hail_boarding" and taxi.boarding_until is not None and now >= taxi.boarding_until:
                    origin = self.stops[citizen.stop]
                    edge = self.roads.edges[taxi.edge]
                    destination = self.rival_destination(
                        session, edge, taxi.point, taxi.history, origin
                    )
                    if destination is None:
                        self.rival_release_hail(session, taxi, now + RIVAL_HAIL_RETRY_SECONDS)
                        continue
                    stop, plan = destination
                    if citizen.cell is not None:
                        residents = session.citizen_cells[citizen.cell]
                        resident_index = residents.index(citizen)
                        residents[resident_index] = None
                    session.citizens.remove(citizen)
                    citizen.claimed_by = None
                    citizen.claim_tick = None
                    taxi.citizen_id = None
                    taxi.boarding_until = None
                    taxi.claim_tick = None
                    self.rival_set_target(taxi, stop, plan, "occupied")
                    taxi.passenger_count = 1
            self.rival_claim_hails(session, tick)
            for taxi in sorted(tuple(session.rival_taxis.values()), key=lambda actor: actor.id):
                if taxi.id not in session.rival_taxis:
                    continue
                if taxi.phase == "stand_entry":
                    bay = self.taxi_bays.get(taxi.target_stop)
                    queue = session.taxi_queues.get(taxi.target_stop)
                    if (
                        bay is None or queue is None or queue.player
                        or len(queue.taxis) + bool(queue.departing) >= bay["capacity"] - 1
                    ):
                        self.rival_choose_empty_target(session, taxi)
                        continue
                    target = self.rival_queue_point(session, bay)
                    distance = math.dist(taxi.point, target)
                    step_distance = min(RIVAL_TAXI_STAND_SPEED * step, distance)
                    heading = math.atan2(target[1] - taxi.point[1], target[0] - taxi.point[0])
                    candidate = (
                        taxi.point[0] + math.cos(heading) * step_distance,
                        taxi.point[1] + math.sin(heading) * step_distance,
                    )
                    if not self.rival_motion_clear(
                        session, taxi, candidate, heading, self.roads.edges[taxi.edge], pedestrian_horizon
                    ):
                        taxi.speed = 0
                        continue
                    arriving = distance <= step_distance + 1e-6
                    if arriving and not self.rival_motion_clear(
                        session, replace(taxi, point=candidate, heading=heading),
                        candidate, bay["heading"], self.roads.edges[taxi.edge], pedestrian_horizon,
                    ):
                        taxi.speed = 0
                        continue
                    taxi.point = candidate
                    taxi.heading = heading
                    taxi.speed = RIVAL_TAXI_STAND_SPEED
                    if arriving and queue.join(bay, taxi.id):
                        del session.rival_taxis[taxi.id]
                    continue
                if taxi.phase == "hail_boarding":
                    continue
                if not taxi.route:
                    if now < taxi.retry_at:
                        continue
                    self.rival_choose_empty_target(session, taxi)
                    if not taxi.route:
                        continue
                if any(self.roads.edges[edge_id].way in session.closed for edge_id in taxi.route):
                    if now < taxi.retry_at:
                        continue
                    target = self.stops.get(taxi.target_stop)
                    edge = self.roads.edges[taxi.edge]
                    plan = (
                        self.rival_route_plan(
                            session, edge, taxi.point, taxi.history, target, taxi.target_point
                        ) if target else None
                    )
                    if plan is None:
                        taxi.speed = 0
                        taxi.retry_at = now + 5
                        continue
                    self.rival_set_target(taxi, target, plan, taxi.phase)
                remaining = min(RIVAL_TAXI_SPEED, taxi.speed + RIVAL_TAXI_ACCELERATION * step) * step
                taxi.speed = min(RIVAL_TAXI_SPEED, taxi.speed + RIVAL_TAXI_ACCELERATION * step)
                for _ in range(3):
                    edge = self.roads.edges[taxi.edge]
                    final_edge = taxi.route_index == len(taxi.route) - 1
                    end_fraction = taxi.target_fraction if final_edge else 1.0
                    distance_to_end = max(0, (end_fraction - taxi.fraction) * edge.length)
                    if distance_to_end <= 1e-5:
                        if final_edge:
                            if taxi.phase == "hail_approach":
                                citizen = next(
                                    (person for person in session.citizens if person.id == taxi.citizen_id),
                                    None,
                                )
                                if (citizen is not None and citizen.claimed_by == taxi.id
                                        and self.rival_hail_reachable(taxi, citizen)):
                                    taxi.phase = "hail_boarding"
                                    taxi.boarding_until = now + BOARDING_SECONDS
                                    taxi.speed = 0
                                else:
                                    self.rival_release_hail(
                                        session, taxi,
                                        now + RIVAL_HAIL_RETRY_SECONDS if citizen is not None
                                        and citizen.claimed_by == taxi.id else None,
                                    )
                            elif taxi.phase == "occupied":
                                taxi.passenger_count = 0
                                self.rival_choose_empty_target(session, taxi)
                            elif taxi.phase == "stand":
                                bay = self.taxi_bays.get(taxi.target_stop)
                                queue = session.taxi_queues.get(taxi.target_stop)
                                if (
                                    bay and queue
                                    and not queue.player
                                    and len(queue.taxis) + bool(queue.departing) < bay["capacity"] - 1
                                ):
                                    taxi.phase = "stand_entry"
                                    taxi.speed = 0
                                else:
                                    self.rival_choose_empty_target(session, taxi)
                            else:
                                self.rival_choose_empty_target(session, taxi)
                            break
                        next_edge = self.roads.edges[taxi.route[taxi.route_index + 1]]
                        node = edge.b
                        reservation = session.rival_reservations.get(node)
                        if reservation and reservation[0] > now and reservation[1] != taxi.id:
                            taxi.speed = 0
                            break
                        player_edge = self.roads.edges[session.edge]
                        player_near_node = (
                            node in {player_edge.a, player_edge.b}
                            and math.dist(session.point, self.roads.nodes[node]) < 9
                        )
                        receiver_blocked = any(
                            other.id != taxi.id and other.edge == next_edge.id
                            and other.fraction * next_edge.length < 8
                            for other in session.rival_taxis.values()
                        )
                        if player_near_node or receiver_blocked:
                            taxi.speed = 0
                            break
                        next_point = self.rival_lane_point(next_edge, 0)
                        next_heading = self.roads.angle(next_edge)
                        if not self.rival_motion_clear(
                            session, taxi, next_point, next_heading, next_edge, pedestrian_horizon
                        ):
                            taxi.speed = 0
                            break
                        session.rival_reservations[node] = (now + 1.25, taxi.id)
                        taxi.route_index += 1
                        taxi.edge = next_edge.id
                        taxi.fraction = 0
                        taxi.history = self.roads.history(taxi.history, next_edge.way)
                        taxi.heading = next_heading
                        taxi.point = next_point
                        continue
                    leader_gap = math.inf
                    for other in session.rival_taxis.values():
                        if (
                            other.id != taxi.id and other.edge == edge.id
                            and other.fraction > taxi.fraction
                        ):
                            leader_gap = min(
                                leader_gap, (other.fraction - taxi.fraction) * edge.length
                            )
                    player_fraction = project(
                        session.point, self.roads.nodes[edge.a], self.roads.nodes[edge.b]
                    )[2] if session.edge == edge.id else -math.inf
                    if player_fraction > taxi.fraction:
                        leader_gap = min(
                            leader_gap, (player_fraction - taxi.fraction) * edge.length
                        )
                    safe_gap = 4.5
                    move = min(remaining, distance_to_end, max(0, leader_gap - safe_gap))
                    if move <= 1e-6:
                        taxi.speed = 0
                        break
                    fraction = taxi.fraction + move / edge.length
                    candidate = self.rival_lane_point(edge, fraction)
                    heading = self.roads.angle(edge)
                    if not self.rival_motion_clear(session, taxi, candidate, heading, edge, pedestrian_horizon):
                        taxi.speed = 0
                        break
                    taxi.fraction = fraction
                    taxi.point = candidate
                    taxi.heading = heading
                    remaining -= move
                    if remaining <= 1e-6:
                        break

    def advance_taxi_queues(self, session: Session, dt: float, pedestrian_horizon: float = 0) -> None:
        if session.paused:
            return
        if not hasattr(self, "taxi_bays"):
            return
        rivals_enabled = self.rival_taxis_enabled()
        for bay in self.taxi_bays.values():
            session.taxi_queues.setdefault(bay["id"], TaxiQueue.create(bay))
        if session.taxi_queue:
            bay = self.taxi_bays[session.taxi_queue]
            if not point_in_bay(session.point, bay) or session.phase in {"onboard", "complete"}:
                session.taxi_queues[bay["id"]].player = False
                session.taxi_queue = None
        if session.taxi_queue is None and session.phase in {"available", "pickup"} and abs(session.speed) <= .6:
            for bay in self.taxi_bays.values():
                if (session.edge in bay["edges"] and point_in_bay(session.point, bay)
                        and math.cos(session.heading - bay["heading"]) >= .85
                        and math.dist(session.point, self.taxi_queue_target(session, bay)) <= 1.2):
                    session.taxi_queue = bay["id"]
                    session.taxi_queues[bay["id"]].player = True
                    break
        player_height = self.roads.surface(
            self.roads.edges[session.edge], session.point, session.heading
        )["height"]
        player_points = {
            bay["id"]: session.point if abs(
                player_height - self.roads.surface(
                    self.roads.edges[bay["edge"]], session.point, session.heading
                )["height"]
            ) <= .35 else None
            for bay in self.taxi_bays.values()
        }
        steps = max(1, math.ceil(dt / (RIVAL_TAXI_STEP if rivals_enabled else .2)))
        step = dt / steps
        pedestrian_horizon = max(step, pedestrian_horizon)
        start_time = session.elapsed - dt
        for step_index in range(steps):
            now = start_time + (step_index + 1) * step
            if rivals_enabled:
                self.advance_rival_taxis(session, step, now, pedestrian_horizon)
            for bay in self.taxi_bays.values():
                queue = session.taxi_queues[bay["id"]]
                passengers = session.stand_queues[bay["id"]]
                passengers.advance(
                    step, now, session.stand_rng,
                    (lambda start, end: self.pedestrian_taxi_clear(session, start, end, bay["edge"]))
                    if rivals_enabled else None,
                )
                departure_ready = bool(queue.boarding and now >= queue.boarding["ends"])
                if departure_ready:
                    queue.boarding = None
                elif (not queue.boarding and queue.taxis and not queue.departing
                      and queue.taxis[0]["distance"] <= .01 and now >= queue.next_departure
                      and passengers.ready
                      and (
                          not rivals_enabled
                          or len(session.rival_taxis) + len(session.rival_trips) < RIVAL_TAXI_CAPACITY
                      )):
                    taxi_id = queue.taxis[0]["id"]
                    trip = None
                    if rivals_enabled:
                        edge = self.roads.edges[bay["edge"]]
                        destination = self.rival_destination(
                            session, edge, tuple(bay["exit"]), (edge.way,), self.stops[bay["id"]]
                        )
                        if destination is not None:
                            stop, plan = destination
                            trip = {"stop": stop, "plan": plan}
                    if not rivals_enabled or trip is not None:
                        group = passengers.take(now, session.stand_rng)
                        queue.boarding = {
                            **passengers.boarding(group, now),
                            "taxi_id": taxi_id,
                            "vehicle": {"x": bay["point"][0], "y": bay["point"][1],
                                        "heading": bay["heading"], "edge": bay["edge"]},
                        }
                        if trip is not None:
                            trip["passengers"] = [member.data() for member in group.members]
                            session.rival_trips[taxi_id] = trip
                departed = queue.advance(
                    bay, step, now, player_points[bay["id"]], session.heading,
                    DRIVING["taxi_length"], DRIVING["taxi_width"], departure_ready,
                    (lambda start, end: self.taxi_motion_clear(session, start, end, pedestrian_horizon))
                    if rivals_enabled else None,
                )
                if departed and rivals_enabled:
                    trip = session.rival_trips.pop(departed["id"], None)
                    if trip is not None:
                        edge = self.roads.edges[bay["edge"]]
                        plan = trip["plan"]
                        fraction = plan["fraction"]
                        session.rival_taxis[departed["id"]] = RivalTaxi(
                            id=departed["id"],
                            edge=edge.id,
                            point=tuple(departed["point"]),
                            heading=departed["heading"],
                            fraction=fraction,
                            history=(edge.way,),
                            target_stop=trip["stop"].id,
                            target_point=plan["point"],
                            route=plan["route"],
                            target_fraction=plan["target_fraction"],
                            phase="occupied",
                            passenger_count=len(trip["passengers"]),
                        )
        if not rivals_enabled:
            for bay in self.taxi_bays.values():
                queue = session.taxi_queues[bay["id"]]
                if (
                    not queue.player and not queue.taxis and not queue.departing
                ):
                    replacement = TaxiQueue.create(bay)
                    if all(not taxi_overlap(session.point, session.heading, pose,
                                            DRIVING["taxi_length"], DRIVING["taxi_width"])
                           for pose in replacement.poses(bay)):
                        replacement.next_departure = session.elapsed + DEPARTURE_SECONDS
                        session.taxi_queues[bay["id"]] = replacement

    def taxi_queue_poses(self, session: Session, center: Point | None = None) -> list[dict]:
        poses = [
            pose for key, queue in session.taxi_queues.items()
            for pose in queue.poses(self.taxi_bays[key])
        ]
        if not self.rival_taxis_enabled():
            return poses
        center = center or session.point
        poses.extend(
            {
                "id": taxi.id, "edge": taxi.edge,
                "point": [taxi.point[0], taxi.point[1]], "heading": taxi.heading,
            }
            for taxi in session.rival_taxis.values()
            if math.dist(taxi.point, center) <= CITIZEN_PRELOAD_RADIUS
        )
        return poses

    def taxi_queue_clear(self, point: Point, heading: float, edge: Edge, taxis: list[dict]) -> bool:
        height = self.roads.surface(edge, point, heading)["height"]
        for taxi in taxis:
            if math.dist(point, taxi["point"]) > DRIVING["taxi_length"] + DRIVING["taxi_width"] + .3:
                continue
            if abs(height - self.roads.surface(self.roads.edges[taxi["edge"]], point, heading)["height"]) > .35:
                continue
            if taxi_overlap(point, heading, taxi, DRIVING["taxi_length"], DRIVING["taxi_width"]):
                return False
        return True

    def pedestrian_path_clear(self, session: Session, citizen: Citizen, end_distance: float) -> bool:
        low, high = sorted((citizen.distance, end_distance))
        cursor = 0.0
        distances = [low]
        for a, b in zip(citizen.path, citizen.path[1:]):
            cursor += math.dist(a, b)
            if low < cursor < high:
                distances.append(cursor)
        distances.append(high)
        points = [path_pose(citizen.path, distance) for distance in distances]
        if end_distance < citizen.distance:
            points.reverse()
        return all(
            self.pedestrian_taxi_clear(session, a, b, self.stops[citizen.stop].edge)
            for a, b in zip(points, points[1:])
        )

    def pedestrian_taxi_clear(
        self, session: Session, start: Point, end: Point, edge_id: str, travel_bound: float = 0,
    ) -> bool:
        travel = math.dist(start, end)
        clearance = PEDESTRIAN_COLLISION_RADIUS + .15 + travel_bound
        radius = math.hypot(DRIVING["taxi_length"], DRIVING["taxi_width"]) / 2
        for taxi in self.taxi_queue_poses(session, start):
            point = taxi["point"]
            if math.dist(start, point) > radius + clearance + travel:
                continue
            heading = taxi["heading"]
            cosine, sine = math.cos(heading), math.sin(heading)
            dx, dy = start[0] - point[0], start[1] - point[1]
            forward, sideways = dx * cosine + dy * sine, -dx * sine + dy * cosine
            forward_gap = forward - max(-DRIVING["taxi_length"] / 2, min(DRIVING["taxi_length"] / 2, forward))
            side_gap = sideways - max(-DRIVING["taxi_width"] / 2, min(DRIVING["taxi_width"] / 2, sideways))
            dx, dy = end[0] - start[0], end[1] - start[1]
            # Distance to a convex rectangle cannot decrease when its initial derivative is positive.
            moving_out = (
                travel > 0 and travel_bound == 0
                and math.hypot(forward_gap, side_gap) > PEDESTRIAN_COLLISION_RADIUS + 1e-6
                and forward_gap * (dx * cosine + dy * sine) + side_gap * (-dx * sine + dy * cosine) > 0
            )
            steps = max(1, math.ceil(travel / .1))
            for index in range(steps + 1):
                fraction = index / steps
                person = (start[0] + (end[0] - start[0]) * fraction,
                          start[1] + (end[1] - start[1]) * fraction)
                dx, dy = person[0] - point[0], person[1] - point[1]
                forward = dx * cosine + dy * sine
                sideways = -dx * sine + dy * cosine
                gap = math.hypot(max(0, abs(forward) - DRIVING["taxi_length"] / 2),
                                 max(0, abs(sideways) - DRIVING["taxi_width"] / 2))
                if not moving_out and gap <= clearance + travel / steps / 2 and abs(
                    self.roads.surface(self.roads.edges[edge_id], person, 0)["height"]
                    - self.roads.surface(self.roads.edges[taxi["edge"]], point, heading)["height"]
                ) <= .35:
                    return False
        return True

    def rival_motion_clear(
        self, session: Session, taxi: RivalTaxi, end: Point, heading: float, edge: Edge,
        pedestrian_horizon: float = 0,
    ) -> bool:
        return self.taxi_motion_clear(
            session,
            {"id": taxi.id, "edge": taxi.edge, "point": taxi.point, "heading": taxi.heading},
            {"edge": edge.id, "point": end, "heading": heading},
            pedestrian_horizon,
        )

    def taxi_motion_clear(self, session: Session, start: dict, end: dict, pedestrian_horizon: float = 0) -> bool:
        obstacles = [
            pose for pose in self.taxi_queue_poses(session, end["point"]) if pose["id"] != start["id"]
        ]
        obstacles.append({"edge": session.edge, "point": session.point, "heading": session.heading})
        turn = math.atan2(math.sin(end["heading"] - start["heading"]), math.cos(end["heading"] - start["heading"]))
        radius = math.hypot(DRIVING["taxi_length"], DRIVING["taxi_width"]) / 2
        # Citizens advance after the vehicle batch, so bound their travel until that update.
        pedestrians = [
            (self.citizen_point(citizen), self.stops[citizen.stop].edge,
             PEDESTRIAN_COLLISION_RADIUS + max(0, citizen.speed) * pedestrian_horizon)
            for citizen in session.citizens
        ]
        for key, waiting in session.stand_queues.items():
            edge_id = self.taxi_bays[key]["edge"]
            for group in waiting.groups:
                for index, member in enumerate(group.members):
                    pedestrians.append((
                        waiting.layout.pose(member.distance, index, len(group.members)),
                        edge_id, PEDESTRIAN_COLLISION_RADIUS + WALK_SPEED * pedestrian_horizon,
                    ))
            if waiting.next_arrival is not None and waiting.next_arrival <= session.elapsed:
                for count in range(1, 5):
                    for index in range(count):
                        pedestrians.append((
                            waiting.layout.pose(waiting.layout.length - MEMBER_SPACING, index, count),
                            edge_id, PEDESTRIAN_COLLISION_RADIUS + WALK_SPEED * pedestrian_horizon,
                        ))
        travel = math.dist(start["point"], end["point"])
        pedestrians = [
            (point, edge_id, clearance) for point, edge_id, clearance in pedestrians
            if math.dist(point, end["point"]) <= travel + radius + clearance + .15
        ]
        # Bound each corner's travel below taxi_overlap's .15 m clearance margin.
        steps = max(1, math.ceil((travel + radius * abs(turn)) / .1))
        for index in range(steps + 1):
            fraction = index / steps
            point = (
                start["point"][0] + (end["point"][0] - start["point"][0]) * fraction,
                start["point"][1] + (end["point"][1] - start["point"][1]) * fraction,
            )
            heading = start["heading"] + turn * fraction
            if not self.taxi_queue_clear(point, heading, self.roads.edges[end["edge"]], obstacles):
                return False
            if end["edge"] != start["edge"] and not self.taxi_queue_clear(
                point, heading, self.roads.edges[start["edge"]], obstacles
            ):
                return False
            for person, edge_id, clearance in pedestrians:
                dx, dy = person[0] - point[0], person[1] - point[1]
                forward = dx * math.cos(heading) + dy * math.sin(heading)
                sideways = -dx * math.sin(heading) + dy * math.cos(heading)
                gap = math.hypot(
                    max(0, abs(forward) - DRIVING["taxi_length"] / 2),
                    max(0, abs(sideways) - DRIVING["taxi_width"] / 2),
                )
                if gap > clearance + .15:
                    continue
                height = self.roads.surface(self.roads.edges[edge_id], person, 0)["height"]
                if any(
                    abs(height - self.roads.surface(self.roads.edges[road_id], point, heading)["height"]) <= .35
                    for road_id in {start["edge"], end["edge"]}
                ):
                    return False
        return True

    def board_taxi_stand(self, session: Session) -> None:
        if session.paused or session.boarding or session.phase != "available" or session.taxi_queue is None:
            raise RuleError("Join the rear of a taxi stand queue before collecting its passenger.")
        bay = self.taxi_bays[session.taxi_queue]
        if not self.taxi_queue_front(session, bay):
            raise RuleError("Wait your turn and stop at the front of the taxi queue.")
        passengers = session.stand_queues[bay["id"]]
        if not passengers.ready:
            raise RuleError("Wait for a passenger group to reach the front of the stand.")
        stop = self.stops[bay["id"]]
        order = self.make_order(session, stop)
        estimate = order.fare - order.extra_fare
        group = passengers.take(session.elapsed, session.stand_rng)
        order.source = "street"
        order.members = group.members
        order.passenger, order.traits = group.members[0].passenger, group.members[0].traits
        order.customer_point = passengers.layout.path[0]
        order.fare = estimate + order.extra_fare
        session.order = order
        self.display_order(session, order, "boarding", "boarding")
        session.boarding = passengers.boarding(group, session.elapsed)

    def citizen_ready(self, session: Session, citizen: Citizen) -> bool:
        stop = self.stops[citizen.stop]
        point = self.citizen_point(citizen)
        edge = self.roads.edges[stop.edge]
        centre = project(point, self.roads.nodes[edge.a], self.roads.nodes[edge.b])[0]
        return (
            citizen.hailing
            and citizen.claimed_by is None
            and not self.roads.bay_at(session.point, self.roads.edges[session.edge])
            and self.street_pickup_allowed(edge, centre)
            and self.stop_valid(
                session, Stop(stop.id, stop.name, stop.zh, stop.edge, point)
            )
        )

    def open_door(self, session: Session, citizen_id: str) -> None:
        if (
            session.paused
            or session.boarding
            or session.phase in {"onboard", "boarding"}
        ):
            raise RuleError(
                "Resume and finish the current passenger trip before opening the door."
            )
        citizen = next((c for c in session.citizens if c.id == citizen_id), None)
        if citizen is not None and citizen.claimed_by is not None:
            raise RuleError("Another taxi has committed to this passenger.")
        if citizen is None or not self.citizen_ready(session, citizen):
            raise RuleError(
                "Stop beside a hailing citizen on the same road before opening the door."
            )
        citizen_stop = self.stops[citizen.stop]
        edge = self.roads.edges[citizen_stop.edge]
        point = project(
            self.citizen_point(citizen),
            self.roads.nodes[edge.a],
            self.roads.nodes[edge.b],
        )[0]
        order = self.make_order(session, replace(citizen_stop, point=point))
        estimate = order.fare - order.extra_fare
        order.source, order.passenger = "street", citizen.passenger
        order.traits = citizen.traits
        order.fare = estimate + order.extra_fare
        if session.order and session.phase == "pickup":
            session.queue.insert(0, session.order)
        session.order = order
        self.display_order(session, order, "boarding", "boarding")
        session.boarding = {
            "point": self.citizen_point(citizen),
            "starts": session.elapsed,
            "ends": session.elapsed + 1.8,
            "traits": citizen.traits.data(),
        }
        session.citizens.remove(citizen)
        if citizen.cell is not None:
            residents = session.citizen_cells[citizen.cell]
            residents[residents.index(citizen)] = None

    def stop_valid(self, session: Session, stop: Stop) -> bool:
        current = self.roads.edges[session.edge]
        bay = self.roads.bay_at(session.point, current)
        pickup_bay = (
            self.taxi_bays.get(stop.id)
            if session.phase == "pickup" and session.order and session.order.source == "phone"
            else None
        )
        if pickup_bay:
            if not self.taxi_queue_clear(session.point, session.heading, current, self.taxi_queue_poses(session)):
                return False
        elif session.phase == "pickup":
            if stop.id in self.taxi_bays:
                return self.taxi_queue_front(session, self.taxi_bays[stop.id])
            if bay and not self.taxi_queue_front(session, bay):
                return False
        target = self.roads.edges[stop.edge]
        distance = math.dist(session.point, stop.point)
        if pickup_bay:
            polygon = pickup_bay["polygon"]
            distance = 0 if point_in_bay(session.point, pickup_bay) else min(
                project(session.point, a, b)[1]
                for a, b in zip(polygon, polygon[1:] + polygon[:1])
            )
        return (
            abs(session.speed) <= 0.6
            and distance <= 13
            and current.way == target.way
            and (current.layer, current.bridge, current.tunnel)
            == (target.layer, target.bridge, target.tunnel)
        )

    def target(self, session: Session) -> Stop | None:
        if session.phase == "pickup":
            stop = self.stops[session.pickup]
            return (
                replace(stop, point=session.pickup_point)
                if session.pickup_point is not None
                else stop
            )
        if session.phase == "onboard":
            stop = self.stops[session.destination]
            return (
                replace(stop, point=session.destination_point)
                if session.destination_point is not None
                else stop
            )
        return None

    def _queue_synthetic_transport_birth(self, session: Session, actor: dict) -> dict:
        """Test-only admission request; no game command or public API enables it."""
        if not self._synthetic_transport_prototype_enabled:
            raise RuleError("Synthetic transport prototype is disabled.")
        if session.paused or session._synthetic_birth is not None:
            raise RuleError("Synthetic birth requires an unpaused session without a queued birth.")
        probe = deepcopy(session.transport)
        probe.paused = session.paused
        probe.schedule_external_birth(actor)
        session._synthetic_birth = deepcopy(actor)
        assert probe.pending_birth is not None
        return probe.pending_birth["actor"]

    def _queue_road_transport_birth(
        self, session: Session, edge_id: str, actor: dict, next_edge_id: str | None = None,
    ) -> dict:
        """Queue an estimated graph lane, optionally with a checked continuation."""
        if not self._synthetic_transport_prototype_enabled:
            raise RuleError("Synthetic transport prototype is disabled.")
        edge = self.roads.edges.get(edge_id) if isinstance(edge_id, str) else None
        if (edge is None or not edge.oneway or edge.wrongway or edge.restricted
                or edge.layer != "0" or edge.bridge != "no" or edge.tunnel != "no"
                or edge.covered != "no" or edge.way in session.closed or edge.way in self.incident_ways
                or not edge.width_source or not edge.width_source.startswith("estimated-osm-lanes-times-3m")
                or not isinstance(edge.lanes, str) or not edge.lanes.isascii() or not edge.lanes.isdecimal()):
            raise RuleError("Road is not eligible for the estimated lane prototype.")
        count = int(edge.lanes)
        if not 1 <= count <= 4 or not isinstance(actor, dict) or set(actor) - {"id", "kind", "length", "width", "mass"}:
            raise RuleError("Invalid estimated road actor.")
        if not isinstance(actor.get("kind"), str) or actor["kind"] not in TRAFFIC_ARCHETYPE_DIMENSIONS:
            raise RuleError("Estimated road actor requires a supported archetype.")
        length, width = actor.get("length"), actor.get("width")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (length, width)):
            raise RuleError("Invalid estimated road actor dimensions.")
        try:
            length, width = float(length), float(width)
        except OverflowError as error:
            raise RuleError("Invalid estimated road actor dimensions.") from error
        if not math.isfinite(length) or not math.isfinite(width) or length <= 0 or width <= 0:
            raise RuleError("Invalid estimated road actor dimensions.")
        road_width = self.roads.radius(edge) * 2
        lane_width = road_width / count
        a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
        following = None
        curved = False
        if next_edge_id is not None:
            following = self.roads.edges.get(next_edge_id) if isinstance(next_edge_id, str) else None
            if (following is None or following.a != edge.b or following.b == edge.a
                    or not following.oneway or following.wrongway or following.restricted
                    or (following.layer, following.bridge, following.tunnel, following.covered) != ("0", "no", "no", "no")
                    or following.way in session.closed or following.way in self.incident_ways
                    or not following.width_source or not following.width_source.startswith("estimated-osm-lanes-times-3m")
                    or following.lanes != edge.lanes or self.roads.radius(following) * 2 != road_width
                    or self.roads.neighbors.get(edge.b) != {edge.a, following.b}
                    or not self.roads.legal(edge, following, (edge.way,))):
                raise RuleError("Road continuation is not legal and compatible.")
            c = self.roads.nodes[following.b]
            ix, iy = b[0] - a[0], b[1] - a[1]
            ox, oy = c[0] - b[0], c[1] - b[1]
            incoming, outgoing = math.hypot(ix, iy), math.hypot(ox, oy)
            if not incoming or not outgoing or ix * ox + iy * oy <= 0:
                raise RuleError("Road continuation is not collinear.")
            curved = abs(ix * oy - iy * ox) > 1e-10 * incoming * outgoing
            if curved and abs(math.atan2(ix * oy - iy * ox, ix * ox + iy * oy)) > math.pi / 4:
                raise RuleError("Road continuation bend is unsupported.")
            b = c
        dx, dy = b[0] - a[0], b[1] - a[1]
        distance = math.hypot(dx, dy)
        setback = max(10.0, length)
        if following and (incoming - setback < length
                          or outgoing - setback < length + width + 2):
            raise RuleError("Road continuation is too short.")
        if lane_width < width + .5 or not 2 * setback + length + 5 <= distance <= 10000:
            raise RuleError("Estimated road lane is too narrow or short.")
        dx, dy = dx / distance, dy / distance
        offset = (road_width - lane_width) / 2
        start = (a[0] + dx * setback + dy * offset, a[1] + dy * setback - dx * offset)
        end = (b[0] - dx * setback + dy * offset, b[1] - dy * setback - dx * offset)
        curve = None
        if curved:
            ux, uy = ix / incoming, iy / incoming
            vx, vy = ox / outgoing, oy / outgoing
            node = self.roads.nodes[edge.b]
            first = (node[0] + uy * offset, node[1] - ux * offset)
            second = (node[0] + vy * offset, node[1] - vx * offset)
            start = (a[0] + ux * (setback + length / 2) + uy * offset,
                     a[1] + uy * (setback + length / 2) - ux * offset)
            end = (b[0] - vx * (setback + length / 2) + vy * offset,
                   b[1] - vy * (setback + length / 2) - vx * offset)
            fraction = (incoming - setback - length / 2) / (incoming + outgoing - 2 * setback - length)
            u = 1 - fraction
            seam = ((first[0] + second[0]) / 2, (first[1] + second[1]) / 2)
            control = tuple((seam[i] - u * u * start[i] - fraction * fraction * end[i])
                            / (2 * u * fraction) for i in range(2))
            heading = math.atan2(uy, ux)
            turn = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
            curve = {
                "control": list(control), "headings": [heading, heading + turn], "seam": fraction,
                "corridors": [
                    {"start": [a[0] + uy * offset, a[1] - ux * offset],
                     "end": list(first), "width": lane_width},
                    {"start": list(second), "end": [b[0] + vy * offset, b[1] - vx * offset],
                     "width": lane_width},
                ],
            }
        self._check_road_transport_path(edge, following, start, end, control if curve else None, length, width)
        # This is inferred from OSM tags and the game's scaled widths, not surveyed lane geometry.
        road = {"edge_id": edge.id, "way": edge.way, "width": lane_width, "offset": offset, "estimated": True}
        lane = {"start": list(start), "end": list(end), "speed": 5.0, "road": road}
        if following:
            lane["transition"] = {"at": math.dist(start, end) * fraction if curve else incoming - setback,
                                  "edge_id": following.id, "way": following.way}
        if curve:
            lane["curve"] = curve
        try:
            return self._queue_synthetic_transport_birth(session, {**actor, "lane": lane})
        except SimulationError as error:
            if curve and str(error) == "Curve swept envelope is not proven safe":
                raise RuleError("Road continuation swept envelope is not proven safe.") from error
            raise

    def _check_road_transport_path(
        self, edge: Edge, following: Edge | None, start: Point, end: Point,
        control: Point | list[float] | None, length: float, width: float,
    ) -> None:
        radius = math.hypot(length, width) / 2
        left, top, right, bottom = self.roads.bounds
        if any(not (left + radius <= p[0] <= right - radius and top + radius <= p[1] <= bottom - radius)
               for p in ((start, end, control) if control is not None else (start, end))):
            raise RuleError("Estimated road lane leaves the map bounds.")
        deviation = math.dist(control, ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)) / 2 if control is not None else 0
        for other in self.roads.edges.values():
            if ((other.way == edge.way and {other.a, other.b} == {edge.a, edge.b})
                    or (following and other.way == following.way
                        and {other.a, other.b} == {following.a, following.b})):
                continue
            c, d = self.roads.nodes[other.a], self.roads.nodes[other.b]
            margin = self.roads.radius(other) + (radius + deviation if control is not None else width / 2) + .25
            if (max(start[0], end[0]) + margin < min(c[0], d[0])
                    or min(start[0], end[0]) - margin > max(c[0], d[0])
                    or max(start[1], end[1]) + margin < min(c[1], d[1])
                    or min(start[1], end[1]) - margin > max(c[1], d[1])):
                continue
            if segment_distance(start, end, c, d) <= margin:
                raise RuleError("Estimated road lane is near another road.")

    def _road_population_pairs(self) -> list[tuple[str, str]]:
        # The loaded road graph is static; session closures are checked at each birth.
        if self._road_population_candidates is not None:
            return list(self._road_population_candidates)
        length, width = DRIVING["taxi_length"], DRIVING["taxi_width"]
        setback = max(10.0, length)

        def eligible(edge: Edge) -> bool:
            return (edge.oneway and not edge.wrongway and not edge.restricted
                    and (edge.layer, edge.bridge, edge.tunnel, edge.covered) == ("0", "no", "no", "no")
                    and bool(edge.width_source) and edge.width_source.startswith("estimated-osm-lanes-times-3m")
                    and isinstance(edge.lanes, str) and edge.lanes.isascii() and edge.lanes.isdecimal()
                    and 1 <= int(edge.lanes) <= 4)

        pairs = []
        for edge in sorted(self.roads.edges.values(), key=lambda value: value.id):
            if not eligible(edge):
                continue
            a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
            incoming_length = math.dist(a, b)
            if incoming_length - setback < length or incoming_length > INTERNAL_POPULATION_MAX_PAIR_LENGTH:
                continue
            for following in sorted(self.roads.outgoing.get(edge.b, ()), key=lambda value: value.id):
                outgoing_length = math.dist(b, self.roads.nodes[following.b])
                if (not eligible(following) or following.b == edge.a or following.lanes != edge.lanes
                        or self.roads.radius(following) != self.roads.radius(edge)
                        or self.roads.neighbors.get(edge.b) != {edge.a, following.b}
                        or outgoing_length - setback < length + width + 2
                        or incoming_length + outgoing_length > INTERNAL_POPULATION_MAX_PAIR_LENGTH
                        or not self.roads.legal(edge, following, (edge.way,))):
                    continue
                pairs.append((edge.id, following.id))
        self._road_population_candidates = tuple(pairs)
        return pairs

    def _continue_road_population(self, session: Session, transport: TransportSimulation) -> None:
        if transport.pending_birth is not None:
            return
        finished = [
            actor_id for actor_id, actor in transport.actors.items()
            if ("curve" in actor.get("lane", {}) and actor.get("curve_progress") == 1
                and not actor.get("reserved") and not actor.get("blocked")
                and actor.get("motorcycle_lifecycle", {}).get("phase", "riding") == "riding")
        ]
        if not finished:
            return
        candidates: dict[str, list[str]] = {}
        for first, second in self._road_population_pairs():
            candidates.setdefault(first, []).append(second)
        for actor_id in sorted(finished):
            actor = transport.actors[actor_id]
            old_lane = actor.get("lane", {})
            edge_id = old_lane["transition"]["edge_id"]
            for next_id in candidates.get(edge_id, []):
                scratch = replace(session, transport=TransportSimulation(), _synthetic_birth=None)
                data = {key: actor[key] for key in ("id", "kind", "length", "width", "mass")}
                try:
                    candidate = self._queue_road_transport_birth(scratch, edge_id, data, next_id)
                    lane = candidate["lane"]
                    if "curve" not in lane:
                        continue
                    curve = lane["curve"]
                    start, end = [actor["x"], actor["y"]], lane["end"]
                    delta = math.atan2(math.sin(actor["heading"] - curve["headings"][0]),
                                       math.cos(actor["heading"] - curve["headings"][0]))
                    if abs(delta) > 1e-8:
                        continue
                    incoming = curve["corridors"][0]["end"]
                    outgoing = curve["corridors"][1]["start"]
                    first_length, second_length = math.dist(start, incoming), math.dist(outgoing, end)
                    if not first_length or not second_length:
                        continue
                    fraction = first_length / (first_length + second_length)
                    seam = [(incoming[i] + outgoing[i]) / 2 for i in range(2)]
                    u = 1 - fraction
                    control = [(seam[i] - u * u * start[i] - fraction * fraction * end[i])
                               / (2 * u * fraction) for i in range(2)]
                    turn = curve["headings"][1] - curve["headings"][0]
                    headings = [actor["heading"], actor["heading"] + turn]
                    vectors = [(control[0] - start[0], control[1] - start[1]),
                               (end[0] - control[0], end[1] - control[1])]
                    if any(dx * math.cos(heading) + dy * math.sin(heading) < math.hypot(dx, dy) / math.sqrt(2)
                           or not math.hypot(dx, dy)
                           for (dx, dy), heading in zip(vectors, headings)):
                        continue
                    lane["start"] = start
                    lane["transition"]["at"] = math.dist(start, end) * fraction
                    curve.update(control=control, headings=headings, seam=fraction)
                    self._check_road_transport_path(self.roads.edges[edge_id], self.roads.edges[next_id],
                                                    start, end, control, actor["length"], actor["width"])
                    updated = deepcopy(actor)
                    updated.update(lane=lane, curve_progress=0)
                    snapshot = transport.snapshot()
                    snapshot["actors"] = [updated if item["id"] == actor_id else item
                                          for item in snapshot["actors"]]
                    TransportSimulation.from_snapshot(snapshot)
                except (RuleError, SimulationError) as error:
                    logger.debug("Internal road continuation deferred for %s on %s -> %s: %s",
                                 actor_id, edge_id, next_id, error)
                    continue
                transport.actors[actor_id] = updated
                break

    def _population_can_continue(self, session: Session, actor: dict, starting_edges: set[str]) -> bool:
        lane = actor["lane"]
        if "curve" not in lane or lane["transition"]["edge_id"] not in starting_edges:
            return False
        future = deepcopy(actor)
        future.update(x=lane["end"][0], y=lane["end"][1],
                      heading=lane["curve"]["headings"][1], speed=0, vx=0, vy=0, curve_progress=1)
        try:
            transport = TransportSimulation([future])
        except SimulationError as error:
            logger.debug("Internal road continuation unavailable for %s: %s", actor["id"], error)
            return False
        scratch = replace(session, transport=transport, _synthetic_birth=None)
        self._continue_road_population(scratch, transport)
        return transport.actors[actor["id"]]["lane"]["road"]["edge_id"] != lane["road"]["edge_id"]

    def _schedule_road_population(self, session: Session, transport: TransportSimulation) -> None:
        if len(transport.actors) >= INTERNAL_POPULATION_CAP:
            return
        kind, mass = INTERNAL_POPULATION_FLEET[session._population_fleet_index % len(INTERNAL_POPULATION_FLEET)]
        dimensions = TRAFFIC_ARCHETYPE_DIMENSIONS[kind]
        actor = {
            "id": f"internal-road-{session._population_birth_number + 1}",
            "kind": kind, "length": dimensions["length"],
            "width": dimensions["width"], "mass": mass,
        }
        pairs = self._road_population_pairs()
        distant, nearby = [], []
        for pair in pairs:
            target = distant if math.dist(session.point, self.roads.nodes[self.roads.edges[pair[0]].a]) > 600 else nearby
            target.append(pair)
        pairs = distant + nearby
        if pairs:
            seed = sum((index + 1) * ord(char) for index, char in enumerate(session.id))
            offset = (seed % (len(distant) or len(pairs)) + session._population_scan_cursor) % len(pairs)
            pairs = pairs[offset:] + pairs[:offset]
        last_error = None
        last_pair = None
        attempts = 0
        player = {"id": "__player__", "x": session.point[0], "y": session.point[1],
                  "length": DRIVING["taxi_length"], "width": DRIVING["taxi_width"]}
        others = [*transport.actors.values(), player]
        remaining = max(0, len(pairs) - session._population_fleet_scanned)
        scan = pairs[:min(INTERNAL_POPULATION_SCAN_LIMIT, remaining)]
        starting_edges = {first for first, _ in pairs}
        prefer_continuation = any(next_edge in starting_edges for _, next_edge in scan)
        fallback = None
        selected = None
        for edge_id, next_edge_id in scan:
            attempts += 1
            edge = self.roads.edges[edge_id]
            x, y = self.roads.nodes[edge.a]
            # Bound every possible lane birth from the incoming edge's start.
            uncertainty = math.hypot(max(10.0, dimensions["length"]) + dimensions["length"] / 2,
                                     self.roads.radius(edge))
            if birth_clearance_blocked({**actor, "x": x, "y": y}, others, player["id"], uncertainty):
                last_error, last_pair = RuleError("Current admission clearance is unavailable."), (edge_id, next_edge_id)
                continue
            try:
                candidate = self._queue_road_transport_birth(session, edge_id, actor, next_edge_id)
            except (RuleError, SimulationError) as error:
                last_error, last_pair = error, (edge_id, next_edge_id)
                continue
            if birth_clearance_blocked(candidate, others, player["id"]):
                session._synthetic_birth = None
                last_error, last_pair = RuleError("Current admission clearance is unavailable."), (edge_id, next_edge_id)
                continue
            birth = session._synthetic_birth
            session._synthetic_birth = None
            if not prefer_continuation or self._population_can_continue(session, candidate, starting_edges):
                selected = birth
                break
            if fallback is None:
                fallback = birth
        if selected is not None or fallback is not None:
            session._population_scan_cursor += attempts
            transport.schedule_external_birth(selected if selected is not None else fallback)
            session._population_birth_number += 1
            session._population_fleet_index += 1
            session._population_fleet_scanned = 0
            return
        session._population_scan_cursor += attempts
        session._population_fleet_scanned += attempts
        if pairs and session._population_fleet_scanned >= len(pairs):
            session._population_fleet_index += 1
            session._population_fleet_scanned = 0
        if last_error:
            logger.warning("Internal road population birth deferred on edges %s -> %s: %s: %s",
                           *last_pair, type(last_error).__name__, last_error)
        else:
            logger.warning("Internal road population birth deferred: no compatible graph route.")

    def _traffic_wait_corridor_proven(self, lane: dict) -> bool:
        road = lane["road"]
        key = (road["edge_id"], road["way"], road["width"], road["offset"], lane["speed"],
               *lane["start"], *lane["end"])
        if key in self._traffic_wait_corridors:
            return self._traffic_wait_corridors[key]
        edge = self.roads.edges.get(road["edge_id"])
        proven = bool(edge and edge.way == road["way"] and not edge.wrongway
                      and edge.oneway and not edge.restricted and road["estimated"]
                      and (edge.layer, edge.bridge, edge.tunnel, edge.covered) == ("0", "no", "no", "no")
                      and edge.width_source and edge.width_source.startswith("estimated-osm-lanes-times-3m")
                      and isinstance(edge.lanes, str) and edge.lanes.isascii() and edge.lanes.isdecimal()
                      and 1 <= int(edge.lanes) <= 4 and lane["speed"] == 5.0
                      and abs(road["width"] - 2 * self.roads.radius(edge) / int(edge.lanes)) < 1e-8
                      and abs(road["offset"] - (2 * self.roads.radius(edge) - road["width"]) / 2) < 1e-8)
        if proven:
            a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
            start, end = lane["start"], lane["end"]
            vx, vy = b[0] - a[0], b[1] - a[1]
            dx, dy = end[0] - start[0], end[1] - start[1]
            edge_length, lane_length = math.hypot(vx, vy), math.hypot(dx, dy)
            first, last = project(start, a, b), project(end, a, b)
            proven = (
                edge_length > 0 and lane_length > 0 and vx * dx + vy * dy > 0
                and abs(vx * dy - vy * dx) <= 1e-9 * edge_length * lane_length
                and first[2] > 0 and last[2] < 1 and first[2] < last[2]
                and abs(first[1] - road["offset"]) < 1e-6
                and abs(last[1] - road["offset"]) < 1e-6
                and road["offset"] + road["width"] / 2 <= self.roads.radius(edge) + 1e-8
            )
        if proven:
            for other in self.roads.edges.values():
                if other.way == edge.way and {other.a, other.b} == {edge.a, edge.b}:
                    continue
                c, d = self.roads.nodes[other.a], self.roads.nodes[other.b]
                margin = self.roads.radius(other) + road["width"] / 2 + 1e-6
                if (max(start[0], end[0]) + margin < min(c[0], d[0])
                        or min(start[0], end[0]) - margin > max(c[0], d[0])
                        or max(start[1], end[1]) + margin < min(c[1], d[1])
                        or min(start[1], end[1]) - margin > max(c[1], d[1])):
                    continue
                if segment_distance(start, end, c, d) <= margin:
                    proven = False
                    break
        if len(self._traffic_wait_corridors) >= MAX_ACTORS:
            self._traffic_wait_corridors.clear()
        self._traffic_wait_corridors[key] = proven
        return proven

    def _traffic_wait_tick(self, before: dict, transport: TransportSimulation,
                           player: dict, closed: set[int], boarding: bool) -> tuple[dict[str, str], set[str]]:
        observed, waiting = {}, set()
        candidates = []
        contacts = {actor_id for event in transport.events if event["type"] in {"contact", "blocked"}
                    for actor_id in event["actors"]}
        for actor_id, old in before.items():
            new = transport.actors.get(actor_id)
            lane = old.get("lane", {})
            road = lane.get("road")
            if (not new or not road or set(lane) != {"start", "end", "speed", "road"}
                    or new.get("lane") != lane or road["way"] in closed
                    or old.get("motorcycle_lifecycle") or new.get("motorcycle_lifecycle")
                    or road["edge_id"] not in self.roads.edges
                    or self.roads.edges[road["edge_id"]].way != road["way"]):
                continue
            observed[actor_id] = road["edge_id"]
            if (boarding or actor_id in contacts or "__player__" in contacts
                    or old.get("blocked") or new.get("blocked")
                    or player["edge"] != road["edge_id"] or player["speed"] <= .1
                    or old["x"] != new["x"] or old["y"] != new["y"]
                    or old["vx"] != 0 or old["vy"] != 0 or new["vx"] != 0 or new["vy"] != 0):
                continue
            start, end = lane["start"], lane["end"]
            dx, dy = end[0] - start[0], end[1] - start[1]
            length = math.hypot(dx, dy)
            dx, dy = dx / length, dy / length
            def geometry(body: dict) -> tuple[float, float, float, float, float]:
                ox, oy = body["x"] - start[0], body["y"] - start[1]
                cosine = math.cos(body["heading"]) * dx + math.sin(body["heading"]) * dy
                sine = -math.sin(body["heading"]) * dx + math.cos(body["heading"]) * dy
                forward = (body["length"] * abs(cosine) + body["width"] * abs(sine)) / 2
                across = (body["length"] * abs(sine) + body["width"] * abs(cosine)) / 2
                return ox * dx + oy * dy, -ox * dy + oy * dx, forward, across, cosine
            ap, aside, af, aw, ac = geometry(old)
            pp, pside, pf, pw, pc = geometry(player)
            if (ac < .999999 or abs(aside) + aw > road["width"] / 2 - 1e-8
                    or ap - af < 0 or ap + af >= length
                    or not self._traffic_wait_corridor_proven(lane)):
                continue
            candidates.append((ap, actor_id, lane, (ap, aside, af, aw), (pp, pside, pf, pw, pc), length))
        leaders = []
        for _, actor_id, lane, (ap, aside, af, aw), player_pose, length in sorted(
            candidates, key=lambda item: (-item[0], item[1])
        ):
            road_width = lane["road"]["width"]
            possible_leaders = [player_pose, *(pose for other_lane, pose in leaders if other_lane == lane)]
            for pp, pside, pf, pw, pc in possible_leaders:
                gap = pp - pf - ap - af
                if (pc >= .999999 and abs(pside) + pw <= road_width / 2 - 1e-8
                        and abs(aside - pside) < aw + pw and pp + pf < length
                        and pp > ap and -1e-8 <= gap <= LANE_GAP):
                    waiting.add(actor_id)
                    leaders.append((lane, (ap, aside, af, aw, 1.0)))
                    break
        return observed, waiting

    @staticmethod
    def _clear_traffic_waits(session: Session) -> None:
        for actor_id, (edge_id, _) in session._traffic_waits.items():
            session.travel_times.clear_wait(edge_id, actor_id)
        session._traffic_waits.clear()

    @staticmethod
    def _accept_traffic_wait_ticks(session: Session, ticks: list, started: float) -> None:
        for index, (observed, waiting) in enumerate(ticks):
            now = started + index / 60
            for actor_id, (edge_id, active) in list(session._traffic_waits.items()):
                if observed.get(actor_id) != edge_id:
                    session.travel_times.clear_wait(edge_id, actor_id)
                    del session._traffic_waits[actor_id]
                elif active and actor_id not in waiting:
                    session.travel_times.stop_wait(edge_id, actor_id, now)
                    session._traffic_waits[actor_id] = (edge_id, False)
            for actor_id in sorted(waiting):
                edge_id = observed[actor_id]
                if actor_id not in session._traffic_waits or not session._traffic_waits[actor_id][1]:
                    session.travel_times.start_wait(edge_id, actor_id, now)
                    session._traffic_waits[actor_id] = (edge_id, True)

    def replay_drive_inputs(
        self, session: Session, payload: dict,
        transport: TransportSimulation | None = None,
    ) -> tuple[dict, dict[str, float | bool], list[dict], list[tuple[dict[str, str], set[str]]]]:
        transport = transport or session.transport
        step = 1 / 60
        x, y = session.point
        heading, speed = session.heading, 0 if session.boarding else session.speed
        edge = self.roads.edges[session.edge]
        drive = session.drive_state.copy()
        trail = []
        admissions = []
        traffic_ticks = []

        def sign(value: float) -> int:
            return (value > 0) - (value < 0)

        def difference(first: float, second: float) -> float:
            return math.atan2(math.sin(first - second), math.cos(first - second))

        def resolve_transport_contact() -> None:
            nonlocal x, y, speed, edge
            before = deepcopy(transport.actors) if self._synthetic_transport_prototype_enabled and not transport.paused else None
            player = {"x": x, "y": y, "heading": heading, "speed": speed, "edge": edge.id,
                      "length": DRIVING["taxi_length"], "width": DRIVING["taxi_width"]}
            actor = transport.step_external_actor({
                "id": "__player__",
                "kind": "taxi",
                "x": x,
                "y": y,
                "heading": heading,
                "speed": speed,
                "length": DRIVING["taxi_length"],
                "width": DRIVING["taxi_width"],
                "mass": 1500,
                "road_edge": edge.id,
            }, closed_ways=session.closed)
            if not transport.paused:
                admissions.extend(event.copy() for event in transport.events if event["type"] == "admission")
                if before is not None:
                    traffic_ticks.append(self._traffic_wait_tick(before, transport, player, session.closed, bool(session.boarding)))
            if not any("__player__" in event["actors"] for event in transport.events):
                return

            desired = (actor["x"], actor["y"])
            constrained, contact_edge, blocked, _ = self.roads.constrain(
                (x, y), desired, heading, edge, session.closed,
                session.selected_exit, session.selected_junction,
            )
            x, y = constrained
            selected_edge = edge if blocked and math.dist(constrained, desired) > 0.05 else contact_edge
            transport.refresh_external_blocks({
                **actor, "x": x, "y": y, "speed": speed, "road_edge": selected_edge.id,
            })
            if blocked and math.dist(constrained, desired) > 0.05:
                speed *= 0.5
                drive["slip"] = 0
                return
            edge = contact_edge
            forward_x, forward_y = math.cos(heading), math.sin(heading)
            speed = max(-4, min(
                self.roads.speed_limit(edge, (x, y), heading),
                actor["vx"] * forward_x + actor["vy"] * forward_y,
            ))
            lateral = -actor["vx"] * forward_y + actor["vy"] * forward_x
            drive["slip"] = max(-0.4, min(0.4, math.atan2(lateral, max(abs(speed), 0.05))))

        for raw_controls in payload["ticks"]:
            if session.boarding:
                resolve_transport_contact()
                trail.append({"x": x, "y": y, "heading": heading})
                continue
            controls = {
                name: raw_controls.get(name, False)
                for name in ("gas", "brake", "handbrake", "handbrake_pressed", "left", "right")
            }
            surface = self.roads.surface(edge, (x, y), heading)
            grade = surface["grade"]
            gravity = 9.81 * grade / math.sqrt(1 + grade * grade)
            max_speed = min(DRIVING["max_speed"], self.roads.speed_limit(edge, (x, y), heading))
            acceleration = (
                DRIVING["upgraded_acceleration"]
                if "engine" in session.upgrades
                else DRIVING["acceleration"]
            )
            before = speed
            steering = int(controls["right"]) - int(controls["left"])
            handbrake = controls["handbrake"] or controls["handbrake_pressed"]
            start_slide = (
                handbrake and not drive["handbrake_down"] and steering and before >= 8
                and not drive["slip"] and not drive["drift_entry"]
            )
            drive["handbrake_down"] = controls["handbrake"]
            if handbrake:
                speed = sign(speed) * max(0, abs(speed) - 28 * step)
            elif controls["brake"]:
                speed = (
                    max(0, speed - 19 * step) if speed > 0
                    else max(-4, speed - 3 * step) if speed < 0
                    else -3 * step if session.fuel > 0 else 0
                )
            elif controls["gas"] and session.fuel > 0:
                speed = (
                    min(0, speed + 19 * step) if speed < 0
                    else min(max_speed, speed + acceleration * step)
                )
            else:
                speed = sign(speed) * max(0, abs(speed) - 2.8 * step)
            if abs(before) > .05 or controls["gas"] or controls["brake"]:
                adjusted = speed - gravity * step
                if handbrake or (controls["brake"] and before > 0) or (controls["gas"] and before < 0):
                    speed = sign(before) * max(0, sign(before) * adjusted)
                else:
                    speed = adjusted
            speed = max(-4, min(max_speed, speed))
            if session.fuel <= 0:
                speed = sign(before) * min(
                    max(0, abs(before) - 2.8 * step),
                    max(0, sign(before) * speed),
                )

            braking = max(0, min(1, (before - 3) / 5))
            pedal_grip = 1 - braking * (1 - (.30 if handbrake else .65 if controls["brake"] else 1))
            slide_grip = 1 - .70 * min(1, abs(drive["slip"]) / .40)
            target_grip = min(pedal_grip, slide_grip)
            drive["grip"] = max(drive["grip"] - 5 * step, min(drive["grip"] + 2 * step, target_grip))
            steering_before = drive["steering_input"]
            if steering == 0:
                eased = -math.expm1(-step / .08)
                drive["steering_input"] = steering_before * (1 - eased)
                steering_travel = steering_before * .08 * eased
                drive["steering_target"] = 0
            else:
                if drive["steering_target"] != steering:
                    drive["steering_target"] = steering
                    drive["steering_start"] = steering_before
                    drive["steering_elapsed"] = 0
                duration = .2
                start = drive["steering_elapsed"]
                end = min(duration, start + step)
                ramp = end - start
                change = steering - drive["steering_start"]
                drive["steering_input"] = drive["steering_start"] + change * (end / duration) ** 2
                steering_travel = (
                    drive["steering_start"] * ramp
                    + change * (end**3 - start**3) / (3 * duration**2)
                    + steering * (step - ramp)
                )
                drive["steering_elapsed"] = end

            previous_heading = heading
            if abs(speed) > .05:
                drifting = handbrake or abs(drive["slip"]) >= .02 or bool(drive["drift_entry"])
                manual = (
                    steering_travel * payload.get("steering_sensitivity", 2.5)
                    * (1.4 if drifting else 1) * drive["grip"]
                    * max(-1, min(1, speed / 3))
                )
                if self.roads.radius(edge) * 2 <= DRIVING["taxi_width"] * 2:
                    a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
                    _, _, fraction = project((x, y), a, b)
                    road_angle = self.roads.angle(edge)
                    towards_end = speed * math.cos(heading - road_angle) > 0
                    distance_to_end = (1 - fraction if towards_end else fraction) * edge.length
                    alignment = difference(road_angle, heading)
                    if abs(alignment) > math.pi / 2:
                        alignment = difference(road_angle + math.pi, heading)
                    if (
                        distance_to_end > DRIVING["taxi_length"]
                        and abs(alignment) < math.pi / 6 - 1e-12
                        and steering * sign(speed) * alignment > 0
                    ):
                        rotation = sign(alignment) * min(
                            abs(alignment),
                            max(0, manual * sign(alignment))
                            + drive["grip"] * abs(alignment) * -math.expm1(-step / .25),
                        )
                        if self.roads.rotation_fits((x, y), heading, heading + rotation, edge):
                            manual = rotation
                heading += manual

            slip = drive["slip"]
            slip *= math.exp(-step / (.60 / 3.3 if steering * slip > 0 else .60))
            if start_slide:
                drive["drift_entry"] = steering * .20
            if speed < 3:
                drive["drift_entry"] = 0
            if drive["drift_entry"]:
                remaining = abs(drive["drift_entry"])
                next_entry = max(0, remaining - step)
                direction = sign(drive["drift_entry"])
                ease = lambda value: value * value * (3 - 2 * value)
                yaw = direction * .40 * (ease(remaining / .20) - ease(next_entry / .20))
                heading += yaw
                slip -= yaw
                drive["drift_entry"] = direction * next_entry
            drive["slip"] = slip if drive["drift_entry"] or abs(speed * math.sin(slip)) >= .25 else 0
            brake_time = drive["brake_time"]
            drive["brake_time"] = (
                min(.2, brake_time + step)
                if (controls["brake"] or controls["handbrake"]) and speed >= 3
                and (brake_time > 0 or before >= 7)
                else 0
            )

            old_x, old_y = x, y
            touching = not self.roads.body_fits((x, y), heading, edge, .02)
            if touching:
                speed *= math.exp(-step * (2 if speed < 0 else 1))
            travel_heading = heading + drive["slip"]
            desired = (
                x + math.cos(travel_heading) * speed * step,
                y + math.sin(travel_heading) * speed * step,
            )
            exit_edge = self.roads.edges.get(session.selected_exit)
            if (
                exit_edge and edge.b == session.selected_junction
                and exit_edge.a == session.selected_junction
                and speed > 0 and exit_edge.way not in session.closed
            ):
                node = self.roads.nodes[session.selected_junction]
                incoming_angle = self.roads.angle(edge)
                distance = (
                    (node[0] - x) * math.cos(incoming_angle)
                    + (node[1] - y) * math.sin(incoming_angle)
                )
                forward_travel = (
                    (desired[0] - x) * math.cos(incoming_angle)
                    + (desired[1] - y) * math.sin(incoming_angle)
                )
                if (
                    distance >= -1e-8 and distance <= forward_travel + 1e-8
                    and forward_travel > 0
                ):
                    arrival, _, arrival_blocked, _ = self.roads.constrain(
                        (x, y), node, heading, edge,
                        session.closed - ({edge.way} if edge.way in session.closed else set()),
                        session.selected_exit, session.selected_junction,
                    )
                    outgoing_heading = self.roads.angle(exit_edge)
                    if (
                        not arrival_blocked
                        and math.dist(arrival, node) <= 1e-6
                        and self.roads.rotation_fits(node, heading, outgoing_heading, edge)
                    ):
                        remaining = max(0, speed * step - distance)
                        departure_target = (
                            node[0] + math.cos(outgoing_heading) * remaining,
                            node[1] + math.sin(outgoing_heading) * remaining,
                        )
                        departure, departure_edge, departure_blocked, _ = self.roads.constrain(
                            node, departure_target, outgoing_heading, exit_edge,
                            session.closed, session.selected_exit, session.selected_junction,
                        )
                        x, y = departure
                        edge = departure_edge if departure_blocked else exit_edge
                        trail.append({"x": node[0], "y": node[1], "heading": heading})
                        heading = outgoing_heading
                        drive["slip"] = drive["drift_entry"] = 0
                        speed = min(
                            speed,
                            self.roads.speed_limit(edge, (x, y), heading),
                        )
                        resolve_transport_contact()
                        trail.append({"x": x, "y": y, "heading": heading})
                        continue
            blocked = session.closed - ({edge.way} if edge.way in session.closed else set())
            constrained, edge, is_blocked, closed = self.roads.constrain(
                (x, y), desired, heading, edge, blocked,
                session.selected_exit, session.selected_junction,
            )
            x, y = constrained
            if is_blocked:
                drive["slip"] = drive["drift_entry"] = 0
                if math.dist((x, y), (old_x, old_y)) < 1e-7:
                    speed = sign(speed) * min(abs(speed), 3)
            contact = touching or not self.roads.body_fits((x, y), heading, edge, .02)
            if not touching and (contact or is_blocked) and not closed:
                speed *= math.exp(-step * (2 if speed < 0 else 1))
            max_speed = self.roads.speed_limit(edge, (x, y), heading)
            speed = min(speed, max_speed)
            resolve_transport_contact()
            trail.append({"x": x, "y": y, "heading": heading})

        replayed = {
            **payload,
            "x": x,
            "y": y,
            "heading": heading,
            "speed": speed,
            "trail": trail,
        }
        return replayed, drive, admissions, traffic_ticks

    def update_position(self, session: Session, payload: dict) -> bool:
        point = (float(payload["x"]), float(payload["y"]))
        speed, heading = float(payload["speed"]), float(payload["heading"])
        elapsed = float(payload["dt"])
        old = session.point
        distance = math.dist(old, point)
        if not all(math.isfinite(v) for v in (*point, speed, heading, elapsed)):
            raise RuleError("Movement must contain finite numbers.")
        left, top, right, bottom = self.roads.bounds
        if not (left <= point[0] <= right and top <= point[1] <= bottom):
            raise RuleError("Outside the playable district. Use Return to road.")
        if not -4 <= speed <= DRIVING["max_speed"] or not 0 <= elapsed <= 4:
            raise RuleError("Invalid speed or movement interval.")
        if session.paused and (distance > 0.5 or elapsed > 0.01):
            raise RuleError("Resume the game before driving.")
        if session.boarding and (distance > 0.01 or abs(speed) > 0.01):
            raise RuleError("Wait for the passenger to finish boarding before driving.")
        if distance > elapsed * DRIVING["max_speed"] + 6:
            raise RuleError("Movement jumped too far. Pause and return to the road.")
        previous = self.roads.edges[session.edge]
        surface_speed_budget = self.roads.speed_limit(previous, old, session.heading)
        escaping_closure = previous.way if previous.way in session.closed else None
        history = session.history
        warning = session.warning
        cursor = old
        total_distance = 0.0
        trail = [
            *payload.get("trail", []),
            {"x": point[0], "y": point[1], "heading": heading},
        ]
        queue_taxis = self.taxi_queue_poses(session)
        queue_clear_cache = {}
        corridor_cache = {}
        taxi_collision = False
        session.pedestrian_collision = False
        accepted_trail = [old]
        confirmed_heading = session.heading
        for trail_index, sample in enumerate(trail):
            destination = (float(sample["x"]), float(sample["y"]))
            sample_heading = float(sample["heading"])
            if not all(math.isfinite(v) for v in (*destination, sample_heading)):
                raise RuleError("Movement must contain finite numbers.")
            segment = math.dist(cursor, destination)
            total_distance += segment
            if total_distance > elapsed * DRIVING["max_speed"] + 6:
                raise RuleError(
                    "Movement jumped too far. Pause and return to the road."
                )
            steps = max(1, math.ceil(segment / 0.4))
            origin = cursor
            sample_cursor = cursor
            for i in range(1, steps + 1):
                sample_point = (
                    origin[0] + (destination[0] - origin[0]) * i / steps,
                    origin[1] + (destination[1] - origin[1]) * i / steps,
                )
                queue_key = (
                    round(sample_point[0], 2), round(sample_point[1], 2),
                    round(sample_heading, 3),
                )
                queue_clear = queue_clear_cache.get(queue_key)
                if queue_clear is None:
                    queue_clear = self.taxi_queue_clear(
                        sample_point, sample_heading, previous, queue_taxis
                    )
                    queue_clear_cache[queue_key] = queue_clear
                if (segment > 1e-8 or abs(sample_heading - session.heading) > 1e-8) and not queue_clear:
                    total_distance -= math.dist(sample_cursor, destination)
                    point, heading, speed = sample_cursor, confirmed_heading, 0
                    taxi_collision = True
                    break
                corridor_key = (
                    round(sample_point[0], 2), round(sample_point[1], 2),
                    round(sample_heading, 3), previous.id,
                    session.selected_exit, session.selected_junction,
                )
                match = corridor_cache.get(corridor_key)
                if match is None:
                    match = self.roads.corridor_match(
                        sample_point,
                        sample_heading,
                        previous,
                        session.selected_exit,
                        session.selected_junction,
                        check_body=segment > 1e-8,
                        allowance=(
                            self.roads.penetration(sample_cursor, sample_heading, previous)
                            if segment > 1e-8
                            else 0
                        ),
                        closed=session.closed - {escaping_closure},
                    )
                    corridor_cache[corridor_key] = match
                if match is None:
                    physical = self.roads.corridor_match(
                        sample_point,
                        sample_heading,
                        previous,
                        session.selected_exit,
                        session.selected_junction,
                        check_body=False,
                    )
                    if physical and physical.edge.way in session.closed:
                        raise RuleError(
                            "Road closed. Reverse or steer onto another road."
                        )
                    raise MovementBoundaryError(
                        sample_point, sample_heading, previous.id, trail_index
                    )
                surface_speed_budget = max(
                    surface_speed_budget,
                    self.roads.speed_limit(match.edge, sample_point, sample_heading),
                )
                if match.edge.way != escaping_closure:
                    escaping_closure = None
                if match.edge.id != previous.id:
                    if previous.b == match.edge.a and previous.a != match.edge.b:
                        warning = (
                            ""
                            if self.roads.legal(previous, match.edge, history)
                            else "restricted"
                        )
                    history = self.roads.history(history, match.edge.way)
                    previous = match.edge
                sample_cursor = sample_point
                confirmed_heading = sample_heading
            if taxi_collision:
                accepted_trail.append(point)
                break
            cursor = destination
            accepted_trail.append(cursor)
        if session.paused and total_distance > 0.01:
            raise RuleError("Resume the game before driving.")
        if session.fuel <= 0 and (
            abs(speed) > abs(session.speed) + 1e-6
            or speed * session.speed < 0
            or total_distance > abs(session.speed) * elapsed + 0.01
        ):
            raise RuleError("Out of fuel. Let the taxi stop before calling recovery.")
        if total_distance > elapsed * surface_speed_budget + 6:
            raise RuleError("Movement exceeds the road's slope speed limit.")
        if speed > self.roads.speed_limit(previous, point, heading) + 1e-6:
            raise RuleError("Speed exceeds this road's slope limit.")
        session.edge, session.history, session.warning = previous.id, history, warning
        if session.selected_junction:
            node = self.roads.nodes[session.selected_junction]
            if previous.id == session.selected_exit or math.dist(point, node) > 61.5:
                session.selected_exit = session.selected_junction = None
        session.point, session.speed, session.heading = point, speed, heading
        session.elapsed += elapsed
        if session.phase == "onboard":
            before = max(0, session.meter_distance - METER_BASE_DISTANCE)
            session.meter_distance += total_distance
            distance_units = (
                max(0, session.meter_distance - METER_BASE_DISTANCE) - before
            ) / METER_INCREMENT_DISTANCE
            waiting_units = (
                elapsed / METER_WAIT_SECONDS
                if elapsed > 0
                and total_distance / elapsed
                < METER_INCREMENT_DISTANCE / METER_WAIT_SECONDS
                else 0
            )
            session.meter_units += max(distance_units, waiting_units)
            session.fare = urban_meter(session.meter_units) + session.extra_fare
        efficiency = 0.65 if "efficiency" in session.upgrades else 1
        session.fuel = max(0, session.fuel - total_distance * 0.006 * efficiency)
        if session.fuel <= 0 and session.phase == "onboard" and abs(session.speed) <= 0.01:
            session.money = round(session.money - 100, 1)
            offset = self.roads.radius(previous) + 0.8
            session.boarding = {
                "point": (
                    point[0] + math.sin(heading) * offset,
                    point[1] - math.cos(heading) * offset,
                ),
                "starts": session.elapsed,
                "ends": session.elapsed + 1.8,
                "alighting": True,
                "traits": session.traits.data(),
            }
            self.activate_next(session)
        if session.elapsed // 100 > session.incident and self.incident_ways:
            session.incident = int(session.elapsed // 100)
            occupied = self.roads.edges[session.edge].way
            choices = [w for w in self.incident_ways if w != occupied]
            if choices:
                session.closed = {choices[(session.incident - 1) % len(choices)]}
                session.route_key = None
                session.dialogue = "traffic"
        crossing_positions = {
            citizen.id: (citizen, self.citizen_point(citizen),
                         (citizen.walk_link, citizen.walk_origin, citizen.path))
            for citizen in session.citizens
            if citizen.walk_link is not None
            and self.walking.links[citizen.walk_link]["kind"] == "crossing"
        }
        self.advance_city(session, elapsed, payload.get("visible_citizens"))
        self.hit_crossing_citizens(session, accepted_trail, crossing_positions)
        return taxi_collision

    def command(self, session_id: str, seq: int, action: str, payload: dict) -> dict:
        session = self.sessions.get(session_id)
        if session is None:
            raise RuleError("Session expired or server restarted. Start a new shift.")
        if time.monotonic() - session.last_seen > 3600:
            del self.sessions[session_id]
            raise RuleError("Session expired or server restarted. Start a new shift.")
        if seq == session.seq and session.last_response is not None:
            if session.last_request != (action, payload):
                raise RuleError(
                    "A sequence number cannot be reused for a different command."
                )
            return session.last_response
        if seq != session.seq + 1:
            raise RuleError("Commands are out of sequence. Restart the shift.")
        session.last_seen = time.monotonic()
        command_error = None
        taxi_collision = False
        transport_admissions = []
        input_tick_count = None
        input_tick_start = session.input_tick
        if action == "move":
            ticks = payload.get("ticks")
            if ticks is not None:
                if (
                    not isinstance(ticks, list)
                    or len(ticks) > MAX_TICKS_PER_COMMAND
                ):
                    raise RuleError(
                        f"Movement input must contain at most {MAX_TICKS_PER_COMMAND} ticks."
                    )
                for tick in ticks:
                    if not isinstance(tick, dict) or set(tick) - {
                        "gas", "brake", "handbrake", "handbrake_pressed", "left", "right",
                    } or any(type(value) is not bool for value in tick.values()):
                        raise RuleError("Movement input contains invalid controls.")
                elapsed = payload.get("dt")
                if (
                    isinstance(elapsed, bool)
                    or not isinstance(elapsed, (int, float))
                    or not math.isfinite(elapsed)
                    or abs(elapsed - len(ticks) / 60) > 1e-6
                ):
                    raise RuleError("Movement input tick count does not match elapsed time.")
                steering_sensitivity = payload.get("steering_sensitivity", 2.5)
                if (
                    isinstance(steering_sensitivity, bool)
                    or not isinstance(steering_sensitivity, (int, float))
                    or not math.isfinite(steering_sensitivity)
                    or not 0.75 <= steering_sensitivity <= 6
                ):
                    raise RuleError("Movement input has invalid steering sensitivity.")
                input_tick_count = len(ticks)
            if input_tick_count is None:
                taxi_collision = self.update_position(session, payload)
                session.transport.player_road = None
                self._clear_traffic_waits(session)
            else:
                transport = deepcopy(session.transport)
                transport.paused = session.paused
                started = session.elapsed
                replayed, drive_state, transport_admissions, traffic_ticks = self.replay_drive_inputs(
                    session, payload, transport
                )
                if self._synthetic_transport_prototype_enabled and session._synthetic_birth is not None and not session.paused:
                    transport.schedule_external_birth(session._synthetic_birth)
                previous_times, previous_waits = session.travel_times, session._traffic_waits
                if traffic_ticks:
                    session.travel_times = deepcopy(previous_times)
                    session._traffic_waits = previous_waits.copy()
                try:
                    self._accept_traffic_wait_ticks(session, traffic_ticks, started)
                    taxi_collision = self.update_position(session, replayed)
                except Exception:
                    session.travel_times, session._traffic_waits = previous_times, previous_waits
                    raise
                if (not self._synthetic_transport_prototype_enabled or taxi_collision
                        or math.dist(session.point, (replayed["x"], replayed["y"])) >= 1e-8
                        or abs(session.heading - replayed["heading"]) >= 1e-8):
                    session.travel_times, session._traffic_waits = previous_times, previous_waits
                    if not session.paused:
                        self._clear_traffic_waits(session)
                if not input_tick_count:
                    transport.player_road = None
                if not session.paused:
                    transport.refresh_external_blocks({
                        "id": "__player__", "kind": "taxi",
                        "x": session.point[0], "y": session.point[1],
                        "heading": session.heading, "speed": session.speed,
                        "length": DRIVING["taxi_length"], "width": DRIVING["taxi_width"], "mass": 1500,
                        **({"road_edge": session.edge} if input_tick_count else {}),
                    })
                session.drive_state = drive_state
                session.transport = transport
                if self._synthetic_transport_prototype_enabled and not session.paused:
                    session._synthetic_birth = None
                    if self._road_population_prototype_enabled and input_tick_count:
                        self._continue_road_population(session, transport)
                    if (self._road_population_prototype_enabled and input_tick_count
                            and transport.pending_birth is None
                            and transport.tick >= session._population_next_tick):
                        session._population_next_tick = transport.tick + INTERNAL_POPULATION_INTERVAL_TICKS
                        self._schedule_road_population(session, transport)
            if input_tick_count is not None:
                session.input_tick += input_tick_count
        elif action == "pause":
            session.paused = bool(payload["paused"])
            if session.fuel > 0 and not payload.get("preserve_speed", False):
                session.speed = 0
            if session.paused:
                session.drive_state = initial_drive_state()
        elif action == "accept":
            if session.phase in {"pickup", "boarding"} or session.queue:
                raise RuleError("Only one pending phone order is allowed.")
            order_id = payload.get("order")
            order = next(
                (
                    o
                    for o in session.offers
                    if (order_id is None or o.id == order_id)
                    and o.expires > session.elapsed
                ),
                None,
            )
            if order is None:
                raise RuleError("This order is no longer available.")
            pickup_edge = self.stops[order.pickup].edge
            reachable = self.plan(session, pickup_edge, order)
            if not reachable:
                command_error = "pickup_unreachable"
            else:
                order.deadline = session.elapsed + session.rng.uniform(120, 300)
                session.offers.remove(order)
                if session.phase == "onboard":
                    session.queue.append(order)
                else:
                    session.order = order
                    self.display_order(session, order, "pickup", "accepted")
        elif action == "door":
            if session.fuel <= 0:
                raise RuleError("Out of fuel. Call recovery before picking up a passenger.")
            try:
                self.open_door(session, payload["citizen"])
            except NoReachableTrip:
                command_error = "trip_unreachable"
            session.speed = 0
            session.drive_state = initial_drive_state()
        elif action == "service":
            if session.fuel <= 0:
                raise RuleError("Out of fuel. Let the taxi stop first.")
            if session.boarding and session.boarding.get("alighting"):
                raise RuleError("Wait for the passenger to finish getting out.")
            target = self.target(session)
            if target is None and session.phase == "available" and (
                session.taxi_queue or self.roads.bay_at(session.point, self.roads.edges[session.edge])
            ):
                try:
                    self.board_taxi_stand(session)
                except NoReachableTrip:
                    command_error = "trip_unreachable"
            elif target is None or not self.stop_valid(session, target):
                if target and session.phase == "pickup" and target.id in self.taxi_bays:
                    raise RuleError("Stop safely within 13 metres of the taxi stand for pickup.")
                raise RuleError(
                    "Stop at the marked roadside point before picking up or dropping off."
                )
            elif session.phase == "pickup":
                session.phase = session.dialogue = "boarding"
                session.boarding = {
                    "point": session.order.customer_point,
                    "starts": session.elapsed,
                    "ends": session.elapsed + 1.8,
                    "traits": session.traits.data(),
                }
            elif session.phase == "onboard":
                session.speed = 0
                session.drive_state = initial_drive_state()
                session.money = round(session.money + session.fare, 1)
                session.trips += 1
                session.phase = "complete"
                session.dialogue = "arrival"
                offset = self.roads.radius(self.roads.edges[session.edge]) + 0.8
                session.boarding = {
                    "point": (
                        session.point[0] + math.sin(session.heading) * offset,
                        session.point[1] - math.cos(session.heading) * offset,
                    ),
                    "starts": session.elapsed,
                    "ends": session.elapsed + BOARDING_SECONDS
                    + GROUP_MEMBER_DELAY * max(0, len(session.order.members) - 1),
                    "alighting": True,
                    "traits": session.traits.data(),
                }
                if session.order.members:
                    session.boarding["members"] = [member.data() for member in session.order.members]
            session.route_key = None
        elif action == "next":
            if session.fuel <= 0 and session.phase == "onboard":
                raise RuleError("Out of fuel. Let the taxi stop first.")
            if session.phase not in {"complete", "pickup", "onboard"}:
                raise RuleError("Finish or cancel the current order first.")
            self.activate_next(session)
        elif action == "recover":
            if session.boarding:
                raise RuleError(
                    "Wait for the passenger to finish boarding before calling recovery."
                )
            if (session.fuel <= 0 and abs(session.speed) > 0.01) or (
                not session.paused and abs(session.speed) > 0.6
            ):
                raise RuleError("Stop before calling recovery.")
            if session.fuel <= 0 and session.phase == "onboard":
                raise RuleError("Out of fuel. Let the passenger leave first.")
            edge = self.roads.edges[self.depot.edge]
            session.point = self.depot.point
            if session.taxi_queue:
                session.taxi_queues[session.taxi_queue].player = False
                session.taxi_queue = None
            self.sync_citizens(session)
            session.edge, session.heading = edge.id, self.roads.angle(edge)
            session.transport.player_road = None
            self._clear_traffic_waits(session)
            session.history = (edge.way,)
            session.speed, session.paused = 0, True
            session.drive_state = initial_drive_state()
            session.money = min(session.money, max(0, session.money - 20))
            session.selected_exit = session.selected_junction = None
            session.warning = ""
            session.route_key = None
            session.dialogue = "recovery"
        elif action == "refuel":
            if not self.stop_valid(session, self.depot):
                raise RuleError("Stop at the taxi rest stop to refuel.")
            cost = math.ceil((100 - session.fuel) * 0.5)
            if session.money < cost:
                raise RuleError("Not enough earnings to fill the tank.")
            session.money -= cost
            session.fuel = 100
            session.dialogue = "refuel"
        elif action == "upgrade":
            kind = payload["kind"]
            if kind not in {"efficiency", "engine"}:
                raise RuleError("Unknown upgrade.")
            if not self.stop_valid(session, self.depot):
                raise RuleError("Stop at the taxi rest stop to install upgrades.")
            price = {"efficiency": 100, "engine": 160}[kind]
            if kind in session.upgrades or session.money < price:
                raise RuleError("Upgrade already installed or insufficient earnings.")
            session.money -= price
            session.upgrades.append(kind)
            session.dialogue = "upgrade"
        elif action == "select_road":
            self.select_road(session, payload["incoming"], payload["exit"])
            session.drive_state = initial_drive_state()
        else:
            raise RuleError("Unknown game action.")
        session.seq = seq
        session.transport.paused = session.paused
        session.transport.last_seq = seq
        session.last_request = (action, payload.copy())
        result = self.snapshot(session)
        if transport_admissions:
            result["transport"]["admissions"] = transport_admissions
        if command_error:
            result["command_error"] = command_error
        if taxi_collision:
            result["taxi_collision"] = True
        if input_tick_count is not None:
            result["input_ack"] = {
                "seq": seq,
                "tick_start": input_tick_start,
                "tick_end": session.input_tick,
            }
        session.last_response = result
        return result

    def select_road(self, session: Session, incoming_id: str, exit_id: str) -> None:
        incoming = self.roads.edges.get(incoming_id)
        if incoming is None or incoming.id != session.edge:
            raise RuleError("The intersection no longer matches your road.")
        match = self.roads.corridor_match(
            session.point, session.heading, incoming, check_body=False
        )
        _, _, fraction = project(
            session.point, self.roads.nodes[incoming.a], self.roads.nodes[incoming.b]
        )
        if (
            not session.paused
            or not match
            or (1 - fraction) * incoming.length > min(60, incoming.length * 0.8) + 1.5
            or math.cos(session.heading - self.roads.angle(incoming)) <= 0.35
            or not self.roads.junction_choice(incoming, session.closed)
        ):
            raise RuleError("Stop on the approach before choosing a turn.")
        options = self.roads.branches(incoming, session.closed)
        if len(options) < 2:
            raise RuleError("There is no junction choice on this approach.")
        chosen = next((e for e in options if e.id == exit_id), None)
        if chosen is None:
            raise RuleError("That exit is disconnected or closed.")
        session.selected_exit, session.selected_junction = chosen.id, incoming.b
        session.paused = False
        session.dialogue = "selected"

    def _route(
        self, session: Session, start: Edge, target: Edge, history: tuple[int, ...],
    ) -> list[str] | None:
        return self.roads.route(
            start, target, history, session.closed,
            travel_times=session.travel_times if self._travel_time_integration_enabled else None,
            now=session.elapsed,
        )

    def plan(
        self, session: Session, target_edge: str, order: Order | None = None
    ) -> list[str] | None:
        cache = order if order is not None else session
        edge = self.roads.edges[session.edge]
        congestion_key = (
            (session.travel_times.revision, int(session.elapsed // CONGESTION_ROUTE_REFRESH_SECONDS))
            if self._travel_time_integration_enabled else ()
        )
        key = (edge.id, target_edge, tuple(sorted(session.closed)), session.history, *congestion_key)
        if cache.route_key == key:
            return cache.route
        previous, route = cache.route_key, cache.route
        if (previous and previous[1:3] == key[1:3] and previous[4:] == key[4:]
                and route and edge.id in route):
            # Still following the plan: keep the remaining legs instead of re-searching.
            route = route[route.index(edge.id) :]
        else:
            route = self._route(session, edge, self.roads.edges[target_edge], session.history)
        cache.route, cache.route_key = route, key
        return route

    def snapshot(self, session: Session) -> dict:
        edge = self.roads.edges[session.edge]
        wrongway = edge.oneway and (edge.wrongway != (session.speed < -0.05))
        warning = "wrongway" if wrongway else session.warning
        congestion = None
        if self._travel_time_integration_enabled:
            heading = self.roads.angle(edge)
            free_flow = edge.length / self.roads.speed_limit(edge, session.point, heading)
            congestion = session.travel_times.get(edge.id, free_flow, session.elapsed)
        target = self.target(session)
        no_route = False
        if target:
            self.plan(session, target.edge)
            no_route = session.route is None
        else:
            session.route = None
        options = []
        if len(self.roads.neighbors.get(edge.b, ())) >= 3:
            for nxt in self.roads.branches(edge, session.closed):
                delta = math.atan2(
                    math.sin(self.roads.angle(nxt) - self.roads.angle(edge)),
                    math.cos(self.roads.angle(nxt) - self.roads.angle(edge)),
                )
                options.append(
                    {
                        "edge": nxt.id,
                        "name": nxt.name,
                        "zh": nxt.zh,
                        "angle": delta,
                        "restricted": not self.roads.legal(edge, nxt, session.history),
                    }
                )

        def order_data(order: Order) -> dict:
            return {
                "id": order.id,
                "pickup": order.pickup,
                "destination": order.destination,
                "pickup_point": order.pickup_point,
                "destination_point": order.destination_point,
                "passenger": order.passenger.copy(),
                "fare": order.fare,
                "extra_fare": order.extra_fare,
                "traits": order.traits.data(),
                "fare_breakdown": order.charges,
                "passengers": [member.data() for member in order.members],
                "source": order.source,
                "pickup_route": self.plan(session, self.stops[order.pickup].edge, order),
                "distance": round(
                    math.dist(
                        session.point,
                        order.pickup_point or self.stops[order.pickup].point,
                    )
                ),
            }

        accepted = (
            [session.order] if session.order and session.phase == "pickup" else []
        ) + session.queue
        bay = self.taxi_bays.get(session.taxi_queue)
        queue = session.taxi_queues[bay["id"]] if bay else None
        queue_front = bool(bay and self.taxi_queue_front(session, bay))
        return {
            "id": session.id,
            "version": self.roads.version,
            "seq": session.seq,
            "x": session.point[0],
            "y": session.point[1],
            "heading": session.heading,
            "speed": session.speed,
            "edge": session.edge,
            "paused": session.paused,
            "elapsed": session.elapsed,
            "fuel": session.fuel,
            "money": session.money,
            "trips": session.trips,
            "upgrades": session.upgrades[:],
            "phase": session.phase,
            "fare": session.fare,
            "extra_fare": session.extra_fare,
            "traits": session.traits.data(),
            "fare_breakdown": (
                session.order.charges if session.order else {}
            ),
            "passengers": [member.data() for member in session.order.members] if session.order else [],
            "meter": (
                urban_meter(session.meter_units)
                if session.phase in {"onboard", "complete"}
                else None
            ),
            "pickup": session.pickup,
            "destination": (
                ""
                if session.phase == "boarding"
                and session.order
                and session.order.source == "street"
                else session.destination
            ),
            "pickup_point": session.pickup_point,
            "destination_point": (
                None
                if session.phase == "boarding"
                and session.order
                and session.order.source == "street"
                else session.destination_point
            ),
            "customer": (
                session.order.customer_point
                if session.phase == "pickup" and session.order
                else None
            ),
            "passenger": session.passenger.copy(),
            "dialogue": session.dialogue,
            "route": session.route,
            "no_route": no_route,
            "warning": warning,
            "congestion_notice": bool(congestion and congestion.congested),
            "options": options,
            "junction": edge.b if options else None,
            "stacked_choice": self.roads.stacked_choice(edge, session.closed),
            "junction_choice": self.roads.junction_choice(edge, session.closed),
            "closed": sorted(session.closed),
            "input_tick": session.input_tick,
            "drive_state": session.drive_state.copy(),
            "internal_transport": self._synthetic_transport_prototype_enabled,
            "transport": session.transport.snapshot(),
            "selected_exit": session.selected_exit,
            "selected_junction": session.selected_junction,
            "service_ready": bool(target and self.stop_valid(session, target))
            or (session.phase == "available" and queue_front and session.stand_queues[bay["id"]].ready),
            "depot_ready": self.stop_valid(session, self.depot),
            "offers": [order_data(o) for o in session.offers],
            "accepted_orders": [order_data(o) for o in accepted],
            "can_accept": session.phase not in {"pickup", "boarding"}
            and not session.queue,
            "active_order": session.order.id if session.order else None,
            "order_source": session.order.source if session.order else None,
            "boarding": session.boarding.copy() if session.boarding else None,
            "cancelled_orders": session.cancelled_orders,
            "taxi_queue": {
                "bay": bay["id"], "name": bay["name"], "zh": bay["zh"],
                "position": len(queue.taxis) + bool(queue.departing) + 1, "capacity": bay["capacity"],
                "front": queue_front and session.phase in {"available", "pickup"},
                "target": self.taxi_queue_target(session, bay),
                "waiting_groups": len(session.stand_queues[bay["id"]].groups),
                "passenger_capacity": session.stand_queues[bay["id"]].layout.capacity,
            } if bay and queue else None,
            "taxi_queue_taxis": self.taxi_queue_poses(session),
            "taxi_queue_at": session.elapsed,
            "stand_passengers": [
                person for key, passengers in session.stand_queues.items()
                for person in passengers.people(self.taxi_bays[key], session.point, CITIZEN_PRELOAD_RADIUS)
            ],
            "stand_boardings": [
                queue.boarding for key, queue in session.taxi_queues.items()
                if queue.boarding and math.dist(self.taxi_bays[key]["point"], session.point) <= CITIZEN_PRELOAD_RADIUS
            ],
            "pedestrian_collision": session.pedestrian_collision,
            "pedestrian_crossings": [
                crossing for crossing in self.walking.crossings
                if math.dist(crossing["point"], session.point) <= CITIZEN_PRELOAD_RADIUS
            ],
            "citizens": [
                {
                    "id": c.id,
                    "point": self.citizen_point(c),
                    "edge": self.stops[c.stop].edge,
                    "hailing": c.hailing,
                    "claimed": c.claimed_by is not None,
                    "hit": c.hit,
                    "crossing": c.walk_link is not None
                    and self.walking.links[c.walk_link]["kind"] == "crossing",
                    "passenger": {
                        key: c.passenger[key]
                        for key in ("name", "zh", "role", "role_zh")
                    },
                    "traits": c.traits.data(),
                    "motion": (
                        {
                            "points": c.path,
                            "distance": c.distance,
                            "direction": c.direction,
                            "speed": 0 if c.hailing or c.waiting or c.traffic_waiting else c.speed,
                            "clamped": c.walk_link is not None,
                            "seeking_curb": c.seeking_curb,
                            "returning_to_walk": c.returning_to_walk,
                        }
                        if c.path
                        else None
                    ),
                    "ready": session.phase not in {"onboard", "boarding"}
                    and not session.boarding
                    and self.citizen_ready(session, c),
                }
                for c in session.citizens
            ],
            "citizens_at": session.elapsed,
            "citizen_hailing_distance": CITIZEN_HAIL_DISTANCE,
        }
