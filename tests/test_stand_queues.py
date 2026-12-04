import copy
import math
from pathlib import Path
import random
import unittest

from pedestrians import Sidewalks
from roads import RoadMap
from building_models import apply_building_models
from passenger_profiles import PassengerTraits, generate_passenger
from stand_queues import GROUP_SPACING, PassengerGroup, StandLayout, StandPassenger, StandQueue, stand_layout


class StandQueueTests(unittest.TestCase):
    def test_waiting_motion_is_stationary_when_arrival_occurs_at_end_of_step(self):
        rng = random.Random(3)
        member = StandPassenger("member", generate_passenger(rng), PassengerTraits(), distance=2)
        queue = StandQueue(StandLayout("ordinary", 2, ((0, 0), (20, 0))),
                           [PassengerGroup("group", [member])], next_arrival=1)
        queue.advance(1, 1, rng, lambda start, end: start == end)
        self.assertEqual(member.distance, 2)
        self.assertTrue(member.traffic_waiting)
        person = queue.people({"id": "stand", "edge": "road"}, (0, 0), 400)[0]
        self.assertEqual(person["motion"]["speed"], 0)
        queue.advance(.1, 1.1, rng)
        self.assertFalse(member.traffic_waiting)
        self.assertLess(member.distance, 2)

    def test_members_wait_in_compact_clusters_and_board_from_their_actual_positions(self):
        rng = random.Random(13)
        bay = {"id": "stand", "edge": "road"}
        for path in (((0, 0), (60, 0)), ((0, 0), (0, -60))):
            queue = StandQueue.create(StandLayout("popular", 4, path), rng)
            queue.groups = [
                PassengerGroup(str(size), [
                    StandPassenger(f"{size}-{index}", generate_passenger(rng), PassengerTraits())
                    for index in range(size)
                ])
                for size in range(1, 5)
            ]
            queue.walk(100)
            people = queue.people(bay, (0, 0), 400)
            positions = {person["id"]: person["point"] for person in people}
            ux = (path[1][0] - path[0][0]) / 60
            uy = (path[1][1] - path[0][1]) / 60
            previous = []
            for group in queue.groups:
                points = [positions[member.id] for member in group.members]
                across = [-uy * point[0] + ux * point[1] for point in points]
                if len(points) > 1:
                    self.assertGreaterEqual(max(across) - min(across), .9)
                for index, point in enumerate(points):
                    for other in points[index + 1:]:
                        self.assertGreaterEqual(math.dist(point, other), .8)
                        self.assertLessEqual(math.dist(point, other), 1.6)
                    for other in previous:
                        self.assertGreaterEqual(math.dist(point, other), 1.5)
                previous = points
            first = queue.take(0, rng)
            boarding = queue.boarding(first, 0)
            self.assertEqual([member["point"] for member in boarding["members"]],
                             [positions[member.id] for member in first.members])
            queue.walk(100)
            second = queue.take(100, rng)
            boarding = queue.boarding(second, 100)
            self.assertEqual(len({tuple(member["point"]) for member in boarding["members"]}), 2)

    def test_initial_population_and_arrival_intervals_follow_popularity(self):
        sizes = set()
        for tier, minimum, maximum, interval in [
            ("popular", 6, 10, (20, 50)),
            ("ordinary", 2, 6, (50, 120)),
            ("quiet", 0, 2, (120, 240)),
        ]:
            for seed in range(20):
                rng = random.Random(seed)
                queue = StandQueue.create(StandLayout(tier, maximum, ((0, 0), (60, 0))), rng)
                self.assertGreaterEqual(len(queue.groups), minimum)
                self.assertLessEqual(len(queue.groups), maximum)
                members = [member for group in queue.groups for member in group.members]
                self.assertEqual(len({member.id for member in members}), len(members))
                for group in queue.groups:
                    sizes.add(len(group.members))
                    self.assertTrue(1 <= len(group.members) <= 4)
                if len(queue.groups) == maximum:
                    self.assertIsNone(queue.next_arrival)
                else:
                    self.assertTrue(interval[0] <= queue.next_arrival <= interval[1])
        self.assertEqual(sizes, {1, 2, 3, 4})

    def test_full_line_refills_one_group_after_space_opens_and_walks_forward(self):
        rng = random.Random(13)
        queue = StandQueue.create(StandLayout("popular", 2, ((0, 0), (20, 0))), rng)
        self.assertEqual(len(queue.groups), 2)
        self.assertIsNone(queue.next_arrival)
        taken = queue.take(100, rng)
        due = queue.next_arrival
        self.assertTrue(120 <= due <= 150)
        remaining = queue.groups[0]
        original_positions = [member.distance for member in remaining.members]
        queue.advance(due - 100 - .01, due - .01, rng)
        self.assertEqual(queue.groups, [remaining])
        self.assertNotIn(taken, queue.groups)
        queue.advance(.01, due, rng)
        self.assertEqual(len(queue.groups), 2)
        self.assertIs(queue.groups[0], remaining)
        self.assertIsNone(queue.next_arrival)
        self.assertTrue(any(member.distance > 0 for member in queue.groups[-1].members))
        queue.advance(100, due + 100, rng)
        self.assertTrue(queue.ready)
        self.assertEqual(len(queue.groups), 2)
        for index, group in enumerate(queue.groups):
            self.assertEqual([member.distance for member in group.members],
                             [index * GROUP_SPACING] * len(group.members))
        self.assertTrue(all(member.distance <= before
                            for member, before in zip(remaining.members, original_positions)))

    def test_large_elapsed_update_matches_small_steps_without_rerolling_residents(self):
        rng = random.Random(1)
        queue = StandQueue.create(StandLayout("ordinary", 6, ((0, 0), (40, 0))), rng)
        original = [group.id for group in queue.groups]
        self.assertLess(len(original), 6)
        stepped, stepped_rng = copy.deepcopy(queue), copy.deepcopy(rng)
        queue.advance(600, 600, rng)
        for step in range(1200):
            stepped.advance(.5, (step + 1) * .5, stepped_rng)
        self.assertEqual([group.id for group in queue.groups[:len(original)]], original)
        self.assertEqual(len(queue.groups), 6)
        self.assertEqual(queue.next_arrival, stepped.next_arrival)
        actual = [(member.passenger, member.traits, member.distance)
                  for group in queue.groups for member in group.members]
        expected = [(member.passenger, member.traits, member.distance)
                    for group in stepped.groups for member in group.members]
        self.assertEqual(actual, expected)

    def test_real_stand_lines_and_approaches_fit_safe_pavement(self):
        roads = RoadMap(Path(__file__).resolve().parents[1] / "data" / "district.json")
        apply_building_models(roads.document, Path(__file__).resolve().parents[1] / "data")
        sidewalks = Sidewalks(roads)
        tiers = set()
        for bay in roads.taxi_bays:
            with self.subTest(stand=bay["id"]):
                layout = stand_layout(roads, sidewalks, bay)
                tiers.add(layout.tier)
                rng = random.Random(11)
                queue = StandQueue.create(layout, rng)
                if layout.capacity:
                    self.assertTrue(sidewalks.safe(*layout.path))
                    self.assertTrue(sidewalks.safe(tuple(bay["sign_point"]), layout.path[0]))
                    self.assertLessEqual((layout.capacity - 1) * GROUP_SPACING + 1 + 4.8,
                                         math.dist(*layout.path) + 1e-8)
                else:
                    self.assertEqual(queue.groups, [])
                    self.assertIsNone(queue.next_arrival)
                previous = 0
                for elapsed in (0, 30, 30.5, 300):
                    queue.advance(elapsed - previous, elapsed, rng)
                    previous = elapsed
                    people = queue.people(bay, tuple(bay["point"]), 400)
                    for person in people:
                        self.assertTrue(sidewalks.safe(*person["motion"]["points"]))
                        self.assertFalse(person["hailing"])
                    for group in queue.groups:
                        boarding = queue.boarding(group, elapsed)
                        for member in boarding["members"]:
                            self.assertTrue(sidewalks.safe(member["point"], boarding["point"]))
                self.assertEqual(queue.people(bay, (100000, 100000), 400), [])
        self.assertEqual(tiers, {"popular", "ordinary", "quiet"})


if __name__ == "__main__":
    unittest.main()
