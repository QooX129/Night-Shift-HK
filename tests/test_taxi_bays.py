import math
from dataclasses import replace
from types import SimpleNamespace
import unittest

from roads import DRIVING, Edge
from taxi_bays import TaxiQueue, build_taxi_bays, point_in_bay, taxi_overlap


class TaxiBayTests(unittest.TestCase):
    def bay(self, length=80, stand=(40, 3)):
        edge = Edge("road", "a", "b", 1, length, "Road", "Road", "residential",
                    True, "0", "no", "no", width=3)
        roads = SimpleNamespace(nodes={"a": (0, 0), "b": (length, 0)},
                                edges={edge.id: edge}, radius=lambda _: 1.5, document={"backdrop": []})
        return build_taxi_bays(roads, [{"id": "stand", "kind": "taxi", "point": stand}])[0]

    def test_bay_adds_a_single_lane_without_consuming_the_through_road(self):
        bay = self.bay()
        self.assertTrue(point_in_bay((bay["point"][0], 3), bay))
        self.assertFalse(point_in_bay((bay["point"][0], 0), bay))
        self.assertFalse(point_in_bay((bay["point"][0], 4.6), bay))
        for point in bay["slots"]:
            self.assertTrue(point_in_bay(tuple(point), bay))
        self.assertLessEqual(bay["capacity"], 4)

    def test_two_way_stand_faces_direction_with_pavement_on_left(self):
        forward = Edge("forward", "a", "b", 1, 80, "Road", "", "residential",
                       False, "0", "no", "no", width=3)
        reverse = replace(forward, id="reverse", a="b", b="a")
        roads = SimpleNamespace(nodes={"a": (0, 0), "b": (80, 0)},
                                edges={forward.id: forward, reverse.id: reverse},
                                radius=lambda _: 1.5, document={"backdrop": []})
        for stand, expected_edge in (((40, -3), "forward"), ((40, 3), "reverse")):
            with self.subTest(stand=stand):
                bay = build_taxi_bays(roads, [{"id": "stand", "kind": "taxi", "point": stand}])[0]
                self.assertEqual(bay["edge"], expected_edge)
                edge = roads.edges[bay["edge"]]
                a, b = roads.nodes[edge.a], roads.nodes[edge.b]
                dx, dy = b[0] - a[0], b[1] - a[1]
                self.assertLess(dx * (bay["point"][1] - a[1]) - dy * (bay["point"][0] - a[0]), 0)

    def test_two_way_stand_does_not_use_an_illegal_reverse_edge(self):
        forward = Edge("forward", "a", "b", 1, 80, "Road", "", "residential",
                       False, "0", "no", "no", width=3)
        reverse = replace(forward, id="reverse", a="b", b="a", wrongway=True)
        roads = SimpleNamespace(nodes={"a": (0, 0), "b": (80, 0)},
                                edges={forward.id: forward, reverse.id: reverse},
                                radius=lambda _: 1.5, document={"backdrop": []})
        with self.assertLogs("taxi_bays", level="WARNING"):
            self.assertEqual(build_taxi_bays(roads, [{"id": "stand", "kind": "taxi",
                                                     "point": (40, 3)}]), [])

    def test_short_road_shortens_bay_and_far_stand_remains_a_marker(self):
        bay = self.bay(16, (8, 3))
        self.assertEqual(bay["length"], 12)
        self.assertEqual(bay["capacity"], 1)
        self.assertTrue(all(2 <= p[0] <= 14 for p in bay["polygon"]))
        edge = Edge("road", "a", "b", 1, 80, "Road", "", "residential",
                    True, "0", "no", "no", width=3)
        roads = SimpleNamespace(nodes={"a": (0, 0), "b": (80, 0)},
                                edges={edge.id: edge}, radius=lambda _: 1.5, document={"backdrop": []})
        with self.assertLogs("taxi_bays", level="WARNING"):
            self.assertEqual(build_taxi_bays(roads, [{"id": "far", "kind": "taxi", "point": (40, 100)}]), [])

    def test_buildings_are_not_removed_to_make_room_for_a_bay(self):
        edge = Edge("road", "a", "b", 1, 80, "Road", "", "residential",
                    True, "0", "no", "no", width=3)
        roads = SimpleNamespace(nodes={"a": (0, 0), "b": (80, 0)},
                                edges={edge.id: edge}, radius=lambda _: 1.5,
                                document={"backdrop": [{"kind": "building",
                                                       "points": [[30, 2], [40, 2], [40, 6], [30, 6]]}]})
        with self.assertLogs("taxi_bays", level="WARNING"):
            self.assertEqual(build_taxi_bays(roads, [{"id": "stand", "kind": "taxi", "point": (40, 3)}]), [])

    def test_overlapping_stands_share_no_reserved_lane_space(self):
        edge = Edge("road", "a", "b", 1, 80, "Road", "", "residential",
                    True, "0", "no", "no", width=3)
        roads = SimpleNamespace(nodes={"a": (0, 0), "b": (80, 0)}, edges={edge.id: edge},
                                radius=lambda _: 1.5, document={"backdrop": []})
        with self.assertLogs("taxi_bays", level="WARNING"):
            bays = build_taxi_bays(roads, [{"id": "first", "kind": "taxi", "point": (40, 3)},
                                         {"id": "second", "kind": "taxi", "point": (45, 3)}])
        self.assertEqual([bay["id"] for bay in bays], ["first"])

    def test_queue_advances_single_file_after_front_departure_without_overlap(self):
        bay = self.bay()
        queue = TaxiQueue.create(bay)
        initial = [pose["point"] for pose in queue.poses(bay)]
        for step in range(200):
            queue.advance(bay, .2, (step + 1) * .2, None, 0,
                          DRIVING["taxi_length"], DRIVING["taxi_width"])
            for first, second in zip(queue.taxis, queue.taxis[1:]):
                self.assertGreaterEqual(second["distance"] - first["distance"], 5 - 1e-8)
        self.assertLess(len(queue.taxis), len(initial))
        self.assertTrue(all(math.isfinite(coordinate) for pose in queue.poses(bay) for coordinate in pose["point"]))

    def test_returning_taxi_keeps_its_identity_and_yields_to_player_queue(self):
        bay = self.bay()
        queue = TaxiQueue(taxis=[], player=True)
        self.assertFalse(queue.join(bay, "rival-1"))
        queue.player = False
        self.assertTrue(queue.join(bay, "rival-1"))
        self.assertEqual(queue.poses(bay)[0]["id"], "rival-1")
        while len(queue.taxis) < bay["capacity"] - 1:
            self.assertTrue(queue.join(bay, f"rival-{len(queue.taxis) + 1}"))
        self.assertFalse(queue.join(bay, "rival-overflow"))
        queue.player = True
        self.assertFalse(queue.join(bay, "rival-player-priority"))

    def test_departing_taxi_waits_if_player_occupies_exit(self):
        bay = self.bay()
        for remaining in (0, .1):
            with self.subTest(remaining=remaining):
                exit_point = bay["exit"]
                queue = TaxiQueue(departing={
                    "id": "departing", "point": [exit_point[0] - remaining, exit_point[1]],
                    "heading": 0,
                })
                before = dict(queue.departing)
                player_point = (exit_point[0] + (2.71 if remaining else 0), exit_point[1])
                if remaining:
                    self.assertFalse(taxi_overlap(
                        player_point, 0, before, DRIVING["taxi_length"], DRIVING["taxi_width"],
                    ))
                self.assertIsNone(queue.advance(
                    bay, .1, 0, player_point, 0,
                    DRIVING["taxi_length"], DRIVING["taxi_width"],
                ))
                self.assertEqual(queue.departing, before)
                departed = queue.advance(
                    bay, .1, .1, None, 0, DRIVING["taxi_length"], DRIVING["taxi_width"],
                )
                self.assertEqual(departed["id"], "departing")
                self.assertIsNone(queue.departing)
