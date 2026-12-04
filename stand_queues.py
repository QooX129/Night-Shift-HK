"""Safe pavement queues and persistent passenger groups at usable taxi stands."""

from dataclasses import dataclass, field
from collections.abc import Callable
import logging
import math
import random
from uuid import uuid4

from passenger_profiles import PassengerTraits, generate_passenger
from pedestrians import Sidewalks, path_pose
from roads import Point, RoadMap


GROUP_SPACING = 3.0
MEMBER_SPACING = 1.0
WALK_SPEED = 1.1
APPROACH_LENGTH = 4.8
GROUP_MEMBER_DELAY = .35
BOARDING_SECONDS = 1.8
STAND_TIERS = {
    "popular": (6, 10, (20, 50)),
    "ordinary": (2, 6, (50, 120)),
    "quiet": (0, 2, (120, 240)),
}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StandLayout:
    tier: str
    capacity: int
    path: tuple[Point, Point]

    @property
    def length(self) -> float:
        return math.dist(*self.path)

    def pose(self, distance: float, index: int, count: int) -> Point:
        row, column = divmod(index, 2)
        across = (column - (min(2, count - row * 2) - 1) / 2) * MEMBER_SPACING
        point = path_pose(self.path, distance + row * MEMBER_SPACING)
        heading = math.atan2(self.path[1][1] - self.path[0][1],
                             self.path[1][0] - self.path[0][0])
        return (point[0] - math.sin(heading) * across, point[1] + math.cos(heading) * across)


def stand_layout(roads: RoadMap, sidewalks: Sidewalks, bay: dict) -> StandLayout:
    nearby = [place for place in roads.places if math.dist(place["point"], bay["sign_point"]) <= 100]
    estate = any(label["kind"] == "estate" and math.dist(label["point"], bay["sign_point"]) <= 100
                 for label in roads.map_labels)
    if estate or any(place["popularity"] >= 2.5 for place in nearby):
        tier = "popular"
    elif nearby or roads.edges[bay["edge"]].kind in {"primary", "secondary", "tertiary"}:
        tier = "ordinary"
    else:
        tier = "quiet"
    maximum = STAND_TIERS[tier][1]
    ux, uy = math.cos(bay["heading"]), math.sin(bay["heading"])
    sign = tuple(bay["sign_point"])
    side = 1 if (sign[0] - bay["point"][0]) * -uy + (sign[1] - bay["point"][1]) * ux >= 0 else -1
    best_length, best_path = 0.0, (sign, sign)
    limit = (maximum - 1) * GROUP_SPACING + MEMBER_SPACING + APPROACH_LENGTH
    for offset in (0, .5, 1, 1.5, 2, 2.5, 3):
        front = (sign[0] - uy * side * offset, sign[1] + ux * side * offset)
        if not sidewalks.safe(sign, front):
            continue
        fronts = [(front[0] - uy * across, front[1] + ux * across)
                  for across in (-MEMBER_SPACING / 2, 0, MEMBER_SPACING / 2)]
        if not sidewalks.safe(fronts[0], fronts[-1]):
            continue
        for direction in (-1, 1):
            for step in range(1, math.ceil(limit) + 1):
                length = min(step, limit)
                rear = (front[0] + ux * direction * length, front[1] + uy * direction * length)
                rears = [(rear[0] - uy * across, rear[1] + ux * across)
                         for across in (-MEMBER_SPACING / 2, 0, MEMBER_SPACING / 2)]
                if (not all(sidewalks.safe(a, b) for a, b in zip(fronts, rears))
                        or not sidewalks.safe(rears[0], rears[-1])):
                    break
                if length > best_length:
                    best_length, best_path = length, (front, rear)
    capacity = min(maximum, max(0, 1 + math.floor(
        (best_length - APPROACH_LENGTH - MEMBER_SPACING + 1e-8) / GROUP_SPACING)))
    if capacity < maximum:
        logger.warning("Taxi stand %s passenger line limited to %s groups by safe pavement space",
                       bay["id"], capacity)
    return StandLayout(tier, capacity, best_path)


@dataclass
class StandPassenger:
    id: str
    passenger: dict[str, str]
    traits: PassengerTraits
    distance: float = 0
    traffic_waiting: bool = False

    def data(self) -> dict:
        return {
            "id": self.id,
            "passenger": {key: self.passenger[key] for key in ("name", "zh", "role", "role_zh")},
            "traits": self.traits.data(),
        }


@dataclass
class PassengerGroup:
    id: str
    members: list[StandPassenger]

    @classmethod
    def create(cls, rng: random.Random) -> "PassengerGroup":
        return cls(uuid4().hex, [
            StandPassenger(uuid4().hex, generate_passenger(rng), PassengerTraits.generate(rng))
            for _ in range(rng.randint(1, 4))
        ])


@dataclass
class StandQueue:
    layout: StandLayout
    groups: list[PassengerGroup] = field(default_factory=list)
    next_arrival: float | None = None

    @classmethod
    def create(cls, layout: StandLayout, rng: random.Random) -> "StandQueue":
        queue = cls(layout)
        minimum = min(STAND_TIERS[layout.tier][0], layout.capacity)
        for index in range(rng.randint(minimum, layout.capacity)):
            group = PassengerGroup.create(rng)
            for member in group.members:
                member.distance = index * GROUP_SPACING
            queue.groups.append(group)
        queue.schedule(0, rng)
        return queue

    def schedule(self, elapsed: float, rng: random.Random) -> None:
        if len(self.groups) >= self.layout.capacity:
            self.next_arrival = None
        elif self.next_arrival is None:
            self.next_arrival = elapsed + rng.uniform(*STAND_TIERS[self.layout.tier][2])

    @property
    def ready(self) -> bool:
        return bool(self.groups) and all(
            member.distance <= 1e-6 for member in self.groups[0].members)

    def take(self, elapsed: float, rng: random.Random) -> PassengerGroup:
        if not self.ready:
            raise ValueError("The first passenger group is not ready to board")
        group = self.groups.pop(0)
        self.schedule(elapsed, rng)
        return group

    def advance(
        self, dt: float, elapsed: float, rng: random.Random,
        clear: Callable[[Point, Point], bool] | None = None,
    ) -> None:
        cursor = elapsed - dt
        while self.next_arrival is not None and elapsed >= self.next_arrival:
            arrival = max(cursor, self.next_arrival)
            self.walk(max(0, arrival - cursor), clear)
            spawn = self.layout.length - MEMBER_SPACING
            if clear and any(
                not clear(point, point)
                for count in range(1, 5)
                for index in range(count)
                for point in (self.layout.pose(spawn, index, count),)
            ):
                self.walk(max(0, elapsed - arrival), clear)
                return
            group = PassengerGroup.create(rng)
            for member in group.members:
                member.distance = spawn
            self.groups.append(group)
            self.next_arrival = None
            self.schedule(arrival, rng)
            cursor = arrival
        self.walk(max(0, elapsed - cursor), clear)

    def walk(self, dt: float, clear: Callable[[Point, Point], bool] | None = None) -> None:
        if dt <= 0:
            return
        for index, group in enumerate(self.groups):
            for member_index, member in enumerate(group.members):
                distance = max(index * GROUP_SPACING, member.distance - WALK_SPEED * dt)
                start = self.layout.pose(member.distance, member_index, len(group.members))
                end = self.layout.pose(distance, member_index, len(group.members))
                member.traffic_waiting = bool(clear and distance != member.distance and not clear(start, end))
                if not member.traffic_waiting:
                    member.distance = distance

    def people(self, bay: dict, point: Point, radius: float) -> list[dict]:
        result = []
        for group_index, group in enumerate(self.groups):
            target_distance = group_index * GROUP_SPACING
            for index, member in enumerate(group.members):
                position = self.layout.pose(member.distance, index, len(group.members))
                target = self.layout.pose(target_distance, index, len(group.members))
                if math.dist(position, point) <= radius:
                    result.append({
                        **member.data(), "point": position, "edge": bay["edge"],
                        "stand": bay["id"], "group": group.id, "hailing": False, "ready": False,
                        "heading": math.atan2(self.layout.path[0][1] - self.layout.path[1][1],
                                              self.layout.path[0][0] - self.layout.path[1][0]),
                        "walking": member.distance > target_distance and not member.traffic_waiting,
                        "motion": {"points": (position, target), "distance": 0, "direction": 1,
                                   "speed": WALK_SPEED if member.distance > target_distance
                                   and not member.traffic_waiting else 0,
                                   "seeking_curb": True, "returning_to_walk": False},
                    })
        return result

    def boarding(self, group: PassengerGroup, elapsed: float) -> dict:
        return {
            "point": self.layout.path[0], "starts": elapsed,
            "ends": elapsed + BOARDING_SECONDS + GROUP_MEMBER_DELAY * (len(group.members) - 1),
            "traits": group.members[0].traits.data(),
            "members": [{**member.data(), "point": self.layout.pose(member.distance, index, len(group.members))}
                        for index, member in enumerate(group.members)],
        }
