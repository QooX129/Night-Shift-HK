import math
import random
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from game import Game
from pedestrians import CITIZEN_CELL_SIZE, Sidewalks, advance_walk, path_pose, segment_distance
from roads import Edge, RoadMap


class SidewalkTests(unittest.TestCase):
    def roads(self, buildings=()):
        edge = Edge("ab", "a", "b", 1, 100, "Street", "Street", "residential",
                    False, "0", "no", "no", width=10)
        return SimpleNamespace(
            bounds=[-20, -40, 120, 40], nodes={"a": (0, 0), "b": (100, 0)},
            edges={"ab": edge}, places=[], map_labels=[], document={"backdrop": [
                {"kind": "building", "points": points} for points in buildings
            ]},
        )

    def test_paths_stay_outside_roads_and_split_at_buildings(self):
        sidewalks = Sidewalks(self.roads([[(40, 6), (60, 6), (60, 15), (40, 15)]]))
        paths = sidewalks.paths(sidewalks.edges[0])
        self.assertEqual({side for side, _ in paths}, {-1, 1})
        self.assertGreater(len(paths), 2)
        for side, points in paths:
            self.assertTrue(sidewalks.safe(*points))
            self.assertTrue(all(abs(p[1]) > 5 for p in points))
        self.assertFalse(sidewalks.safe((30, 7), (70, 7)))
        self.assertFalse(sidewalks.safe((30, 7), (30, -7)))
        self.assertFalse(sidewalks.safe((50, 8), (51, 8)))

    def test_narrow_buildings_between_samples_cannot_be_crossed(self):
        sidewalks = Sidewalks(self.roads([[(40.8, 6), (41.2, 6), (41.2, 9), (40.8, 9)]]))
        for _, points in sidewalks.paths(sidewalks.edges[0]):
            self.assertTrue(sidewalks.safe(*points))
            if points[0][1] > 0:
                self.assertFalse(points[0][0] < 41 < points[1][0])

    def test_pedestrian_paths_do_not_cross_reserved_taxi_bays(self):
        roads = self.roads()
        roads.document["taxi_bays"] = [{"polygon": [[30, 4.9], [33, 8], [57, 8], [60, 4.9]]}]
        sidewalks = Sidewalks(roads)
        self.assertFalse(sidewalks.safe((40, 7), (50, 7)))
        self.assertTrue(sidewalks.safe((40, 9), (50, 9)))
        self.assertTrue(all(sidewalks.safe(*points) for _, points in sidewalks.paths(roads.edges["ab"])))

    def test_spawned_citizens_and_their_paths_avoid_flyovers(self):
        roads = self.roads()
        roads.nodes.update({"c": (50, -30), "d": (50, 30)})
        flyover = Edge("cd", "c", "d", 2, 60, "Flyover", "Flyover", "primary",
                       False, "1", "yes", "no", width=10)
        roads.edges[flyover.id] = flyover
        roads.places = [{"point": [50, 0], "category": "shop=mall"}]
        game = Game.__new__(Game)
        game.roads, game.sidewalks, game.stops = roads, Sidewalks(roads), {}
        self.assertTrue(game.sidewalks.popular_citizen_cells)
        self.assertTrue(all(game.sidewalks.safe(*path)
                            for paths in game.sidewalks.popular_citizen_cells.values()
                            for _, _, path, _, _ in paths))
        session = SimpleNamespace(point=(50, 0), rng=random.Random(2026), elapsed=0, citizens=[])
        for _ in range(100):
            game.spawn_citizen(session)
        self.assertEqual(len(session.citizens), 100)
        for citizen in session.citizens:
            self.assertTrue(game.sidewalks.safe(*citizen.path))
            self.assertGreaterEqual(
                segment_distance(*citizen.path, roads.nodes["c"], roads.nodes["d"]), 5.35
            )
            self.assertLessEqual(math.dist(session.point, game.citizen_point(citizen)), 220)

    def test_motorways_and_trunk_roads_are_not_spawn_paths(self):
        for kind in ("motorway", "trunk"):
            roads = self.roads()
            edge = roads.edges["ab"]
            roads.edges["ab"] = Edge(edge.id, edge.a, edge.b, edge.way, edge.length,
                                     edge.name, edge.zh, kind, False, "0", "no", "no", width=10)
            game = Game.__new__(Game)
            game.roads, game.sidewalks, game.stops = roads, Sidewalks(roads), {}
            session = SimpleNamespace(point=(50, 0), rng=random.Random(2026), elapsed=0, citizens=[])
            game.spawn_citizen(session)
            self.assertEqual(session.citizens, [], kind)

    def test_spawns_stay_on_outer_sidewalks_along_parallel_main_roads(self):
        roads = self.roads()
        roads.nodes.update({"c": (75, 14), "d": (25, 14)})
        roads.edges["ab"] = Edge("ab", "a", "b", 1, 100, "First", "First", "primary",
                                 True, "0", "no", "no", width=10)
        roads.edges["cd"] = Edge("cd", "c", "d", 2, 50, "Second", "Second", "secondary",
                                 True, "0", "no", "no", width=10)
        game = Game.__new__(Game)
        game.roads, game.sidewalks, game.stops = roads, Sidewalks(roads), {}
        session = SimpleNamespace(point=(50, 7), rng=random.Random(2026), elapsed=0, citizens=[])
        for _ in range(50):
            game.spawn_citizen(session)
        self.assertEqual(len(session.citizens), 50)
        self.assertTrue(all(not (25 <= x <= 75 and 0 < y < 14)
                            for x, y in map(game.citizen_point, session.citizens)))
        self.assertFalse(game.sidewalks.safe((10, 7), (90, 7)))
        for point in [(10, 7), (90, 7), (50, -7), (50, 21)]:
            self.assertTrue(game.sidewalks.safe(point, point), point)

    def test_nathan_road_median_is_not_a_spawn_path(self):
        roads = RoadMap(Path(__file__).resolve().parents[1] / "data" / "district.json")
        sidewalks = Sidewalks(roads)
        point = (75.33, -129.13)
        self.assertFalse(sidewalks.nearby(point, .1))

    def test_bridges_block_sidewalks_but_tunnels_do_not(self):
        for layer, bridge, tunnel, blocked in [
            ("0", "yes", "no", True),
            ("1", "no", "no", True),
            ("-1", "no", "yes", False),
        ]:
            roads = self.roads()
            roads.nodes.update({"c": (50, -30), "d": (50, 30)})
            roads.edges["cd"] = Edge("cd", "c", "d", 2, 60, "Other", "Other", "primary",
                                     False, layer, bridge, tunnel, width=10)
            sidewalks = Sidewalks(roads)
            self.assertEqual(sidewalks.safe((50, 7), (50, 7)), not blocked)

    def test_spawning_does_not_fall_back_when_flyover_blocks_all_paths(self):
        roads = self.roads()
        roads.nodes.update({"c": (50, -30), "d": (50, 30)})
        roads.edges["cd"] = Edge("cd", "c", "d", 2, 60, "Flyover", "Flyover", "primary",
                                 False, "1", "yes", "no", width=200)
        game = Game.__new__(Game)
        game.roads, game.sidewalks, game.stops = roads, Sidewalks(roads), {}
        session = SimpleNamespace(point=(50, 0), rng=random.Random(2026), elapsed=0, citizens=[])
        game.spawn_citizen(session)
        self.assertEqual(session.citizens, [])

    def test_entering_new_areas_uses_prepared_geometry(self):
        sidewalks = Sidewalks(self.roads())
        self.assertEqual(set(sidewalks.cache), {edge.id for edge in sidewalks.edges})
        with patch.object(sidewalks, "safe", side_effect=AssertionError("Geometry rebuilt during movement")):
            for point in ((0, 0), (50, 0), (100, 0)):
                self.assertTrue(sidewalks.nearby(point, 20))

    def test_population_cells_contain_only_safe_paths_inside_their_bounds(self):
        sidewalks = Sidewalks(self.roads())
        self.assertTrue(sidewalks.citizen_cells)
        for (x, y), paths in sidewalks.citizen_cells.items():
            for _, _, path, _, _ in paths:
                self.assertTrue(sidewalks.safe(*path))
                for point in path:
                    self.assertLessEqual(x * CITIZEN_CELL_SIZE - 1e-8, point[0])
                    self.assertLessEqual(point[0], (x + 1) * CITIZEN_CELL_SIZE + 1e-8)
                    self.assertLessEqual(y * CITIZEN_CELL_SIZE - 1e-8, point[1])
                    self.assertLessEqual(point[1], (y + 1) * CITIZEN_CELL_SIZE + 1e-8)

    def test_popular_paths_follow_safe_sidewalks_within_destination_radius(self):
        roads = self.roads()
        roads.bounds = [-20, -40, 520, 40]
        roads.nodes["b"] = (500, 0)
        roads.edges["ab"] = replace(roads.edges["ab"], length=500)
        roads.places = [{"point": [50, 0], "category": "shop=mall"}]
        roads.map_labels = [{"point": [250, 0], "kind": "estate"},
                            {"point": [450, 0], "kind": "carpark"}]
        sidewalks = Sidewalks(roads)
        self.assertIn((0, 0), sidewalks.popular_citizen_cells)
        self.assertIn((2, 0), sidewalks.popular_citizen_cells)
        self.assertNotIn((4, 0), sidewalks.popular_citizen_cells)
        for paths in sidewalks.popular_citizen_cells.values():
            for _, _, path, _, _ in paths:
                self.assertTrue(sidewalks.safe(*path))
                for point in path:
                    self.assertLessEqual(min(math.dist(point, centre) for centre in [(50, 0), (250, 0)]),
                                         100 + 1e-8)

    def test_path_sampling_and_bounce_preserve_arbitrary_timestep(self):
        self.assertEqual(path_pose(((0, 0), (10, 0), (10, 10)), 15), (10, 5))
        self.assertEqual(advance_walk(9, 1, 2, 10), (9, -1))
        self.assertEqual(advance_walk(1, -1, 2, 10), (1, 1))
        self.assertEqual(advance_walk(3, 1, 40, 10), (3, 1))


if __name__ == "__main__":
    unittest.main()
