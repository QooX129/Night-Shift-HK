import copy
import json
import itertools
import math
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app, game as api_game
from game import Game, RuleError
from roads import DRIVING, RoadMap
from transport_simulation import SimulationError, TRAFFIC_ARCHETYPE_DIMENSIONS, TransportSimulation
from travel_time_congestion import TravelTimeCongestion

ROOT = Path(__file__).resolve().parents[1]
TEST_CURVE_PAIR = ("102548815:1:275945653", "102548815:2:10726301482")


class RoadTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        nodes = {"a": [0, 0], "b": [40, 0], "c": [80, 0], "d": [80, 40], "e": [120, 0], "f": [40, 40]}
        edges = []
        for key, start, end, way in [("ab", "a", "b", 1), ("bc", "b", "c", 2), ("cd", "c", "d", 3), ("ce", "c", "e", 4), ("bf", "b", "f", 5)]:
            edges.append(dict(id=key, a=start, b=end, way=way, length=40, name=key, zh=key, kind="residential", oneway=True, layer="0", bridge="no", tunnel="no"))
        self.data = dict(version="test", bounds=[-10, -10, 200, 200], nodes=nodes, edges=edges, restrictions=[])

    def road_map(self):
        path = Path(self.directory.name) / "map.json"
        path.write_text(json.dumps(self.data), encoding="utf-8")
        return RoadMap(path)

    def test_traffic_taxis_share_the_player_footprint(self):
        data = self.road_map().document
        taxi = data["transport_simulation"]["archetypes"]["taxi"]
        self.assertEqual(taxi["length"], data["driving"]["taxi_length"])
        self.assertEqual(taxi["width"], data["driving"]["taxi_width"])

    def test_traffic_dimensions_scale_model_examples_to_player_taxi(self):
        archetypes = self.road_map().document["transport_simulation"]["archetypes"]
        models = {
            "sedan": (4.920, 1.840, 1.455),
            "hatchback": (4.089, 1.694, 1.526),
            "taxi": (4.400, 1.695, 1.880),
            "bus": (11.300, 2.550, 4.400),
            "green_minibus": (6.990, 2.080, 2.635),
            "red_minibus": (6.990, 2.080, 2.635),
            "van": (5.265, 1.950, 1.990),
            "motorcycle": (1.935, 0.740, None),
        }
        taxi = archetypes["taxi"]
        for kind, (length, width, height) in models.items():
            with self.subTest(kind=kind):
                self.assertAlmostEqual(archetypes[kind]["length"], length * taxi["length"] / 4.400)
                self.assertAlmostEqual(archetypes[kind]["width"], width * taxi["width"] / 1.695)
                if height is not None:
                    self.assertAlmostEqual(archetypes[kind]["height"], height * taxi["height"] / 1.880)
        self.assertEqual(archetypes["motorcycle"]["height"], 1.8)

    def test_node_restriction_and_closure(self):
        self.data["restrictions"] = [{"from": 1, "to": 5, "via": "b", "via_ways": [], "rule": "no_right_turn"}]
        r = self.road_map()
        self.assertIsNone(r.route(r.edges["ab"], r.edges["bf"], (1,), set()))
        self.assertEqual(r.route(r.edges["ab"], r.edges["cd"], (1,), set()), ["ab", "bc", "cd"])
        self.assertIsNone(r.route(r.edges["ab"], r.edges["cd"], (1,), {2}))

    def test_via_way_no_turn(self):
        self.data["restrictions"] = [{"from": 1, "to": 3, "via": None, "via_ways": [2], "rule": "no_right_turn"}]
        r = self.road_map()
        self.assertIsNone(r.route(r.edges["ab"], r.edges["cd"], (1,), set()))
        self.assertEqual(r.route(r.edges["ab"], r.edges["ce"], (1,), set()), ["ab", "bc", "ce"])

    def test_via_way_only_turn_applies_at_entry_and_exit(self):
        self.data["restrictions"] = [{"from": 1, "to": 3, "via": None, "via_ways": [2], "rule": "only_right_turn"}]
        r = self.road_map()
        self.assertIsNone(r.route(r.edges["ab"], r.edges["bf"], (1,), set()))
        self.assertIsNone(r.route(r.edges["ab"], r.edges["ce"], (1,), set()))
        self.assertEqual(r.route(r.edges["ab"], r.edges["cd"], (1,), set()), ["ab", "bc", "cd"])

    def test_compressed_route_history_preserves_overlapping_via_restrictions(self):
        self.data["restrictions"] = [
            {"from": 1, "to": 4, "via": None, "via_ways": [2, 3], "rule": "only_right_turn"},
            {"from": 2, "to": 5, "via": None, "via_ways": [3], "rule": "no_left_turn"},
            {"from": 5, "to": 4, "via": None, "via_ways": [1, 2], "rule": "no_right_turn"},
        ]
        roads = self.road_map()
        ways = (1, 2, 3, 4, 5, 99)
        for sequence in itertools.product(ways, repeat=4):
            full = compact = ()
            for way in sequence:
                full = roads.history(full, way)
                compact = roads.route_history(roads.history(compact, way))
            incoming = replace(roads.edges["ab"], way=sequence[-1])
            for way in ways:
                outgoing = replace(roads.edges["bf"], way=way)
                self.assertEqual(roads.legal(incoming, outgoing, full),
                                 roads.legal(incoming, outgoing, compact), (sequence, way))

    def test_junction_choice_includes_more_than_two_exits(self):
        self.data["nodes"]["g"] = [40, -40]
        self.data["edges"].append(dict(self.data["edges"][0], id="bg", a="b", b="g", way=6))
        r = self.road_map()
        self.assertEqual(len(r.branches(r.edges["ab"], set())), 3)
        self.assertFalse(r.stacked_choice(r.edges["ab"], set()))
        self.assertTrue(r.junction_choice(r.edges["ab"], set()))

    def test_matching_keeps_grade_separated_road(self):
        self.data["nodes"].update({"x": [0, 4], "y": [40, 4]})
        elevated = dict(self.data["edges"][0], id="xy", a="x", b="y", way=9, layer="1", bridge="yes")
        self.data["edges"].append(elevated)
        r = self.road_map()
        match = r.corridor_match((20, 2), 0, r.edges["ab"])
        self.assertEqual(match.edge.id, "ab")
        self.assertIsNone(r.corridor_match((20, 7), 0, r.edges["ab"]))

    def test_player_road_observation_follows_selected_overlapping_edge_and_transition(self):
        self.data["nodes"].update({"x": [0, 0], "y": [40, 0]})
        self.data["edges"].append(dict(self.data["edges"][0], id="xy", a="x", b="y",
                                       way=9, layer="1", bridge="yes"))
        roads = self.road_map()
        transport = TransportSimulation()
        player = {"id": "__player__", "kind": "taxi", "x": 20, "y": 0, "heading": 0,
                  "speed": 0, "length": 2.61, "width": 1.35, "mass": 1500}
        for selected in ("ab", "xy"):
            point, edge, _, _ = roads.constrain((19, 0), (20, 0), 0, roads.edges[selected], set())
            self.assertEqual(edge.id, selected)
            transport.step_external_actor({**player, "x": point[0], "y": point[1], "road_edge": edge.id})
            self.assertEqual(transport.snapshot()["player_road"]["edge_id"], selected)
            self.assertIsNone(transport.snapshot()["player_road"]["deck"])
        point, edge, _, _ = roads.constrain((39.9, 0), (40.2, 0), 0, roads.edges["ab"], set())
        self.assertEqual(edge.id, "bc")
        transport.step_external_actor({**player, "x": point[0], "y": point[1], "road_edge": edge.id})
        self.assertEqual(transport.snapshot()["player_road"]["edge_id"], "bc")

    def test_swept_constraint_keeps_forward_motion_at_road_edge(self):
        self.data["edges"][0]["width"] = 6
        roads = self.road_map()
        edge = roads.edges["ab"]
        point, constrained_edge, blocked, _ = roads.constrain(
            (20, 1.8), (21, 2.5), 0, edge, set()
        )
        self.assertTrue(blocked)
        self.assertEqual(constrained_edge.id, edge.id)
        self.assertGreater(point[0], 20.9)
        self.assertLessEqual(point[1], 2.4)
        self.assertTrue(roads.body_fits(point, 0, edge))

    def test_stacked_choices_require_a_connected_fork(self):
        self.data["edges"][2]["layer"] = "1"
        r = self.road_map()
        self.assertNotIn("b", r.document["stacked_junctions"])
        self.assertIn("c", r.document["stacked_junctions"])
        self.assertNotIn("a", r.document["stacked_junctions"])
        self.assertTrue(r.stacked_choice(r.edges["bc"], set()))
        self.assertFalse(r.stacked_choice(r.edges["bc"], {3}))
        self.assertFalse(r.stacked_choice(r.edges["~cd"], set()))

    def test_unconnected_crossing_is_not_a_branch(self):
        self.data["nodes"].update({"x": [20, -40], "y": [20, 40]})
        self.data["edges"].append(dict(self.data["edges"][0], id="xy", a="x", b="y", way=9, layer="1"))
        r = self.road_map()
        self.assertNotIn("xy", [e.id for e in r.corridor_edges((20, 0), r.edges["ab"])])
        self.assertEqual(r.document["stacked_junctions"], [])

    def test_wrongway_geometry_does_not_become_a_legal_gps_exit(self):
        r = self.road_map()
        reverse = r.edges["~ab"]
        self.assertTrue(reverse.wrongway)
        self.assertEqual(r.corridor_match((20, 0), math.pi, r.edges["ab"]).edge.id, "~ab")
        self.assertFalse(r.legal(r.edges["ab"], reverse, (1,)))

    def test_route_uses_uncongested_cost_until_a_measured_model_exists(self):
        self.data["edges"].append(dict(self.data["edges"][0], id="fc", a="f", b="c", way=6, length=56))
        r = self.road_map()
        expected = ["ab", "bc", "cd"]
        self.assertEqual(r.route(r.edges["ab"], r.edges["cd"], (1,), set()), expected)
        self.assertEqual(r.route(r.edges["ab"], r.edges["cd"], (1,), set()), expected)

    def test_estimated_travel_time_changes_route_without_inventing_measurements(self):
        self.data["edges"].append(dict(self.data["edges"][0], id="fc", a="f", b="c", way=6, length=56))
        roads = self.road_map()
        travel_times = TravelTimeCongestion()
        travel_times.estimate("bc", 500, 0, confidence=.8)
        route = roads.route(
            roads.edges["ab"], roads.edges["cd"], (1,), set(),
            travel_times=travel_times, now=0,
        )
        self.assertEqual(route, ["ab", "bf", "fc", "cd"])
        self.assertEqual(travel_times.get("bc", 20, 0).source, "estimated")

    def test_measured_travel_time_changes_route(self):
        self.data["edges"].append(dict(self.data["edges"][0], id="fc", a="f", b="c", way=6, length=56))
        roads = self.road_map()
        travel_times = TravelTimeCongestion()
        travel_times.observe("bc", 500, 0)
        route = roads.route(
            roads.edges["ab"], roads.edges["cd"], (1,), set(),
            travel_times=travel_times, now=0,
        )
        self.assertEqual(route, ["ab", "bf", "fc", "cd"])

    def test_low_confidence_delay_does_not_overrule_the_free_flow_route(self):
        self.data["edges"].append(dict(self.data["edges"][0], id="fc", a="f", b="c", way=6, length=56))
        roads = self.road_map()
        travel_times = TravelTimeCongestion()
        travel_times.estimate("bc", 500, 0, confidence=.001)
        route = roads.route(
            roads.edges["ab"], roads.edges["cd"], (1,), set(),
            travel_times=travel_times, now=0,
        )
        self.assertEqual(route, ["ab", "bc", "cd"])

    def test_stale_travel_time_restores_the_free_flow_route(self):
        self.data["edges"].append(dict(self.data["edges"][0], id="fc", a="f", b="c", way=6, length=56))
        roads = self.road_map()
        travel_times = TravelTimeCongestion(expiry=10)
        travel_times.estimate("bc", 500, 0, confidence=1)
        route = roads.route(
            roads.edges["ab"], roads.edges["cd"], (1,), set(),
            travel_times=travel_times, now=10,
        )
        self.assertEqual(route, ["ab", "bc", "cd"])
        self.assertIsNone(travel_times.get("bc", 20, 10))


class GameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.roads = RoadMap(ROOT / "data" / "district.json")
        cls.game = Game(cls.roads)
        cls.initial = cls.game.create()

    def setUp(self):
        import copy
        source = self.game.sessions[self.initial["id"]]
        self.session = copy.deepcopy(source)
        self.session.id = self.id()
        self.game.sessions[self.session.id] = self.session

    def cmd(self, action, **payload):
        return self.game.command(self.session.id, self.session.seq + 1, action, payload)

    def at_stop(self, key):
        stop = self.game.stops[key]
        edge = self.roads.edges[stop.edge]
        point = stop.point
        if key == self.session.pickup and self.session.pickup_point is not None:
            point = self.session.pickup_point
        elif key == self.session.destination and self.session.destination_point is not None:
            point = self.session.destination_point
        self.session.point = point
        self.session.edge, self.session.heading = edge.id, self.roads.angle(edge)
        self.session.history = (edge.way,)
        self.session.speed = 0

    def test_map_audit(self):
        self.assertEqual(self.roads.document["unsupported_restrictions"], [])
        self.assertGreater(len(self.roads.restrictions), 250)
        self.assertEqual(len(self.roads.document["conditional_notes"]), 2)
        self.assertTrue(all(e.a in self.roads.nodes and e.b in self.roads.nodes for e in self.roads.edges.values()))
        for stop in self.game.stops.values():
            edge = self.roads.edges[stop.edge]
            self.assertEqual(edge.layer, "0")
        self.assertTrue(all(edge.length >= 30 for edge in self.game.street_edges))

    def test_district_route_avoids_irrelevant_history_explosion(self):
        start = self.roads.edges[self.game.depot.edge]
        target = self.roads.edges[self.game.stops["waterloo"].edge]
        with patch.object(self.roads, "speed_limit", wraps=self.roads.speed_limit) as speed_limit:
            path = self.roads.route(start, target, (start.way,), set())
        with patch.object(self.roads, "route_history", side_effect=lambda history: history):
            with patch.object(self.roads, "speed_limit", wraps=self.roads.speed_limit) as original_speed_limit:
                original = self.roads.route(start, target, (start.way,), set())
        self.assertIsNotNone(path)
        self.assertEqual(path, original)
        self.assertEqual((path[0], path[-1]), (start.id, target.id))
        self.assertLess(speed_limit.call_count, 10000)
        self.assertLess(speed_limit.call_count * 10, original_speed_limit.call_count)
        history = (start.way,)
        for current, following in zip(path, path[1:]):
            edge, next_edge = self.roads.edges[current], self.roads.edges[following]
            self.assertTrue(self.roads.legal(edge, next_edge, history), (current, following))
            history = self.roads.history(history, next_edge.way)

    def test_vehicle_cap_and_high_speed_path_validation(self):
        edge = next(e for e in self.roads.edges.values() if not e.wrongway and e.length > 100)
        a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
        self.session.point = (a[0] * 0.8 + b[0] * 0.2, a[1] * 0.8 + b[1] * 0.2)
        self.session.edge, self.session.heading = edge.id, self.roads.angle(edge)
        self.session.history = (edge.way,)
        self.cmd("pause", paused=False)
        maximum = DRIVING["max_speed"]
        self.assertEqual(maximum * 3.6, 160)
        x, y = self.session.point
        distance = maximum * 0.75
        self.cmd("move", x=x + math.cos(self.session.heading) * distance,
                 y=y + math.sin(self.session.heading) * distance,
                 heading=self.session.heading, speed=maximum, dt=0.75)
        self.assertEqual(self.session.speed, maximum)
        with self.assertRaisesRegex(RuleError, "speed"):
            self.cmd("move", x=self.session.point[0], y=self.session.point[1],
                     heading=self.session.heading, speed=maximum + 0.01, dt=0)

    def test_complete_trip_and_replay_cannot_pay_twice(self):
        self.cmd("accept")
        self.at_stop(self.session.pickup)
        self.cmd("service")
        self.session.elapsed += 2
        self.game.advance_city(self.session, 2)
        self.assertEqual(self.session.phase, "onboard")
        self.at_stop(self.session.destination)
        old_money = self.session.money
        self.session.drive_state["slip"] = 0.25
        response = self.cmd("service")
        self.assertEqual(self.session.money, old_money + self.session.fare)
        self.assertEqual(self.session.drive_state["slip"], 0)
        replay = self.game.command(self.session.id, self.session.seq, "service", {})
        self.assertEqual(response, replay)
        self.assertEqual(self.session.trips, 1)
        with self.assertRaises(RuleError):
            self.game.command(self.session.id, self.session.seq, "recover", {})
        self.cmd("next")
        self.assertEqual(self.session.phase, "available")

    def test_full_trip_by_driving_the_real_graph(self):
        self.cmd("accept")
        self.session.order.deadline = math.inf
        self.session.incident = 1_000_000
        self.cmd("pause", paused=False)
        for expected_phase in ("onboard", "complete"):
            target = self.game.target(self.session)
            route = self.roads.route(
                self.roads.edges[self.session.edge], self.roads.edges[target.edge],
                self.session.history, self.session.closed,
            )
            self.assertIsNotNone(route)
            vertices = [self.session.point, *[self.roads.nodes[self.roads.edges[key].b] for key in route[:-1]], target.point]
            vertices = [point for index, point in enumerate(vertices) if index == 0 or math.dist(point, vertices[index - 1]) > .01]

            def line_to(destination):
                origin = self.session.point
                steps = max(1, math.ceil(math.dist(origin, destination) / 10))
                heading = math.atan2(destination[1] - origin[1], destination[0] - origin[0])
                for i in range(1, steps + 1):
                    point = tuple(a + (b - a) * i / steps for a, b in zip(origin, destination))
                    self.cmd("move", x=point[0], y=point[1], heading=heading, speed=3,
                             dt=math.dist(self.session.point, point) / 3)

            # Narrow lanes require steering before the nose reaches a corner,
            # not instantaneous heading changes while following a sharp vertex.
            for index in range(1, len(vertices) - 1):
                before, node, after = vertices[index - 1:index + 2]
                incoming, outgoing = math.dist(before, node), math.dist(node, after)
                trim = min(3.5, incoming * .45, outgoing * .45)
                start = tuple(b + (a - b) * trim / incoming for a, b in zip(before, node))
                end = tuple(b + (a - b) * trim / outgoing for a, b in zip(after, node))
                line_to(start)
                for step in range(1, 21):
                    t = step / 20
                    point = tuple((1 - t) ** 2 * a + 2 * t * (1 - t) * b + t ** 2 * c
                                  for a, b, c in zip(start, node, end))
                    tangent = tuple((1 - t) * (b - a) + t * (c - b) for a, b, c in zip(start, node, end))
                    self.cmd("move", x=point[0], y=point[1], heading=math.atan2(tangent[1], tangent[0]),
                             speed=3, dt=math.dist(self.session.point, point) / 3)
            line_to(vertices[-1])
            self.cmd("move", x=self.session.point[0], y=self.session.point[1], heading=self.session.heading, speed=0, dt=0)
            self.cmd("service")
            if expected_phase == "onboard":
                self.cmd("move", x=self.session.point[0], y=self.session.point[1],
                         heading=self.session.heading, speed=0, dt=2)
            self.assertEqual(self.session.phase, expected_phase)
        self.assertEqual(self.session.trips, 1)

    def test_pickup_requires_stopped_and_correct_level(self):
        pickup = self.game.stops["waterloo"]
        order = self.game.make_order(self.session, pickup)
        self.session.order = order
        self.game.display_order(self.session, order, "pickup", "accepted")
        with self.assertRaises(RuleError):
            self.cmd("service")
        self.at_stop(self.session.pickup)
        self.session.speed = 3
        with self.assertRaises(RuleError):
            self.cmd("service")
        self.session.speed = 0
        self.assertTrue(self.game.stop_valid(self.session, self.game.stops[self.session.pickup]))

    def test_paused_motion_and_nonfinite_values_rejected(self):
        with self.assertRaises(RuleError):
            self.cmd("move", x=self.session.point[0] + 1, y=self.session.point[1], speed=1, heading=0, dt=1)
        with self.assertRaises(RuleError):
            self.cmd("move", x=math.nan, y=0, speed=0, heading=0, dt=0)
        self.assertEqual(self.session.fuel, 100)
        self.assertEqual(self.session.elapsed, 0)

    def test_paused_tick_packet_does_not_advance_timeline(self):
        payload = {
            "x": self.session.point[0],
            "y": self.session.point[1],
            "speed": 0,
            "heading": self.session.heading,
            "dt": 1 / 60,
            "ticks": [{"gas": False}],
        }
        with self.assertRaisesRegex(RuleError, "Resume the game"):
            self.cmd("move", **payload)
        self.assertEqual(self.session.input_tick, 0)
        self.assertEqual(self.session.elapsed, 0)

    def test_boarding_ticks_do_not_move_or_advance_drive_dynamics(self):
        self.cmd("pause", paused=False)
        self.session.speed = 8
        self.session.drive_state["slip"] = 0.25
        self.session.boarding = {"starts": 0, "ends": 100}
        point = self.session.point
        response = self.cmd(
            "move",
            x=point[0], y=point[1], speed=0, heading=self.session.heading,
            dt=1 / 60, ticks=[{"gas": True, "right": True}],
        )
        self.assertEqual(self.session.point, point)
        self.assertEqual(self.session.speed, 0)
        self.assertEqual(self.session.drive_state["slip"], 0.25)
        self.assertEqual(response["input_ack"]["tick_end"], 1)

    def test_movement_fuel_congestion_and_pause_clock(self):
        self.cmd("pause", paused=False)
        x, y = self.session.point
        heading = self.session.heading
        point = (x + math.cos(heading) * 2, y + math.sin(heading) * 2)
        self.cmd("move", x=point[0], y=point[1], speed=2, heading=heading, dt=1)
        self.assertLess(self.session.fuel, 100)
        self.assertEqual(self.session.elapsed, 1)
        self.cmd("pause", paused=True)
        self.cmd("move", x=point[0], y=point[1], speed=0, heading=heading, dt=0)
        self.assertEqual(self.session.elapsed, 1)

    def test_public_traffic_gate_and_unmodelled_congestion_stay_off(self):
        state = self.game.snapshot(self.session)
        self.assertNotIn("traffic", state)
        self.assertFalse(self.roads.document["transport_simulation"]["enabled"])
        self.assertFalse(self.game._road_population_prototype_enabled)
        self.assertFalse(state["internal_transport"])
        self.assertEqual(state["transport"]["actors"], [])
        self.assertFalse(state["congestion_notice"])

    def test_internal_travel_time_estimate_drives_congestion_notice(self):
        edge = self.roads.edges[self.session.edge]
        free_flow = edge.length / self.roads.speed_limit(edge, self.session.point, self.session.heading)
        self.session.travel_times.estimate(edge.id, free_flow * 2, self.session.elapsed, confidence=.8)
        self.assertFalse(self.game.snapshot(self.session)["congestion_notice"])

        self.game._travel_time_integration_enabled = True
        try:
            target = self.game.stops["waterloo"].edge
            self.session.route_key = None
            with patch.object(self.roads, "route", wraps=self.roads.route) as route:
                self.game.plan(self.session, target)
                self.assertIs(route.call_args.kwargs["travel_times"], self.session.travel_times)
                self.session.travel_times.estimate(
                    edge.id, free_flow * 3, self.session.elapsed, confidence=.9
                )
                self.game.plan(self.session, target)
                self.assertEqual(route.call_count, 2)

            state = self.game.snapshot(self.session)
            self.assertTrue(state["congestion_notice"])
            self.assertEqual(
                self.session.travel_times.get(edge.id, free_flow, self.session.elapsed).source,
                "estimated",
            )
            self.assertFalse(self.roads.document["transport_simulation"]["enabled"])
        finally:
            self.game._travel_time_integration_enabled = False

    def test_private_traffic_wait_ingestion_is_transactional_and_excludes_nontraffic(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.cmd("pause", paused=False)
        edge = self.roads.edges[TEST_CURVE_PAIR[0]]
        actor = {"id": "observed-car", "kind": "taxi", "length": 2.61, "width": 1.35, "mass": 1500}
        self.game._queue_road_transport_birth(self.session, edge.id, actor)
        lane = self.session._synthetic_birth["lane"]
        self.session._synthetic_birth = None
        flyover = replace(edge, id="overlapping-flyover", way=900000003, layer="1", bridge="yes")
        with patch.dict(self.roads.edges, {flyover.id: flyover}), patch.object(self.game, "_traffic_wait_corridors", {}):
            self.assertFalse(self.game._traffic_wait_corridor_proven(lane))
            for index in range(80):
                invalid = copy.deepcopy(lane)
                invalid["road"]["offset"] += index + 1
                self.assertFalse(self.game._traffic_wait_corridor_proven(invalid))
            self.assertLessEqual(len(self.game._traffic_wait_corridors), 72)
        start, end = lane["start"], lane["end"]
        dx, dy = end[0] - start[0], end[1] - start[1]
        length = math.hypot(dx, dy)
        dx, dy = dx / length, dy / length
        heading = math.atan2(dy, dx)
        nx, ny = start[0] + dx * 20, start[1] + dy * 20
        self.session.transport = TransportSimulation([{
            **actor, "lane": lane, "x": nx, "y": ny, "heading": heading, "speed": 0,
        }])
        self.session.point = nx + dx * (2.61 + 1), ny + dy * (2.61 + 1)
        self.session.edge, self.session.heading, self.session.speed = edge.id, heading, .3
        self.session.history = (edge.way,)
        payload = {"x": self.session.point[0], "y": self.session.point[1],
                   "heading": heading, "speed": .3, "dt": 4 / 60, "ticks": [{}] * 4}
        before = self.session.travel_times.revision
        with patch.object(self.game, "update_position", side_effect=RuleError("rejected")):
            with self.assertRaisesRegex(RuleError, "rejected"):
                self.cmd("move", **payload)
        self.assertEqual(self.session.travel_times.revision, before)
        self.assertEqual(self.session.transport.tick, 0)
        response = self.cmd("move", **payload)
        free_flow = edge.length / self.roads.speed_limit(edge, self.session.point, heading)
        result = self.session.travel_times.get(edge.id, free_flow, self.session.elapsed)
        self.assertEqual(result.source, "wait")
        self.assertAlmostEqual(result.seconds - free_flow, 4 / 60)
        self.assertEqual(self.session.travel_times._measured, {})
        self.assertFalse(response["congestion_notice"])
        revision = self.session.travel_times.revision
        self.assertEqual(self.game.command(self.session.id, response["seq"], "move", payload), response)
        self.assertEqual(self.session.travel_times.revision, revision)
        paused = self.cmd("pause", paused=True, preserve_speed=True)
        self.assertEqual(paused["transport"]["tick"], response["transport"]["tick"])
        self.assertAlmostEqual(self.session.travel_times.get(edge.id, free_flow, self.session.elapsed).seconds,
                               result.seconds)
        self.cmd("pause", paused=False)
        ticks = [{"gas": True}, {}, {}] * 6
        for _ in range(4):
            self.cmd("move", x=self.session.point[0], y=self.session.point[1],
                     heading=heading, speed=self.session.speed, dt=len(ticks) / 60, ticks=ticks)
        result = self.session.travel_times.get(edge.id, free_flow, self.session.elapsed)
        self.assertAlmostEqual(result.seconds - free_flow, 70 / 60)
        self.game._travel_time_integration_enabled = True
        self.addCleanup(setattr, self.game, "_travel_time_integration_enabled", False)
        self.assertTrue(self.game.snapshot(self.session)["congestion_notice"])
        self.game._travel_time_integration_enabled = False
        self.session.speed = 0
        self.cmd("move", x=self.session.point[0], y=self.session.point[1],
                 heading=heading, speed=0, dt=2 / 60, ticks=[{}] * 2)
        stopped = self.session.travel_times.get(edge.id, free_flow, self.session.elapsed)
        self.assertAlmostEqual(stopped.seconds, result.seconds)
        self.session.closed.add(edge.way)
        self.cmd("move", x=self.session.point[0], y=self.session.point[1],
                 heading=heading, speed=0, dt=1 / 60, ticks=[{}])
        self.assertIsNone(self.session.travel_times.get(edge.id, free_flow, self.session.elapsed))
        self.assertEqual(self.session._traffic_waits, {})

    def test_private_traffic_wait_ingestion_tracks_player_led_queue(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.cmd("pause", paused=False)
        edge = self.roads.edges[TEST_CURVE_PAIR[0]]
        actor = {"id": "lead", "kind": "taxi", "length": 2.61, "width": 1.35, "mass": 1500}
        self.game._queue_road_transport_birth(self.session, edge.id, actor)
        lane = self.session._synthetic_birth["lane"]
        self.session._synthetic_birth = None
        start, end = lane["start"], lane["end"]
        dx, dy = end[0] - start[0], end[1] - start[1]
        length = math.hypot(dx, dy)
        dx, dy = dx / length, dy / length
        heading = math.atan2(dy, dx)
        nx, ny = start[0] + dx * 20, start[1] + dy * 20
        self.session.transport = TransportSimulation([
            {**actor, "lane": lane, "x": nx, "y": ny, "heading": heading, "speed": 0},
            {**actor, "id": "follower", "lane": lane, "x": nx - dx * 3.61,
             "y": ny - dy * 3.61, "heading": heading, "speed": 0},
            {**actor, "id": "rear", "length": 3.2, "lane": lane, "x": nx - dx * 7.22,
             "y": ny - dy * 7.22, "heading": heading, "speed": 0},
        ])
        self.session.point = nx + dx * 3.61, ny + dy * 3.61
        self.session.edge, self.session.heading, self.session.speed = edge.id, heading, .3
        self.session.history = (edge.way,)
        payload = {"x": self.session.point[0], "y": self.session.point[1],
                   "heading": heading, "speed": .3, "dt": 4 / 60, "ticks": [{}] * 4}
        with patch.object(self.game, "update_position", side_effect=RuleError("rejected")):
            with self.assertRaisesRegex(RuleError, "rejected"):
                self.cmd("move", **payload)
        self.assertEqual(self.session._traffic_waits, {})
        self.assertEqual(self.session.transport.tick, 0)
        response = self.cmd("move", **payload)
        self.assertEqual(set(self.session._traffic_waits), {"lead", "follower", "rear"})
        free_flow = edge.length / self.roads.speed_limit(edge, self.session.point, heading)
        observation = self.session.travel_times.get(edge.id, free_flow, self.session.elapsed)
        self.assertEqual(observation.source, "wait")
        self.assertAlmostEqual(observation.seconds - free_flow, 4 / 60)
        player = {"x": self.session.point[0], "y": self.session.point[1],
                  "edge": edge.id, "heading": heading, "speed": .3,
                  "length": DRIVING["taxi_length"], "width": DRIVING["taxi_width"]}
        separated = copy.deepcopy(self.session.transport)
        for actor_id in ("follower", "rear"):
            separated.actors[actor_id]["x"] -= dx * 3
            separated.actors[actor_id]["y"] -= dy * 3
        _, waiting = self.game._traffic_wait_tick(
            copy.deepcopy(separated.actors), separated, player, set(), False
        )
        self.assertEqual(waiting, {"lead"})
        player.update(x=player["x"] + dx * 8, y=player["y"] + dy * 8)
        _, waiting = self.game._traffic_wait_tick(
            copy.deepcopy(self.session.transport.actors), self.session.transport, player, set(), False
        )
        self.assertEqual(waiting, set())
        revision = self.session.travel_times.revision
        self.assertEqual(self.game.command(self.session.id, response["seq"], "move", payload), response)
        self.assertEqual(self.session.travel_times.revision, revision)
        paused = self.cmd("pause", paused=True, preserve_speed=True)
        self.assertEqual(paused["transport"]["tick"], response["transport"]["tick"])
        self.assertEqual(self.session.travel_times.revision, revision)
        self.cmd("pause", paused=False)
        self.session.speed = 0
        self.cmd("move", x=self.session.point[0], y=self.session.point[1],
                 heading=heading, speed=0, dt=1 / 60, ticks=[{}])
        self.assertTrue(all(not active for _, active in self.session._traffic_waits.values()))
        self.session.closed.add(edge.way)
        self.cmd("move", x=self.session.point[0], y=self.session.point[1],
                 heading=heading, speed=0, dt=1 / 60, ticks=[{}])
        self.assertEqual(self.session._traffic_waits, {})

    def test_move_acknowledges_tick_indexed_controls_once(self):
        self.cmd("pause", paused=False)
        payload = {
            "x": self.session.point[0],
            "y": self.session.point[1],
            "speed": 0,
            "heading": self.session.heading,
            "dt": 2 / 60,
            "steering_sensitivity": 2.5,
            "ticks": [{"gas": True}, {"gas": False, "brake": True}],
        }
        response = self.cmd("move", **payload)
        self.assertEqual(response["input_ack"], {
            "seq": self.session.seq,
            "tick_start": 0,
            "tick_end": 2,
        })
        replay = self.game.command(
            self.session.id, self.session.seq, "move", payload
        )
        self.assertEqual(response, replay)
        self.assertEqual(self.session.input_tick, 2)

    def test_live_transport_timeline_is_idempotent_and_freezes_with_pause(self):
        self.cmd("pause", paused=False)
        payload = {
            "x": self.session.point[0],
            "y": self.session.point[1],
            "speed": 0,
            "heading": self.session.heading,
            "dt": 1 / 60,
            "ticks": [{"gas": False}],
        }
        response = self.cmd("move", **payload)
        self.assertEqual(response["transport"]["tick"], 1)
        self.assertEqual(response["transport"]["seq"], response["seq"])
        self.assertEqual(response["transport"]["player_road"],
                         {"tick": 1, "edge_id": response["edge"], "deck": None})
        self.assertEqual(
            self.game.command(self.session.id, response["seq"], "move", payload),
            response,
        )
        self.assertEqual(self.session.transport.tick, 1)

        paused = self.cmd("pause", paused=True, preserve_speed=True)
        self.assertTrue(paused["transport"]["paused"])
        self.assertEqual(paused["transport"]["tick"], 1)
        self.assertEqual(paused["transport"]["player_road"], response["transport"]["player_road"])
        recovered = self.cmd("recover")
        self.assertNotIn("player_road", recovered["transport"])

    def test_legacy_move_invalidates_player_road_observation(self):
        self.cmd("pause", paused=False)
        payload = {"x": self.session.point[0], "y": self.session.point[1],
                   "speed": 0, "heading": self.session.heading, "dt": 1 / 60}
        observed = self.cmd("move", **payload, ticks=[{}])
        self.assertIn("player_road", observed["transport"])
        legacy = self.cmd("move", **payload)
        self.assertNotIn("player_road", legacy["transport"])
        self.assertIn("player_road", self.cmd("move", **payload, ticks=[{}])["transport"])
        empty = self.cmd("move", **{**payload, "dt": 0}, ticks=[])
        self.assertNotIn("player_road", empty["transport"])

    def test_live_transport_resolves_player_contact_during_authoritative_replay(self):
        heading = self.session.heading
        point = self.session.point
        self.session.transport = TransportSimulation([{
            "id": "traffic-1",
            "kind": "car",
            "x": point[0] + math.cos(heading) * 2.5,
            "y": point[1] + math.sin(heading) * 2.5,
            "heading": heading,
            "speed": -10,
            "length": DRIVING["taxi_length"],
            "width": DRIVING["taxi_width"],
            "mass": 1500,
        }])
        self.cmd("pause", paused=False)
        response = self.cmd(
            "move",
            x=point[0], y=point[1], speed=0, heading=heading,
            dt=1 / 60, ticks=[{"gas": False}],
        )
        self.assertEqual(response["transport"]["tick"], 1)
        self.assertEqual(response["transport"]["events"], [{
            "type": "contact", "actors": ["__player__", "traffic-1"],
        }])
        self.assertEqual(response["transport"]["player_road"],
                         {"tick": 1, "edge_id": response["edge"], "deck": None})
        self.assertLess(response["speed"], 0)
        self.assertNotEqual((response["x"], response["y"]), point)
        self.assertLess(math.dist((response["x"], response["y"]), point), 0.5)
        self.assertEqual(
            self.game.command(self.session.id, response["seq"], "move", {
                "x": point[0], "y": point[1], "speed": 0, "heading": heading,
                "dt": 1 / 60, "ticks": [{"gas": False}],
            }),
            response,
        )
        self.assertEqual(self.session.transport.tick, 1)

    def test_road_contact_reports_blocked_if_player_correction_cannot_fit(self):
        x, y = self.session.point
        heading = self.session.heading
        dx, dy = math.cos(heading), math.sin(heading)
        length, width = DRIVING["taxi_length"], DRIVING["taxi_width"]
        nx, ny = x + dx * 2.45, y + dy * 2.45
        end = [nx + dx * (length / 2 + .01), ny + dy * (length / 2 + .01)]
        lane = {"start": [end[0] - dx * 20, end[1] - dy * 20], "end": end, "speed": 5,
                "road": {"edge_id": "test", "way": 123456, "width": 3, "offset": 0, "estimated": True}}
        self.session.transport = TransportSimulation([{
            "id": "road-1", "x": nx, "y": ny, "heading": heading,
            "speed": 0, "length": length, "width": width, "mass": 1500, "lane": lane,
        }])
        self.cmd("pause", paused=False)
        payload = {"x": x, "y": y, "speed": 0, "heading": heading, "dt": 1 / 60, "ticks": [{"gas": False}]}

        def prevent_player_correction(current, desired, angle, edge, *args, **kwargs):
            return current, edge, True, False

        with patch.object(self.roads, "constrain", side_effect=prevent_player_correction):
            response = self.cmd("move", **payload)
        self.assertEqual(response["transport"]["player_road"],
                         {"tick": 1, "edge_id": response["edge"], "deck": None})
        vehicle = response["transport"]["actors"][0]
        self.assertTrue(vehicle["blocked"])
        self.assertIn({"type": "blocked", "actors": ["__player__", "road-1"], "reason": "unresolved_contact"},
                      response["transport"]["events"])
        progress = (vehicle["x"] - lane["start"][0]) * dx + (vehicle["y"] - lane["start"][1]) * dy
        self.assertLessEqual(progress, 20 - length / 2 + 1e-8)
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), response)

    def test_live_transport_snapshot_stays_bounded_at_actor_capacity(self):
        point = self.session.point
        self.session.transport = TransportSimulation([{
            "id": f"car-{index:02}",
            "kind": "car",
            "x": point[0] + 1000 + index * 10,
            "y": point[1] + 1000,
            "heading": 0,
            "speed": 0,
            "length": DRIVING["taxi_length"],
            "width": DRIVING["taxi_width"],
            "mass": 1500,
        } for index in range(72)])
        self.cmd("pause", paused=False)
        response = self.cmd(
            "move",
            x=point[0], y=point[1], speed=0, heading=self.session.heading,
            dt=1 / 60, ticks=[{"gas": False}],
        )
        encoded = json.dumps(response["transport"], separators=(",", ":")).encode()
        self.assertLessEqual(len(response["transport"]["actors"]), 72)
        self.assertLessEqual(len(encoded), 12 * 1024)

    def test_internal_synthetic_birth_is_acknowledged_then_admitted_once(self):
        point = self.session.point
        actor = {
            "id": "synthetic-1", "length": 4, "width": 2, "mass": 1200,
            "lane": {"start": [point[0] - 602, point[1]], "end": [point[0] + 598, point[1]], "speed": 10},
        }
        with self.assertRaisesRegex(RuleError, "disabled"):
            self.game._queue_synthetic_transport_birth(self.session, actor)
        self.cmd("pause", paused=False)
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.game._queue_synthetic_transport_birth(self.session, actor)
        payload = {
            "x": point[0], "y": point[1], "speed": 0, "heading": self.session.heading,
            "dt": 2 / 60, "ticks": [{"gas": False}] * 2,
        }
        with self.assertRaises(RuleError):
            self.game.command(self.session.id, self.session.seq + 1, "move", {**payload, "dt": 1})
        self.assertIsNotNone(self.session._synthetic_birth)
        with patch.object(self.game, "update_position", side_effect=RuleError("rejected")):
            with self.assertRaisesRegex(RuleError, "rejected"):
                self.cmd("move", **payload)
        self.assertEqual(self.session.transport.tick, 0)
        self.assertIsNotNone(self.session._synthetic_birth)
        acknowledged = self.cmd("move", **payload)
        self.assertEqual(acknowledged["transport"]["tick"], 2)
        self.assertEqual(acknowledged["transport"]["pending_birth"]["tick"], 3)
        self.assertEqual(acknowledged["transport"]["actors"], [])
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), acknowledged)
        paused = self.cmd("pause", paused=True, preserve_speed=True)
        self.assertEqual(paused["transport"]["pending_birth"]["tick"], 3)
        self.cmd("pause", paused=False)
        response = self.cmd("move", **payload)
        self.assertEqual(response["transport"]["admissions"], [{
            "type": "admission", "actors": ["synthetic-1"], "outcome": "admitted",
        }])
        self.assertEqual([actor["id"] for actor in response["transport"]["actors"]], ["synthetic-1"])
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), response)
        self.assertEqual(self.session.transport.tick, 4)
        self.assertFalse(self.roads.document["transport_simulation"]["enabled"])

    def test_internal_birth_rechecks_current_authoritative_player_pose(self):
        origin = self.session.point
        target = None
        for edge in self.roads.edges.values():
            if edge.length < 20:
                continue
            a, b = self.roads.nodes[edge.a], self.roads.nodes[edge.b]
            point = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            heading = self.roads.angle(edge)
            if math.dist(origin, point) > 600 and self.roads.body_fits(point, heading, edge):
                target = edge, point, heading
                break
        self.assertIsNotNone(target)
        edge, point, heading = target
        actor = {
            "id": "synthetic-2", "length": 4, "width": 2, "mass": 1200,
            "lane": {"start": [point[0] - 2, point[1]], "end": [point[0] + 1198, point[1]], "speed": 10},
        }
        self.cmd("pause", paused=False)
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.game._queue_synthetic_transport_birth(self.session, actor)
        self.cmd("move", x=origin[0], y=origin[1], speed=0, heading=self.session.heading,
                 dt=1 / 60, ticks=[{"gas": False}])
        self.session.point, self.session.edge, self.session.heading = point, edge.id, heading
        self.session.history = (edge.way,)
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 2 / 60, "ticks": [{"gas": False}] * 2}
        response = self.cmd("move", **payload)
        self.assertEqual(response["transport"]["admissions"][0]["outcome"], "safety")
        self.assertEqual(response["transport"]["actors"], [])
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), response)
        self.assertEqual(self.session.transport.tick, 3)

    def test_internal_birth_at_capacity_keeps_all_existing_traffic(self):
        x, y = self.session.point
        self.session.transport = TransportSimulation([{
            "id": f"car-{index:02}", "x": x + 1000 + index * 20, "y": y + 1000,
            "length": 4, "width": 2, "mass": 1200,
        } for index in range(72)])
        self.cmd("pause", paused=False)
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.game._queue_synthetic_transport_birth(self.session, {
            "id": "suppressed", "length": 4, "width": 2, "mass": 1200,
            "lane": {"start": [x - 602, y], "end": [x + 598, y], "speed": 10},
        })
        payload = {"x": x, "y": y, "speed": 0, "heading": self.session.heading,
                   "dt": 1 / 60, "ticks": [{"gas": False}]}
        before = self.cmd("move", **payload)
        after = self.cmd("move", **payload)
        self.assertEqual(after["transport"]["admissions"][0]["outcome"], "capacity")
        self.assertEqual(after["transport"]["actors"], before["transport"]["actors"])
        self.assertEqual(len(after["transport"]["actors"]), 72)
        self.assertEqual(self.session.travel_times._measured, {})
        self.assertEqual(self.session.travel_times._waits, {})

    def test_internal_population_continues_a_finished_real_road_curve_without_teleporting(self):
        first = "101205484:0:1182950283"
        second = "101205484:1:332244341"
        third = "101205484:2:274243083"
        self.game._synthetic_transport_prototype_enabled = True
        self.game._road_population_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        self.cmd("pause", paused=False)
        spec = TRAFFIC_ARCHETYPE_DIMENSIONS["taxi"]
        actor = self.game._queue_road_transport_birth(self.session, first, {
            "id": "continuing-taxi", "kind": "taxi", "length": spec["length"],
            "width": spec["width"], "mass": 1500,
        }, second)
        self.session._synthetic_birth = None
        old_lane = actor["lane"]
        actor.update(x=old_lane["end"][0], y=old_lane["end"][1],
                     heading=old_lane["curve"]["headings"][1], speed=0, curve_progress=1)
        self.session.transport = TransportSimulation([actor])
        self.session._population_next_tick = 100000
        payload = {"x": self.session.point[0], "y": self.session.point[1], "speed": 0,
                   "heading": self.session.heading, "dt": 1 / 60, "ticks": [{}]}
        self.session.closed = {self.roads.edges[third].way}
        closed = self.cmd("move", **payload)
        self.assertEqual(closed["transport"]["actors"][0]["lane"], old_lane)
        self.session.closed = set()
        continued = self.cmd("move", **payload)
        body = continued["transport"]["actors"][0]
        self.assertEqual(body["id"], actor["id"])
        self.assertEqual((body["x"], body["y"], body["heading"]),
                         (actor["x"], actor["y"], actor["heading"]))
        self.assertEqual(body["lane"]["road"]["edge_id"], second)
        self.assertEqual(body["lane"]["transition"]["edge_id"], third)
        self.assertEqual(body["curve_progress"], 0)
        simulation = TransportSimulation.from_snapshot(continued["transport"])
        end = body["lane"]["end"]
        player = {"id": "__player__", "kind": "taxi", "x": end[0], "y": end[1],
                  "heading": body["heading"], "speed": 0, "length": DRIVING["taxi_length"],
                  "width": DRIVING["taxi_width"], "mass": 1500}
        simulation.step_external_actor(player)
        self.assertEqual(simulation.actors[actor["id"]]["curve_progress"], 0)
        simulation.step_external_actor({**player, "x": end[0] + 1000, "y": end[1] + 1000})
        self.assertGreater(simulation.actors[actor["id"]]["curve_progress"], 0)
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), continued)
        moving = self.cmd("move", **payload)
        self.assertGreater(moving["transport"]["actors"][0]["curve_progress"], 0)
        batch = {**payload, "dt": 18 / 60, "ticks": [{}] * 18}
        for _ in range(120):
            moved = self.cmd("move", **batch)
            body = moved["transport"]["actors"][0]
            if body["curve_progress"] == 1 or body["lane"]["road"]["edge_id"] != second:
                break
        else:
            self.fail("Continued vehicle did not complete the checked road pair")
        self.assertEqual(body["id"], actor["id"])

    def test_internal_population_accepts_disjoint_real_straight_and_curved_roads(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        spec = TRAFFIC_ARCHETYPE_DIMENSIONS["taxi"]
        actor = {"id": "curve", "kind": "taxi", "length": spec["length"],
                 "width": spec["width"], "mass": 1500}
        curve = self.game._queue_road_transport_birth(
            self.session, TEST_CURVE_PAIR[0], actor, TEST_CURVE_PAIR[1]
        )
        self.session._synthetic_birth = None
        self.session.transport = TransportSimulation([curve])
        self.game._queue_road_transport_birth(
            self.session, "101205484:1:332244341", {**actor, "id": "straight"}
        )
        self.session.transport.schedule_external_birth(self.session._synthetic_birth)
        player = {"id": "__player__", "kind": "taxi", "x": 5000, "y": 5000,
                  "heading": 0, "speed": 0, "length": DRIVING["taxi_length"],
                  "width": DRIVING["taxi_width"], "mass": 1500}
        self.session.transport.step_external_actor(player)
        self.assertEqual(self.session.transport.events[0]["outcome"], "admitted")
        for _ in range(60):
            self.session.transport.step_external_actor(player)
        self.assertGreater(self.session.transport.actors["curve"]["curve_progress"], 0)
        straight = self.session.transport.actors["straight"]
        self.assertGreater(math.dist(straight["lane"]["start"], (straight["x"], straight["y"])),
                           straight["length"] / 2)

    def test_internal_population_continues_leader_with_a_queued_follower(self):
        first = "101205484:0:1182950283"
        second = "101205484:1:332244341"
        third = "101205484:2:274243083"
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        spec = TRAFFIC_ARCHETYPE_DIMENSIONS["taxi"]
        rear = self.game._queue_road_transport_birth(self.session, first, {
            "id": "rear", "kind": "taxi", "length": spec["length"],
            "width": spec["width"], "mass": 1500,
        }, second)
        self.session._synthetic_birth = None
        front = copy.deepcopy(rear)
        front["id"] = "front"
        old_lane = front["lane"]
        front.update(x=old_lane["end"][0], y=old_lane["end"][1],
                     heading=old_lane["curve"]["headings"][1], speed=0, curve_progress=1)
        transport = self.session.transport = TransportSimulation([rear, front])
        self.session.closed = {self.roads.edges[third].way}
        self.game._continue_road_population(self.session, transport)
        self.assertEqual(transport.actors["front"]["lane"], old_lane)
        self.session.closed = set()
        self.game._continue_road_population(self.session, transport)
        self.assertEqual(transport.actors["front"]["lane"]["road"]["edge_id"], second)
        self.assertEqual(transport.actors["front"]["lane"]["transition"]["edge_id"], third)
        self.assertEqual((transport.actors["front"]["x"], transport.actors["front"]["y"]),
                         (front["x"], front["y"]))
        replay = TransportSimulation.from_snapshot(transport.snapshot())
        player = {"id": "__player__", "kind": "taxi", "x": 5000, "y": 5000,
                  "heading": 0, "speed": 0, "length": DRIVING["taxi_length"],
                  "width": DRIVING["taxi_width"], "mass": 1500}
        minimum_gap = math.hypot(spec["length"], spec["width"]) + 45 / 60
        for _ in range(2500):
            transport.step_external_actor(player)
            replay.step_external_actor(player)
            self.assertEqual(transport.snapshot(), replay.snapshot())
            self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in transport.events))
            front, rear = transport.actors["front"], transport.actors["rear"]
            self.assertGreaterEqual(math.dist((front["x"], front["y"]), (rear["x"], rear["y"])),
                                    minimum_gap - 1e-8)
        self.assertGreater(front["curve_progress"], .8)
        self.assertGreater(rear["curve_progress"], .5)
        self.assertEqual(front["curve_progress"], 1)
        self.assertEqual(rear["curve_progress"], 1)
        self.game._continue_road_population(self.session, transport)
        self.assertEqual(transport.actors["rear"]["lane"], transport.actors["front"]["lane"])
        replay = TransportSimulation.from_snapshot(transport.snapshot())
        for _ in range(600):
            transport.step_external_actor(player)
            replay.step_external_actor(player)
            self.assertEqual(transport.snapshot(), replay.snapshot())
            self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in transport.events))
            front, rear = transport.actors["front"], transport.actors["rear"]
            self.assertGreaterEqual(math.dist((front["x"], front["y"]), (rear["x"], rear["y"])),
                                    minimum_gap - 1e-8)
        self.assertGreater(rear["curve_progress"], .5)
        self.assertLess(rear["curve_progress"], 1)

    def test_internal_population_continues_mixed_size_queue_on_real_roads(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        ordinary = ("101205484:0:1182950283", "101205484:1:332244341", "101205484:2:274243083")
        long_vehicle = ("102443799:14:9645244084", "102443799:15:332251828", "1200878734:0:11134374487")
        cases = (("van", "taxi", ordinary), ("taxi", "van", ordinary),
                 ("taxi", "motorcycle", ordinary), ("bus", "green_minibus", long_vehicle))
        masses = {"taxi": 1500, "van": 1500, "motorcycle": 200, "bus": 9000, "green_minibus": 3000}
        player = {"id": "__player__", "kind": "taxi", "x": 5000, "y": 5000,
                  "heading": 0, "speed": 0, "length": DRIVING["taxi_length"],
                  "width": DRIVING["taxi_width"], "mass": 1500}
        for front_kind, rear_kind, (first, second, third) in cases:
            with self.subTest(front=front_kind, rear=rear_kind):
                self.session.transport = TransportSimulation()
                vehicles = []
                for actor_id, kind in (("front", front_kind), ("rear", rear_kind)):
                    spec = TRAFFIC_ARCHETYPE_DIMENSIONS[kind]
                    actor = self.game._queue_road_transport_birth(self.session, first, {
                        "id": actor_id, "kind": kind, "length": spec["length"],
                        "width": spec["width"], "mass": masses[kind],
                    }, second)
                    self.session._synthetic_birth = None
                    vehicles.append(actor)
                front, rear = vehicles
                lane = front["lane"]
                front.update(x=lane["end"][0], y=lane["end"][1],
                             heading=lane["curve"]["headings"][1], speed=0, curve_progress=1)
                transport = self.session.transport = TransportSimulation(vehicles)
                self.game._continue_road_population(self.session, transport)
                self.assertEqual(transport.actors["front"]["lane"]["road"]["edge_id"], second)
                self.assertEqual(transport.actors["front"]["lane"]["transition"]["edge_id"], third)
                minimum_gap = (math.hypot(front["length"], front["width"])
                               + math.hypot(rear["length"], rear["width"])) / 2 + 45 / 60
                replay = TransportSimulation.from_snapshot(transport.snapshot())
                for _ in range(2500):
                    transport.step_external_actor(player)
                    replay.step_external_actor(player)
                    self.assertEqual(transport.snapshot(), replay.snapshot())
                    self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in transport.events))
                    front, rear = transport.actors["front"], transport.actors["rear"]
                    self.assertGreaterEqual(math.dist((front["x"], front["y"]), (rear["x"], rear["y"])),
                                            minimum_gap - 1e-8)
                    if front["curve_progress"] == rear["curve_progress"] == 1:
                        break
                else:
                    self.fail("Mixed-size vehicles did not complete their road pairs")
                self.game._continue_road_population(self.session, transport)
                self.assertEqual(transport.actors["rear"]["lane"]["road"]["edge_id"], second)
                self.assertEqual(transport.actors["rear"]["lane"]["transition"]["edge_id"], third)
                replay = TransportSimulation.from_snapshot(transport.snapshot())
                for _ in range(600):
                    transport.step_external_actor(player)
                    replay.step_external_actor(player)
                    self.assertEqual(transport.snapshot(), replay.snapshot())
                    self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in transport.events))
                    front, rear = transport.actors["front"], transport.actors["rear"]
                    self.assertGreaterEqual(math.dist((front["x"], front["y"]), (rear["x"], rear["y"])),
                                            minimum_gap - 1e-8)
                self.assertGreater(rear["curve_progress"], .5)
                self.assertLess(rear["curve_progress"], 1)

    def test_internal_population_continues_all_vehicle_types_on_real_road_curves(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        player = {"id": "__player__", "kind": "taxi", "x": 5000, "y": 5000,
                  "heading": 0, "speed": 0, "length": DRIVING["taxi_length"],
                  "width": DRIVING["taxi_width"], "mass": 1500}
        fleet = (("taxi", 1500), ("hatchback", 1200), ("sedan", 1200), ("van", 1500),
                 ("bus", 9000), ("green_minibus", 3000), ("red_minibus", 3000), ("motorcycle", 200))
        for kind, mass in fleet:
            with self.subTest(kind=kind):
                if kind in {"bus", "green_minibus", "red_minibus"}:
                    first, second = "102443799:14:9645244084", "102443799:15:332251828"
                else:
                    first, second = "101205484:0:1182950283", "101205484:1:332244341"
                self.session.transport = TransportSimulation()
                self.session._synthetic_birth = None
                spec = TRAFFIC_ARCHETYPE_DIMENSIONS[kind]
                vehicle = self.game._queue_road_transport_birth(self.session, first, {
                    "id": kind, "kind": kind, "mass": mass,
                    "length": spec["length"], "width": spec["width"],
                }, second)
                self.session._synthetic_birth = None
                transport = self.session.transport = TransportSimulation([vehicle])
                for _ in range(3000):
                    transport.step_external_actor(player)
                    current = transport.actors[kind]
                    self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in transport.events))
                    if current["curve_progress"] == 1 and not current.get("reserved"):
                        break
                else:
                    self.fail(f"{kind} did not complete its incoming road pair")
                old_pose = (current["x"], current["y"], current["heading"])
                self.game._continue_road_population(self.session, transport)
                continued = transport.actors[kind]
                self.assertEqual(continued["lane"]["road"]["edge_id"], second)
                self.assertEqual((continued["x"], continued["y"], continued["heading"]), old_pose)
                self.assertEqual(continued["curve_progress"], 0)
                restored = TransportSimulation.from_snapshot(transport.snapshot())
                for _ in range(3000):
                    transport.step_external_actor(player)
                    restored.step_external_actor(player)
                    current, replayed = transport.actors[kind], restored.actors[kind]
                    self.assertEqual((current["x"], current["y"], current["heading"]),
                                     (replayed["x"], replayed["y"], replayed["heading"]))
                    self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in transport.events))
                    if current["curve_progress"] == 1 and not current.get("reserved"):
                        break
                else:
                    self.fail(f"{kind} did not complete its continued road pair")

    @patch.object(Game, "_road_population_pairs", return_value=[TEST_CURVE_PAIR])
    def test_internal_population_acknowledges_admission_and_preserves_retry_pause(self, _pairs):
        fixture = json.loads((ROOT / "tests/fixtures/transport-real-curve.json").read_text())
        lane = fixture["actor"]["lane"]
        for road in self.roads.edges.values():
            point, heading = self.game.midpoint(road), self.roads.angle(road)
            if (road.length >= 20 and road.way != lane["road"]["way"]
                    and math.dist(point, lane["start"]) > 600 and self.roads.body_fits(point, heading, road)):
                break
        else:
            self.fail("No suitable remote player position")
        self.session.point, self.session.edge, self.session.heading = point, road.id, heading
        self.session.history = (road.way,)
        self.game._synthetic_transport_prototype_enabled = True
        self.game._road_population_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        self.cmd("pause", paused=False)
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 1 / 60, "ticks": [{}]}
        with patch.object(self.game, "update_position", side_effect=RuleError("rejected")):
            with self.assertRaisesRegex(RuleError, "rejected"):
                self.cmd("move", **payload)
        self.assertEqual(self.session._population_birth_number, 0)
        self.assertEqual(self.session._population_next_tick, 0)
        acknowledged = self.cmd("move", **payload)
        pending = acknowledged["transport"]["pending_birth"]
        self.assertEqual(pending["tick"], acknowledged["input_ack"]["tick_end"] + 1)
        self.assertEqual(pending["actor"]["id"], "internal-road-1")
        self.assertEqual(pending["actor"]["lane"]["road"], lane["road"])
        self.assertEqual(pending["actor"]["lane"]["curve"], lane["curve"])
        self.assertEqual(pending["actor"]["lane"]["transition"], lane["transition"])
        self.assertEqual(acknowledged["transport"]["actors"], [])
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), acknowledged)
        self.cmd("pause", paused=True, preserve_speed=True)
        self.cmd("pause", paused=False)
        admitted = self.cmd("move", **payload)
        self.assertEqual(admitted["transport"]["admissions"], [
            {"type": "admission", "actors": ["internal-road-1"], "outcome": "admitted"}])
        self.assertEqual([actor["id"] for actor in admitted["transport"]["actors"]], ["internal-road-1"])
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), admitted)
        batch = {**payload, "dt": 18 / 60, "ticks": [{}] * 18}
        crossed = False
        last_progress = admitted["transport"]["actors"][0]["curve_progress"]
        for index in range(90):
            moved = self.cmd("move", **batch)
            self.assertEqual([actor["id"] for actor in moved["transport"]["actors"]], ["internal-road-1"])
            body = moved["transport"]["actors"][0]
            self.assertGreaterEqual(body["curve_progress"], last_progress)
            last_progress = body["curve_progress"]
            crossed |= last_progress >= lane["curve"]["seam"]
            if 0 < last_progress < 1:
                self.assertTrue(body["reserved"])
            if index == 30:
                paused = self.cmd("pause", paused=True, preserve_speed=True)
                self.assertEqual(paused["transport"]["actors"], moved["transport"]["actors"])
                self.assertEqual(paused["transport"]["tick"], moved["transport"]["tick"])
                self.cmd("pause", paused=False)
            if index == 60:
                self.assertGreater(last_progress, lane["curve"]["seam"])
                self.session.closed = {lane["transition"]["way"]}
                closed = self.cmd("move", **batch)
                self.assertEqual(closed["transport"]["actors"][0]["curve_progress"], last_progress)
                self.assertTrue(closed["transport"]["actors"][0]["reserved"])
                self.session.closed = set()
        self.assertTrue(crossed)
        self.assertEqual(last_progress, 1)
        self.assertNotIn("reserved", body)
        self.assertEqual((body["x"], body["y"]), tuple(lane["end"]))
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", batch), moved)
        self.assertFalse(self.roads.document["transport_simulation"]["enabled"])

    def test_internal_population_requires_both_private_gates(self):
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        self.cmd("pause", paused=False)
        payload = {"x": self.session.point[0], "y": self.session.point[1], "speed": 0,
                   "heading": self.session.heading, "dt": 1 / 60, "ticks": [{}]}
        self.game._road_population_prototype_enabled = True
        self.assertNotIn("pending_birth", self.cmd("move", **payload)["transport"])
        self.game._road_population_prototype_enabled = False
        self.game._synthetic_transport_prototype_enabled = True
        self.assertNotIn("pending_birth", self.cmd("move", **payload)["transport"])

    def test_internal_population_reuses_static_candidates_without_exposing_cache(self):
        with patch.object(self.game, "_road_population_candidates", None), \
                patch.object(self.roads, "legal", wraps=self.roads.legal) as legal:
            candidates = self.game._road_population_pairs()
            self.assertTrue(candidates)
            expected = candidates.copy()
            scanned = legal.call_count
            self.assertGreater(scanned, 0)
            candidates.clear()
            self.assertEqual(self.game._road_population_pairs(), expected)
            self.assertEqual(legal.call_count, scanned)

    def test_internal_population_caches_an_empty_candidate_result(self):
        with patch.object(self.game, "_road_population_candidates", None), \
                patch.object(self.roads, "legal", return_value=False) as legal:
            self.assertEqual(self.game._road_population_pairs(), [])
            scanned = legal.call_count
            self.assertGreater(scanned, 0)
            self.assertEqual(self.game._road_population_pairs(), [])
            self.assertEqual(legal.call_count, scanned)

    @patch.object(Game, "_road_population_pairs", return_value=[TEST_CURVE_PAIR])
    def test_internal_population_schedules_and_admits_the_full_fleet(self, _pairs):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        self.session.point = (5000, 5000)
        player = {"id": "__player__", "kind": "taxi", "x": 5000, "y": 5000,
                  "heading": 0, "speed": 0, "length": 2.61, "width": 1.35, "mass": 1500}
        kinds = ["taxi", "hatchback", "sedan", "van", "bus",
                 "green_minibus", "red_minibus", "motorcycle", "taxi"]
        for index, kind in enumerate(kinds):
            with self.subTest(kind=kind, index=index):
                self.session.transport = TransportSimulation()
                transport = self.session.transport
                self.game._schedule_road_population(self.session, transport)
                birth = transport.snapshot()["pending_birth"]["actor"]
                self.assertEqual(birth["kind"], kind)
                self.assertEqual(birth["id"], f"internal-road-{index + 1}")
                self.assertEqual(birth["length"], TRAFFIC_ARCHETYPE_DIMENSIONS[kind]["length"])
                self.assertEqual(birth["width"], TRAFFIC_ARCHETYPE_DIMENSIONS[kind]["width"])
                edge = self.roads.edges[TEST_CURVE_PAIR[0]]
                bound = math.hypot(max(10, birth["length"]) + birth["length"] / 2,
                                   self.roads.radius(edge))
                self.assertLessEqual(math.dist((birth["x"], birth["y"]), self.roads.nodes[edge.a]), bound)
                transport.step_external_actor(player)
                self.assertEqual(transport.events[0]["outcome"], "admitted")
                self.assertEqual(transport.snapshot()["actors"][0]["kind"], kind)

    def test_internal_population_retries_a_long_vehicle_on_a_compatible_route(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        self.session.id = ""
        self.session.point = (5000, 5000)
        self.session.transport.paused = False
        self.session._population_birth_number = 4
        self.session._population_fleet_index = 4
        short_pair = ("807722995:0:339051676", "807722995:1:339051677")
        with patch.object(self.game, "_road_population_pairs", return_value=[short_pair, TEST_CURVE_PAIR]):
            self.game._schedule_road_population(self.session, self.session.transport)
        birth = self.session.transport.snapshot()["pending_birth"]["actor"]
        self.assertEqual(birth["kind"], "bus")
        self.assertEqual(birth["lane"]["road"]["edge_id"], TEST_CURVE_PAIR[0])
        self.assertEqual(self.session._population_scan_cursor, 2)

    def test_internal_population_rotates_after_an_archetype_exhausts_its_routes(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        self.session.id = ""
        self.session.point = (5000, 5000)
        self.session.transport.paused = False
        self.session._population_fleet_index = 4
        short_pair = ("807722995:0:339051676", "807722995:1:339051677")
        with patch.object(self.game, "_road_population_pairs", return_value=[short_pair]):
            with self.assertLogs("game", level="WARNING"):
                self.game._schedule_road_population(self.session, self.session.transport)
            self.assertIsNone(self.session.transport.pending_birth)
            self.assertEqual(self.session._population_birth_number, 0)
            self.game._schedule_road_population(self.session, self.session.transport)
        birth = self.session.transport.snapshot()["pending_birth"]["actor"]
        self.assertEqual((birth["id"], birth["kind"]), ("internal-road-1", "green_minibus"))
        player = {"id": "__player__", "kind": "taxi", "x": 5000, "y": 5000,
                  "heading": 0, "speed": 0, "length": 2.61, "width": 1.35, "mass": 1500}
        self.session.transport.step_external_actor(player)
        self.assertEqual(self.session.transport.events[0]["outcome"], "admitted")

    def test_internal_population_keeps_archetype_until_its_scan_wraps(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        self.session.id = ""
        self.session.point = (5000, 5000)
        self.session.transport.paused = False
        self.session._population_fleet_index = 4
        short_pair = ("807722995:0:339051676", "807722995:1:339051677")
        with patch.object(self.game, "_road_population_pairs", return_value=[short_pair] * 35 + [TEST_CURVE_PAIR]):
            with self.assertLogs("game", level="WARNING"):
                self.game._schedule_road_population(self.session, self.session.transport)
            self.assertIsNone(self.session.transport.pending_birth)
            self.game._schedule_road_population(self.session, self.session.transport)
        birth = self.session.transport.snapshot()["pending_birth"]["actor"]
        self.assertEqual((birth["id"], birth["kind"]), ("internal-road-1", "bus"))
        self.assertEqual(birth["lane"]["road"]["edge_id"], TEST_CURVE_PAIR[0])

    def test_internal_population_prefers_a_proven_continuation_and_keeps_fallback(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.id = ""
        self.session.paused = self.session.transport.paused = False
        self.session.point = (5000, 5000)
        first = ("101205484:0:1182950283", "101205484:1:332244341")
        successor = ("101205484:1:332244341", "101205484:2:274243083")
        with patch.object(self.game, "_road_population_pairs", return_value=[TEST_CURVE_PAIR, first, successor]):
            self.game._schedule_road_population(self.session, self.session.transport)
            birth = self.session.transport.snapshot()["pending_birth"]["actor"]
            self.assertEqual(birth["lane"]["road"]["edge_id"], first[0])
            lane = birth["lane"]
            birth.update(x=lane["end"][0], y=lane["end"][1],
                         heading=lane["curve"]["headings"][1], speed=0, vx=0, vy=0, curve_progress=1)
            isolated = TransportSimulation([birth])
            self.game._continue_road_population(self.session, isolated)
            self.assertEqual(isolated.actors[birth["id"]]["lane"]["road"]["edge_id"], successor[0])

            self.session.transport = TransportSimulation()
            self.session._population_scan_cursor = 0
            self.session.closed = {self.roads.edges[first[0]].way}
            self.game._schedule_road_population(self.session, self.session.transport)
        fallback = self.session.transport.snapshot()["pending_birth"]["actor"]
        self.assertEqual(fallback["lane"]["road"]["edge_id"], TEST_CURVE_PAIR[0])

    def test_internal_population_reaches_48_on_fixed_real_graph(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.id = "fixed-admission-probe"
        self.session.paused = False
        self.session.transport.paused = False
        player = {"id": "__player__", "kind": "taxi",
                  "x": self.session.point[0], "y": self.session.point[1],
                  "heading": self.session.heading, "speed": 0,
                  "length": 2.61, "width": 1.35, "mass": 1500}
        with patch("game.logger.warning"):
            for _ in range(100):
                self.game._schedule_road_population(self.session, self.session.transport)
                if self.session.transport.pending_birth:
                    self.session.transport.step_external_actor(player)
                    self.assertEqual(self.session.transport.events[0]["outcome"], "admitted")
                if len(self.session.transport.actors) == 48:
                    break
        actors = self.session.transport.snapshot()["actors"]
        self.assertEqual(len(actors), 48)
        self.assertEqual({actor["kind"] for actor in actors}, set(TRAFFIC_ARCHETYPE_DIMENSIONS))
        self.assertEqual(len({actor["id"] for actor in actors}), 48)
        starting_edges = {first for first, _ in self.game._road_population_pairs()}
        continuable = 0
        for actor in actors:
            candidate = {key: value for key, value in actor.items()
                         if key not in {"reserved", "reservation_observer"}}
            continuable += self.game._population_can_continue(self.session, candidate, starting_edges)
        self.assertGreater(continuable, 13)
        self.game._schedule_road_population(self.session, self.session.transport)
        self.assertIsNone(self.session.transport.pending_birth)
        self.assertEqual(self.session.transport.snapshot()["actors"], actors)

    def test_internal_population_prefers_a_clear_route_and_rechecks_at_admission(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        self.session.id = ""
        self.session.point = (5000, 5000)
        first = TEST_CURVE_PAIR
        second = ("102674730:3:13108528151", "102674730:4:745078557")
        x, y = self.roads.nodes[self.roads.edges[first[0]].a]
        self.session.transport = TransportSimulation([{
            "id": "obstacle", "x": x, "y": y, "length": 4, "width": 2, "mass": 1200,
        }])
        with patch.object(self.game, "_road_population_pairs", return_value=[first, second]):
            self.game._schedule_road_population(self.session, self.session.transport)
        pending = self.session.transport.snapshot()["pending_birth"]["actor"]
        self.assertEqual(pending["lane"]["road"]["edge_id"], second[0])
        self.assertEqual(self.session._population_scan_cursor, 2)
        player = {"id": "__player__", "kind": "taxi",
                  "x": pending["x"], "y": pending["y"], "heading": 0, "speed": 0,
                  "length": 2.61, "width": 1.35, "mass": 1500}
        self.session.transport.step_external_actor(player)
        self.assertEqual(self.session.transport.events[0]["outcome"], "safety")
        self.assertNotIn(pending["id"], self.session.transport.actors)

    def test_internal_population_uses_clear_nearer_route_when_distant_route_is_blocked(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        self.session.id = ""
        self.session.point = (900, 737)
        distant = TEST_CURVE_PAIR
        nearer = ("102674730:3:13108528151", "102674730:4:745078557")
        x, y = self.roads.nodes[self.roads.edges[distant[0]].a]
        self.session.transport = TransportSimulation([{
            "id": "obstacle", "x": x, "y": y, "length": 4, "width": 2, "mass": 1200,
        }])
        with patch.object(self.game, "_road_population_pairs", return_value=[distant] * 35 + [nearer]):
            with self.assertLogs("game", level="WARNING"):
                self.game._schedule_road_population(self.session, self.session.transport)
            self.assertIsNone(self.session.transport.pending_birth)
            self.assertEqual(self.session._population_scan_cursor, 32)
            self.game._schedule_road_population(self.session, self.session.transport)
        birth = self.session.transport.snapshot()["pending_birth"]["actor"]
        self.assertEqual(birth["lane"]["road"]["edge_id"], nearer[0])
        self.assertEqual(self.session._population_scan_cursor, 36)

    def test_internal_population_discovers_two_disjoint_graph_routes(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.game._road_population_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        self.session.id = "discovery-session-0"
        self.game.sessions[self.session.id] = self.session
        self.addCleanup(self.game.sessions.pop, self.session.id, None)
        with patch("game.INTERNAL_POPULATION_INTERVAL_TICKS", 3):
            self.cmd("pause", paused=False)
            point, heading = self.session.point, self.session.heading
            payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                       "dt": 1 / 60, "ticks": [{}]}
            acknowledged = self.cmd("move", **payload)
            self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), acknowledged)
            pending = acknowledged["transport"]["pending_birth"]
            self.assertEqual(pending["tick"], acknowledged["input_ack"]["tick_end"] + 1)
            first = pending["actor"]["lane"]
            admitted = self.cmd("move", **payload)
            self.assertEqual(admitted["transport"]["admissions"][0]["outcome"], "admitted")
            self.cmd("move", **payload)
            acknowledged = self.cmd("move", **payload)
            pending = acknowledged["transport"]["pending_birth"]
            self.assertEqual(pending["tick"], acknowledged["input_ack"]["tick_end"] + 1)
            second = pending["actor"]["lane"]
            self.assertNotEqual(first["road"]["edge_id"], second["road"]["edge_id"])
            self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), acknowledged)
            self.cmd("pause", paused=True, preserve_speed=True)
            self.cmd("pause", paused=False)
            admitted = self.cmd("move", **payload)
            self.assertEqual(admitted["transport"]["admissions"][0]["outcome"], "admitted")
            self.assertEqual([body["id"] for body in admitted["transport"]["actors"]],
                             ["internal-road-1", "internal-road-2"])
            self.session._population_next_tick = 100000
            for lane in (first, second):
                pair = lane["road"]["edge_id"], lane["transition"]["edge_id"]
                incoming, outgoing = (self.roads.edges[key] for key in pair)
                self.assertEqual(incoming.b, outgoing.a)
                self.assertTrue(self.roads.legal(incoming, outgoing, (incoming.way,)))
                self.assertIn("curve", lane)
            batch = {**payload, "dt": 18 / 60, "ticks": [{}] * 18}
            result = self.cmd("move", **batch)
            self.assertTrue(all(body["curve_progress"] > 0 for body in result["transport"]["actors"]))
            self.assertTrue(all(body["reserved"] for body in result["transport"]["actors"]))
            self.session.closed = {second["transition"]["way"]}
            closed = self.cmd("move", **batch)
            self.assertEqual([body["id"] for body in closed["transport"]["actors"]],
                             ["internal-road-1", "internal-road-2"])
            self.assertEqual(closed["transport"]["actors"][1]["curve_progress"],
                             result["transport"]["actors"][1]["curve_progress"])
            if first["road"]["way"] not in self.session.closed and first["transition"]["way"] not in self.session.closed:
                self.assertGreater(closed["transport"]["actors"][0]["curve_progress"],
                                   result["transport"]["actors"][0]["curve_progress"])
        self.assertFalse(self.roads.document["transport_simulation"]["enabled"])

    def test_internal_population_tries_another_route_when_selected_way_closes(self):
        baseline = copy.deepcopy(self.session)
        self.session.id = "discovery-session-0"
        baseline.id = self.session.id
        self.game.sessions[self.session.id] = self.session
        self.addCleanup(self.game.sessions.pop, self.session.id, None)
        self.game._synthetic_transport_prototype_enabled = True
        self.game._road_population_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        point, heading = self.session.point, self.session.heading
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 1 / 60, "ticks": [{}]}
        self.cmd("pause", paused=False)
        first = self.cmd("move", **payload)["transport"]["pending_birth"]["actor"]["lane"]
        self.session = baseline
        self.session.closed = {first["road"]["way"]}
        self.game.sessions[self.session.id] = self.session
        self.cmd("pause", paused=False)
        other = self.cmd("move", **payload)["transport"]["pending_birth"]["actor"]["lane"]
        self.assertNotEqual(first["road"]["edge_id"], other["road"]["edge_id"])
        self.assertNotIn(other["road"]["way"], self.session.closed)
        self.assertNotIn(other["transition"]["way"], self.session.closed)
        admitted = self.cmd("move", **payload)
        self.assertEqual(admitted["transport"]["admissions"][0]["outcome"], "admitted")

    def test_internal_population_resumes_bounded_candidate_scan_after_pause(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.game._road_population_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        self.cmd("pause", paused=False)
        point, heading = self.session.point, self.session.heading
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 1 / 60, "ticks": [{}]}
        queue = self.game._queue_road_transport_birth
        attempts = 0

        def deferred(*args):
            nonlocal attempts
            attempts += 1
            if attempts <= 32:
                raise RuleError("candidate unavailable")
            return queue(*args)

        with patch("game.INTERNAL_POPULATION_INTERVAL_TICKS", 1), \
                patch.object(self.game, "_road_population_pairs", return_value=[TEST_CURVE_PAIR] * 35), \
                patch.object(self.game, "_queue_road_transport_birth", side_effect=deferred):
            with self.assertLogs("game", level="WARNING"):
                first = self.cmd("move", **payload)
            self.assertNotIn("pending_birth", first["transport"])
            self.assertEqual(attempts, 32)
            self.assertEqual(self.session._population_scan_cursor, 32)
            paused = self.cmd("pause", paused=True, preserve_speed=True)
            self.assertEqual(paused["transport"]["tick"], first["transport"]["tick"])
            self.assertEqual(self.session._population_scan_cursor, 32)
            self.cmd("pause", paused=False)
            retry = self.cmd("move", **payload)
            self.assertEqual(attempts, 33)
            self.assertEqual(self.session._population_scan_cursor, 33)
            self.assertEqual(retry["transport"]["pending_birth"]["actor"]["id"], "internal-road-1")

    @patch.object(Game, "_road_population_pairs", return_value=[TEST_CURVE_PAIR])
    def test_internal_population_warns_when_birth_is_deferred(self, _pairs):
        self.game._synthetic_transport_prototype_enabled = True
        self.game._road_population_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        self.cmd("pause", paused=False)
        payload = {"x": self.session.point[0], "y": self.session.point[1], "speed": 0,
                   "heading": self.session.heading, "dt": 1 / 60, "ticks": [{}]}
        for error in (RuleError("road closed"), SimulationError("incompatible lane")):
            with self.subTest(error=type(error).__name__):
                self.session._population_next_tick = self.session.transport.tick
                with patch.object(self.game, "_queue_road_transport_birth", side_effect=error) as queue:
                    with self.assertLogs("game", level="WARNING") as logs:
                        result = self.cmd("move", **payload)
                    self.assertEqual(queue.call_count, 1)
                    self.assertEqual(len(logs.records), 1)
                    self.assertIn("102548815:1:275945653", logs.output[0])
                    self.assertIn("102548815:2:10726301482", logs.output[0])
                    self.assertIn(type(error).__name__, logs.output[0])
                    self.assertIn(str(error), logs.output[0])
                    self.assertNotIn("pending_birth", result["transport"])
                    self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), result)
                    self.assertNotIn("pending_birth", self.cmd("move", **payload)["transport"])
                    self.assertEqual(queue.call_count, 1)

    def test_internal_population_does_not_swallow_unexpected_errors(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.game._road_population_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        self.cmd("pause", paused=False)
        payload = {"x": self.session.point[0], "y": self.session.point[1], "speed": 0,
                   "heading": self.session.heading, "dt": 1 / 60, "ticks": [{}]}
        with patch.object(self.game, "_queue_road_transport_birth", side_effect=RuntimeError("unexpected failure")):
            with self.assertRaisesRegex(RuntimeError, "unexpected failure"):
                self.cmd("move", **payload)

    @patch.object(Game, "_road_population_pairs", return_value=[TEST_CURVE_PAIR])
    def test_internal_population_rechecks_player_and_caps_existing_actors(self, _pairs):
        fixture = json.loads((ROOT / "tests/fixtures/transport-real-curve.json").read_text())
        lane = fixture["actor"]["lane"]
        edge = self.roads.edges[lane["road"]["edge_id"]]
        self.game._synthetic_transport_prototype_enabled = True
        self.game._road_population_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        self.cmd("pause", paused=False)
        point, heading = self.session.point, self.session.heading
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 1 / 60, "ticks": [{}]}
        first = self.cmd("move", **payload)
        self.assertIn("pending_birth", first["transport"])
        self.session.point, self.session.edge, self.session.heading = tuple(lane["start"]), edge.id, self.roads.angle(edge)
        self.session.history = (edge.way,)
        payload.update(x=self.session.point[0], y=self.session.point[1], heading=self.session.heading)
        suppressed = self.cmd("move", **payload)
        self.assertEqual(suppressed["transport"]["admissions"], [
            {"type": "admission", "actors": ["internal-road-1"], "outcome": "safety"}])
        self.assertEqual(suppressed["transport"]["actors"], [])
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), suppressed)
        self.assertNotIn("pending_birth", self.cmd("move", **payload)["transport"])

        self.session.transport = TransportSimulation([{
            "id": f"resident-{i:02}", "x": 10000 + i * 20, "y": 10000,
            "length": 4, "width": 2, "mass": 1200,
        } for i in range(72)])
        self.session.transport.tick = self.session.input_tick
        self.session._population_next_tick = self.session.input_tick
        acknowledged = self.cmd("move", **payload)
        self.assertNotIn("pending_birth", acknowledged["transport"])
        before = acknowledged["transport"]["actors"]
        capped = self.cmd("move", **payload)
        self.assertNotIn("pending_birth", capped["transport"])
        self.assertEqual(capped["transport"]["actors"], before)
        self.assertEqual(len(before), 72)

    @patch.object(Game, "_road_population_pairs", return_value=[TEST_CURVE_PAIR])
    def test_internal_population_suppresses_birth_at_48_without_removing_actors(self, pairs):
        fixture = json.loads((ROOT / "tests/fixtures/transport-real-curve.json").read_text())
        lane = fixture["actor"]["lane"]
        for road in self.roads.edges.values():
            point, heading = self.game.midpoint(road), self.roads.angle(road)
            if (road.length >= 20 and math.dist(point, lane["start"]) > 600
                    and self.roads.body_fits(point, heading, road)):
                break
        else:
            self.fail("No suitable remote player position")
        self.session.point, self.session.edge, self.session.heading = point, road.id, heading
        self.session.history = (road.way,)
        self.session.transport = TransportSimulation([{
            "id": f"resident-{i:02}", "x": 10000 + i * 20, "y": 10000,
            "length": 4, "width": 2, "mass": 1200,
        } for i in range(47)])
        self.game._synthetic_transport_prototype_enabled = True
        self.game._road_population_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        self.cmd("pause", paused=False)
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 1 / 60, "ticks": [{}]}
        queued = self.cmd("move", **payload)
        self.assertEqual(len(queued["transport"]["actors"]), 47)
        self.assertEqual(queued["transport"]["pending_birth"]["actor"]["id"], "internal-road-1")
        admitted = self.cmd("move", **payload)
        self.assertEqual(admitted["transport"]["admissions"], [
            {"type": "admission", "actors": ["internal-road-1"], "outcome": "admitted"}])
        ids = {actor["id"] for actor in admitted["transport"]["actors"]}
        self.assertEqual(len(ids), 48)
        self.session._population_next_tick = self.session.input_tick
        pairs.reset_mock()
        capped = self.cmd("move", **payload)
        self.assertNotIn("pending_birth", capped["transport"])
        self.assertEqual({actor["id"] for actor in capped["transport"]["actors"]}, ids)
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), capped)
        pairs.assert_not_called()
        del self.session.transport.actors["resident-00"]
        self.session._population_next_tick = self.session.input_tick
        pairs.return_value = [("102674730:3:13108528151", "102674730:4:745078557")]
        resumed = self.cmd("move", **payload)
        self.assertEqual(resumed["transport"]["pending_birth"]["actor"]["id"], "internal-road-2")

    @patch.object(Game, "_road_population_pairs", return_value=[TEST_CURVE_PAIR])
    def test_internal_population_retries_only_after_tick_interval(self, _pairs):
        fixture = json.loads((ROOT / "tests/fixtures/transport-real-curve.json").read_text())
        lane = fixture["actor"]["lane"]
        edge = self.roads.edges[lane["road"]["edge_id"]]
        self.session.point, self.session.edge, self.session.heading = tuple(lane["start"]), edge.id, self.roads.angle(edge)
        self.session.history = (edge.way,)
        self.game._synthetic_transport_prototype_enabled = True
        self.game._road_population_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        self.cmd("pause", paused=False)
        payload = {"x": self.session.point[0], "y": self.session.point[1], "speed": 0,
                   "heading": self.session.heading, "dt": 1 / 60, "ticks": [{}]}
        with patch("game.INTERNAL_POPULATION_INTERVAL_TICKS", 3):
            with self.assertLogs("game", level="WARNING") as logs:
                first = self.cmd("move", **payload)
            self.assertIn("Current admission clearance is unavailable", logs.output[0])
            self.assertNotIn("pending_birth", first["transport"])
            suppressed = self.cmd("move", **payload)
            self.assertNotIn("pending_birth", suppressed["transport"])
            paused = self.cmd("pause", paused=True, preserve_speed=True)
            self.assertEqual(paused["transport"]["tick"], suppressed["transport"]["tick"])
            self.cmd("pause", paused=False)
            self.assertNotIn("pending_birth", self.cmd("move", **payload)["transport"])
            for road in self.roads.edges.values():
                point, heading = self.game.midpoint(road), self.roads.angle(road)
                if road.length >= 20 and math.dist(point, lane["start"]) > 600 and self.roads.body_fits(point, heading, road):
                    break
            else:
                self.fail("No suitable remote player position")
            self.session.point, self.session.edge, self.session.heading = point, road.id, heading
            self.session.history = (road.way,)
            payload.update(x=point[0], y=point[1], heading=heading)
            retried = self.cmd("move", **payload)
            self.assertEqual(retried["transport"]["pending_birth"]["actor"]["id"], "internal-road-1")
            admitted = self.cmd("move", **payload)
            self.assertEqual(admitted["transport"]["admissions"], [
                {"type": "admission", "actors": ["internal-road-1"], "outcome": "admitted"}])
            self.assertEqual([actor["id"] for actor in admitted["transport"]["actors"]], ["internal-road-1"])

    @patch.object(Game, "_road_population_pairs", return_value=[TEST_CURVE_PAIR])
    def test_internal_population_rechecks_closure_before_admission(self, _pairs):
        fixture = json.loads((ROOT / "tests/fixtures/transport-real-curve.json").read_text())
        way = fixture["actor"]["lane"]["road"]["way"]
        self.game._synthetic_transport_prototype_enabled = True
        self.game._road_population_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.addCleanup(setattr, self.game, "_road_population_prototype_enabled", False)
        self.cmd("pause", paused=False)
        payload = {"x": self.session.point[0], "y": self.session.point[1], "speed": 0,
                   "heading": self.session.heading, "dt": 1 / 60, "ticks": [{}]}
        with patch("game.INTERNAL_POPULATION_INTERVAL_TICKS", 1):
            self.session.closed = {way}
            self.assertNotIn("pending_birth", self.cmd("move", **payload)["transport"])
            self.session.closed = set()
            acknowledged = self.cmd("move", **payload)
            self.assertIn("pending_birth", acknowledged["transport"])
            self.session.closed = {way}
            suppressed = self.cmd("move", **payload)
            self.assertEqual(suppressed["transport"]["admissions"], [
                {"type": "admission", "actors": ["internal-road-1"], "outcome": "closure"}])
            self.assertEqual(suppressed["transport"]["actors"], [])

    def test_internal_transition_rejects_short_real_graph_pair(self):
        fixture = json.loads((ROOT / "tests/fixtures/transport-road-lane.json").read_text())
        actor = {key: value for key, value in fixture["actor"].items() if key != "lane"}
        pairs = (("26379462:5:288991859", "26379462:6:4353561377"),)
        self.cmd("pause", paused=False)
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        for first, second in pairs:
            with self.subTest(first=first, second=second):
                incoming, outgoing = self.roads.edges[first], self.roads.edges[second]
                self.assertEqual(incoming.b, outgoing.a)
                self.assertEqual(self.roads.neighbors[incoming.b], {incoming.a, outgoing.b})
                self.assertTrue(self.roads.legal(incoming, outgoing, (incoming.way,)))
                self.assertEqual(incoming.lanes, outgoing.lanes)
                self.assertEqual(self.roads.radius(incoming), self.roads.radius(outgoing))
                self.assertNotIn(incoming.way, self.game.incident_ways)
                self.assertNotIn(outgoing.way, self.game.incident_ways)
                with self.assertRaisesRegex(RuleError, "too short"):
                    self.game._queue_road_transport_birth(self.session, first, actor, second)
                self.assertIsNone(self.session._synthetic_birth)

    def test_internal_real_curve_admits_scaled_sedan(self):
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        spec = TRAFFIC_ARCHETYPE_DIMENSIONS["sedan"]
        actor = {"id": "sedan", "kind": "sedan", "length": spec["length"],
                 "width": spec["width"], "mass": 1200}
        self.game._queue_road_transport_birth(self.session, TEST_CURVE_PAIR[0], actor, TEST_CURVE_PAIR[1])
        self.assertEqual(self.session._synthetic_birth["kind"], "sedan")
        lane = self.session._synthetic_birth["lane"]
        self.assertIn("curve", lane)
        for road in self.roads.edges.values():
            point, heading = self.game.midpoint(road), self.roads.angle(road)
            if (road.length >= 20 and math.dist(point, lane["start"]) > 600
                    and self.roads.body_fits(point, heading, road)):
                break
        else:
            self.fail("No suitable remote player position")
        self.session.point, self.session.edge, self.session.heading = point, road.id, heading
        self.session.history = (road.way,)
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 1 / 60, "ticks": [{}]}
        pending = self.cmd("move", **payload)
        self.assertEqual(pending["transport"]["pending_birth"]["actor"]["kind"], "sedan")
        admitted = self.cmd("move", **payload)
        self.assertEqual(admitted["transport"]["admissions"][0]["outcome"], "admitted")
        body = admitted["transport"]["actors"][0]
        self.assertEqual((body["length"], body["width"]), (spec["length"], spec["width"]))
        self.assertGreater(body["curve_progress"], 0)
        self.assertFalse(self.roads.document["transport_simulation"]["enabled"])

    def test_internal_real_van_bend_completes_after_pause_and_closure(self):
        fixture = json.loads((ROOT / "tests/fixtures/transport-real-van-bend.json").read_text())
        actor = {key: value for key, value in fixture["actor"].items() if key != "lane"}
        lane = fixture["actor"]["lane"]
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        self.game._queue_road_transport_birth(
            self.session, lane["road"]["edge_id"], actor, lane["transition"]["edge_id"])
        self.assertEqual(self.session._synthetic_birth["lane"], lane)
        for road in self.roads.edges.values():
            point, heading = self.game.midpoint(road), self.roads.angle(road)
            if (road.length >= 20 and math.dist(point, lane["start"]) > 600
                    and self.roads.body_fits(point, heading, road)):
                break
        else:
            self.fail("No suitable remote player position")
        self.session.point, self.session.edge, self.session.heading = point, road.id, heading
        self.session.history = (road.way,)
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 1 / 60, "ticks": [{}]}
        self.cmd("move", **payload)
        admitted = self.cmd("move", **payload)
        self.assertEqual(admitted["transport"]["admissions"][0]["outcome"], "admitted")
        progress = admitted["transport"]["actors"][0]["curve_progress"]
        self.session.closed = {lane["transition"]["way"]}
        closed = self.cmd("move", **payload)
        self.assertEqual(closed["transport"]["actors"][0]["curve_progress"], progress)
        paused = self.cmd("pause", paused=True, preserve_speed=True)
        self.assertEqual(paused["transport"]["actors"][0]["curve_progress"], progress)
        self.session.closed = set()
        self.cmd("pause", paused=False)
        batch = {**payload, "dt": 18 / 60, "ticks": [{}] * 18}
        for _ in range(20):
            moved = self.cmd("move", **batch)
            if moved["transport"]["actors"][0]["curve_progress"] == 1:
                break
        self.assertEqual(moved["transport"]["actors"][0]["curve_progress"], 1)
        self.assertNotIn("reserved", moved["transport"]["actors"][0])
        self.assertFalse(self.roads.document["transport_simulation"]["enabled"])

    def test_internal_scaled_long_vehicles_traverse_real_graph_bends(self):
        routes = (
            ("bus", "102674730:3:13108528151", "102674730:4:745078557", 5),
            ("green_minibus", "807722995:0:339051676", "807722995:1:339051677", 13),
            ("red_minibus", "807722995:0:339051676", "807722995:1:339051677", 13),
            ("van", "1258948341:0:339051674", "859737033:0:11242686003", 17),
        )
        player = {"id": "__player__", "kind": "taxi", "x": 5000, "y": 5000,
                  "heading": 0, "speed": 0, "length": 2.61, "width": 1.35, "mass": 1500}
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        for kind, first, second, minimum_angle in routes:
            with self.subTest(kind=kind):
                spec = TRAFFIC_ARCHETYPE_DIMENSIONS[kind]
                actor = {"id": kind, "kind": kind, "length": spec["length"],
                         "width": spec["width"], "mass": 1500}
                self.game._queue_road_transport_birth(self.session, first, actor, second)
                birth, self.session._synthetic_birth = self.session._synthetic_birth, None
                headings = birth["lane"]["curve"]["headings"]
                self.assertGreater(math.degrees(abs(headings[1] - headings[0])), minimum_angle)
                simulation = TransportSimulation()
                simulation.schedule_external_birth(birth)
                simulation.step_external_actor(player)
                self.assertEqual(simulation.events[0]["outcome"], "admitted")
                for _ in range(450):
                    simulation.step_external_actor(player)
                body = simulation.snapshot()["actors"][0]
                self.assertEqual(body["curve_progress"], 1)
                self.assertNotIn("reserved", body)

    def test_internal_real_curve_admission_replay_closure_and_pause(self):
        fixture = json.loads((ROOT / "tests/fixtures/transport-real-curve.json").read_text())
        actor = {key: value for key, value in fixture["actor"].items() if key != "lane"}
        first, second = "102548815:1:275945653", "102548815:2:10726301482"
        incoming, outgoing = self.roads.edges[first], self.roads.edges[second]
        self.assertEqual(incoming.b, outgoing.a)
        self.assertTrue(self.roads.legal(incoming, outgoing, (incoming.way,)))
        self.assertEqual(self.roads.neighbors[incoming.b], {incoming.a, outgoing.b})
        self.cmd("pause", paused=False)
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.game._queue_road_transport_birth(self.session, first, actor, second)
        self.assertEqual(self.session._synthetic_birth["lane"], fixture["actor"]["lane"])
        for road in self.roads.edges.values():
            if road.length < 20 or road.way == incoming.way:
                continue
            a, b = self.roads.nodes[road.a], self.roads.nodes[road.b]
            point = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            heading = self.roads.angle(road)
            if math.dist(point, fixture["actor"]["lane"]["start"]) > 600 and self.roads.body_fits(point, heading, road):
                break
        else:
            self.fail("No suitable remote player position")
        self.session.point, self.session.edge, self.session.heading = point, road.id, heading
        self.session.history = (road.way,)
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 1 / 60, "ticks": [{"gas": False}]}
        acknowledged = self.cmd("move", **payload)
        self.assertEqual(acknowledged["transport"]["pending_birth"]["actor"]["id"], actor["id"])
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), acknowledged)
        admitted = self.cmd("move", **payload)
        self.assertEqual(admitted["transport"]["admissions"][0]["outcome"], "admitted")
        body = admitted["transport"]["actors"][0]
        self.assertTrue(body["reserved"])
        self.assertGreater(body["curve_progress"], 0)
        self.session.travel_times.start_wait(first, actor["id"], self.session.elapsed)
        self.session._traffic_waits[actor["id"]] = (first, True)
        self.session.closed = {incoming.way}
        closed = self.cmd("move", **payload)
        self.assertEqual(closed["transport"]["actors"][0]["curve_progress"], body["curve_progress"])
        self.assertTrue(closed["transport"]["actors"][0]["reserved"])
        paused = self.cmd("pause", paused=True)
        self.assertEqual(paused["transport"]["actors"][0]["curve_progress"], body["curve_progress"])
        self.assertFalse(self.roads.document["transport_simulation"]["enabled"])
        self.assertEqual(self.session.travel_times._measured, {})
        self.assertEqual(self.session.travel_times._waits, {})
        self.assertEqual(self.session._traffic_waits, {})

    def test_internal_collinear_transition_requires_legal_isolated_graph(self):
        fixture = json.loads((ROOT / "tests/fixtures/transport-road-lane.json").read_text())
        original = self.roads.edges[fixture["actor"]["lane"]["road"]["edge_id"]]
        incoming = replace(original, id="incoming", a="transition-a", b="transition-b", way=900000001,
                           length=60, width=6, lanes="2")
        receiving = replace(incoming, id="receiving", a="transition-b", b="transition-c",
                            way=900000002, length=60)
        actor = {key: value for key, value in fixture["actor"].items() if key != "lane"}
        nodes = {"transition-a": (0, 0), "transition-b": (60, 0), "transition-c": (120, 0)}
        edges = {"incoming": incoming, "receiving": receiving}
        self.cmd("pause", paused=False)
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        with patch.object(self.roads, "nodes", nodes), patch.object(self.roads, "edges", edges), \
                patch.object(self.roads, "neighbors", {"transition-b": {"transition-a", "transition-c"}}):
            with patch.object(self.roads, "legal", return_value=False):
                with self.assertRaisesRegex(RuleError, "not legal"):
                    self.game._queue_road_transport_birth(self.session, "incoming", actor, "receiving")
            with patch.dict(nodes, {"transition-c": (120, 1)}):
                self.game._queue_road_transport_birth(self.session, "incoming", actor, "receiving")
                self.assertIn("curve", self.session._synthetic_birth["lane"])
                self.session._synthetic_birth = None
            with patch.dict(nodes, {"transition-c": (120, 50)}):
                with self.assertRaisesRegex(RuleError, "swept envelope"):
                    self.game._queue_road_transport_birth(self.session, "incoming", actor, "receiving")
            with patch.dict(edges, {"receiving": replace(receiving, width=9)}):
                with self.assertRaisesRegex(RuleError, "not legal"):
                    self.game._queue_road_transport_birth(self.session, "incoming", actor, "receiving")
            with patch.dict(self.roads.neighbors, {"transition-b": {"transition-a", "transition-c", "branch"}}):
                with self.assertRaisesRegex(RuleError, "not legal"):
                    self.game._queue_road_transport_birth(self.session, "incoming", actor, "receiving")
            self.session.closed = {receiving.way}
            with self.assertRaisesRegex(RuleError, "not legal"):
                self.game._queue_road_transport_birth(self.session, "incoming", actor, "receiving")
            self.session.closed = set()
            self.game._queue_road_transport_birth(self.session, "incoming", actor, "receiving")
            lane = self.session._synthetic_birth["lane"]
            self.assertEqual(lane["transition"], {"at": 50, "edge_id": "receiving", "way": receiving.way})
            self.assertEqual(lane["start"], [10, -1.5])
            self.assertEqual(lane["end"], [110, -1.5])
        for road in self.roads.edges.values():
            if road.length < 20:
                continue
            a, b = self.roads.nodes[road.a], self.roads.nodes[road.b]
            point = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            heading = self.roads.angle(road)
            if math.dist(point, lane["start"]) > 600 and self.roads.body_fits(point, heading, road):
                break
        else:
            self.fail("No suitable remote player position")
        self.session.point, self.session.edge, self.session.heading = point, road.id, heading
        self.session.history = (road.way,)
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 1 / 60, "ticks": [{"gas": False}]}
        acknowledged = self.cmd("move", **payload)
        self.assertIn("pending_birth", acknowledged["transport"])
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), acknowledged)
        admitted = self.cmd("move", **payload)
        self.assertEqual(admitted["transport"]["admissions"][0]["outcome"], "admitted")
        self.session.transport.actors[actor["id"]]["x"] = 57
        reserved = self.cmd("move", **payload)
        self.assertTrue(reserved["transport"]["actors"][0]["reserved"])
        self.session.closed = {receiving.way}
        for _ in range(90):
            closed = self.cmd("move", **payload)
        stopped = closed["transport"]["actors"][0]
        self.assertLessEqual(stopped["x"] + actor["length"] / 2, 60 + 1e-8)
        self.assertEqual(stopped["speed"], 0)
        self.assertTrue(stopped["reserved"])
        self.assertEqual(len(closed["transport"]["actors"]), 1)
        self.assertFalse(self.roads.document["transport_simulation"]["enabled"])

    def test_internal_population_rejects_unproven_real_crossing(self):
        pairs = [
            ("30151109:2:5118069114", "30151109:3:332242754"),
            ("783793803:0:412685610", "783793803:1:332242754"),
        ]
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.session.paused = False
        actor = {"id": "junction-test", "kind": "taxi", "length": DRIVING["taxi_length"],
                 "width": DRIVING["taxi_width"], "mass": 1500}
        self.assertEqual(len(self.roads.neighbors["332242754"]), 4)
        for incoming_id, outgoing_id in pairs:
            incoming, outgoing = self.roads.edges[incoming_id], self.roads.edges[outgoing_id]
            self.assertEqual(incoming.b, outgoing.a)
            self.assertTrue(self.roads.legal(incoming, outgoing, (incoming.way,)))
            with self.assertRaisesRegex(RuleError, "not legal and compatible"):
                self.game._queue_road_transport_birth(self.session, incoming_id, actor, outgoing_id)
            self.assertIsNone(self.session._synthetic_birth)
        self.assertFalse(self.roads.document["transport_simulation"]["enabled"])

    def test_internal_road_birth_follows_actual_estimated_graph_edge(self):
        fixture = json.loads((ROOT / "tests/fixtures/transport-road-lane.json").read_text())
        actor = fixture["actor"]
        lane = actor["lane"]
        edge = self.roads.edges[lane["road"]["edge_id"]]
        self.assertTrue(edge.oneway)
        self.assertFalse(edge.wrongway)
        self.assertTrue(edge.width_source.startswith("estimated-osm-lanes-times-3m"))
        with self.assertRaisesRegex(RuleError, "disabled"):
            self.game._queue_road_transport_birth(self.session, edge.id, {
                key: value for key, value in actor.items() if key != "lane"
            })
        for road in self.roads.edges.values():
            if road.length < 20:
                continue
            a, b = self.roads.nodes[road.a], self.roads.nodes[road.b]
            point = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            heading = self.roads.angle(road)
            if math.dist(point, lane["start"]) > 600 and self.roads.body_fits(point, heading, road):
                break
        else:
            self.fail("No suitable remote player position")
        self.session.point, self.session.edge, self.session.heading = point, road.id, heading
        self.session.history = (road.way,)
        self.cmd("pause", paused=False)
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        self.game._queue_road_transport_birth(self.session, edge.id, {
            key: value for key, value in actor.items() if key != "lane"
        })
        estimated = self.session._synthetic_birth["lane"]
        self.assertEqual(estimated["road"], lane["road"])
        for name in ("start", "end"):
            for value, expected in zip(estimated[name], lane[name]):
                self.assertAlmostEqual(value, expected, delta=1e-8)
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 1 / 60, "ticks": [{"gas": False}]}
        acknowledged = self.cmd("move", **payload)
        self.assertTrue(acknowledged["internal_transport"])
        self.assertEqual(acknowledged["transport"]["pending_birth"]["actor"]["lane"]["road"], lane["road"])
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), acknowledged)
        self.cmd("pause", paused=True, preserve_speed=True)
        self.cmd("pause", paused=False)
        admitted = self.cmd("move", **payload)
        self.assertEqual(admitted["transport"]["admissions"][0]["outcome"], "admitted")
        self.assertEqual(admitted["transport"]["actors"][0]["lane"]["road"], lane["road"])
        before = admitted["transport"]["actors"][0]
        self.session.closed = {edge.way}
        stopped = self.cmd("move", **payload)["transport"]["actors"][0]
        self.assertEqual((stopped["x"], stopped["y"]), (before["x"], before["y"]))
        self.assertEqual(stopped["speed"], 0)
        self.assertFalse(self.roads.document["transport_simulation"]["enabled"])

    def test_internal_road_birth_rejects_unsafe_graph_and_rechecks_closure(self):
        fixture = json.loads((ROOT / "tests/fixtures/transport-road-lane.json").read_text())
        edge = self.roads.edges[fixture["actor"]["lane"]["road"]["edge_id"]]
        actor = {key: value for key, value in fixture["actor"].items() if key != "lane"}
        self.cmd("pause", paused=False)
        self.game._synthetic_transport_prototype_enabled = True
        self.addCleanup(setattr, self.game, "_synthetic_transport_prototype_enabled", False)
        for edge_id in ("missing", f"~{edge.id}"):
            with self.subTest(edge_id=edge_id), self.assertRaises(RuleError):
                self.game._queue_road_transport_birth(self.session, edge_id, actor)
        with patch.dict(self.roads.edges, {edge.id: replace(edge, width=2)}):
            with self.assertRaisesRegex(RuleError, "narrow or short"):
                self.game._queue_road_transport_birth(self.session, edge.id, actor)
        with self.assertRaisesRegex(RuleError, "supported archetype"):
            self.game._queue_road_transport_birth(self.session, edge.id, {**actor, "kind": "unknown"})
        duplicate = replace(edge, id="test-overlap", way=123457)
        with patch.dict(self.roads.edges, {duplicate.id: duplicate}):
            with self.assertRaisesRegex(RuleError, "near another road"):
                self.game._queue_road_transport_birth(self.session, edge.id, actor)
        lane = fixture["actor"]["lane"]
        a, b = lane["start"], lane["end"]
        dx, dy = b[0] - a[0], b[1] - a[1]
        distance = math.hypot(dx, dy)
        midpoint = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        cross = replace(edge, id="test-crossing", a="test-cross-a", b="test-cross-b", way=123456)
        nodes = {
            "test-cross-a": (midpoint[0] + 20 * dy / distance, midpoint[1] - 20 * dx / distance),
            "test-cross-b": (midpoint[0] - 20 * dy / distance, midpoint[1] + 20 * dx / distance),
        }
        with patch.dict(self.roads.nodes, nodes), patch.dict(self.roads.edges, {cross.id: cross}):
            with self.assertRaisesRegex(RuleError, "near another road"):
                self.game._queue_road_transport_birth(self.session, edge.id, actor)
        self.game._queue_road_transport_birth(self.session, edge.id, actor)
        point, heading = self.session.point, self.session.heading
        payload = {"x": point[0], "y": point[1], "speed": 0, "heading": heading,
                   "dt": 1 / 60, "ticks": [{"gas": False}]}
        self.cmd("move", **payload)
        self.session.closed = {edge.way}
        result = self.cmd("move", **payload)
        self.assertEqual(result["transport"]["admissions"][0]["outcome"], "closure")
        self.assertEqual(result["transport"]["actors"], [])
        self.session.closed = set()
        self.game._queue_road_transport_birth(self.session, edge.id, actor)
        self.cmd("move", **payload)
        point, heading = tuple(lane["start"]), self.roads.angle(edge)
        self.session.point, self.session.edge, self.session.heading = point, edge.id, heading
        self.session.history = (edge.way,)
        result = self.cmd("move", x=point[0], y=point[1], speed=0, heading=heading,
                          dt=1 / 60, ticks=[{"gas": False}])
        self.assertEqual(result["transport"]["admissions"][0]["outcome"], "safety")
        self.assertEqual(result["transport"]["actors"], [])

    def test_live_movement_batch_limit_matches_checkpoint_and_catchup_bounds(self):
        self.cmd("pause", paused=False)
        with self.assertRaisesRegex(RuleError, "at most 18 ticks"):
            self.cmd(
                "move",
                x=self.session.point[0], y=self.session.point[1],
                speed=0, heading=self.session.heading,
                dt=19 / 60, ticks=[{"gas": False}] * 19,
            )
        self.assertEqual(self.session.input_tick, 0)
        self.assertEqual(self.session.transport.tick, 0)

    def test_tick_inputs_replay_authoritatively_instead_of_trusting_pose_trail(self):
        self.cmd("pause", paused=False)
        x, y = self.session.point
        heading = self.session.heading
        response = self.cmd(
            "move",
            x=x + math.cos(heading),
            y=y + math.sin(heading),
            speed=0,
            heading=heading,
            dt=1 / 60,
            ticks=[{"gas": True}],
            trail=[{"x": x + 1, "y": y, "heading": heading}],
        )
        self.assertAlmostEqual(response["speed"], 7 / 60, delta=0.02)
        self.assertAlmostEqual(math.dist((response["x"], response["y"]), (x, y)), 7 / 3600, delta=0.01)

    def test_move_rejects_mismatched_or_non_boolean_input_ticks_atomically(self):
        self.cmd("pause", paused=False)
        payload = {
            "x": self.session.point[0],
            "y": self.session.point[1],
            "speed": 0,
            "heading": self.session.heading,
            "dt": 2 / 60,
            "ticks": [{"gas": True}],
        }
        with self.assertRaisesRegex(RuleError, "tick count"):
            self.cmd("move", **payload)
        payload["dt"] = 1 / 60
        payload["ticks"] = [{"gas": 1}]
        with self.assertRaisesRegex(RuleError, "invalid controls"):
            self.cmd("move", **payload)
        self.assertEqual(self.session.input_tick, 0)
        self.assertEqual(self.session.elapsed, 0)
        self.assertEqual(self.session.seq, 1)

    def test_move_rejects_invalid_steering_sensitivity(self):
        self.cmd("pause", paused=False)
        with self.assertRaisesRegex(RuleError, "steering sensitivity"):
            self.cmd(
                "move",
                x=self.session.point[0],
                y=self.session.point[1],
                speed=0,
                heading=self.session.heading,
                dt=1 / 60,
                ticks=[{"gas": True}],
                steering_sensitivity=6.1,
            )
        self.assertEqual(self.session.input_tick, 0)

    def test_upgrades_recovery_refuel(self):
        self.cmd("upgrade", kind="efficiency")
        self.assertEqual(self.session.money, 20)
        with self.assertRaises(RuleError):
            self.cmd("upgrade", kind="efficiency")
        self.session.fuel = 0
        self.cmd("recover")
        self.assertEqual(self.session.money, 0)
        self.assertEqual(self.session.fuel, 0)
        with self.assertRaises(RuleError):
            self.cmd("refuel")
        self.session.money = 100
        self.cmd("refuel")
        self.assertEqual(self.session.fuel, 100)
        self.assertEqual(self.session.money, 50)

    def test_recovery_preserves_remaining_fuel(self):
        self.session.fuel = 7
        self.session.drive_state["slip"] = 0.25
        self.cmd("recover")
        self.assertEqual(self.session.fuel, 7)
        self.assertEqual(self.session.drive_state["slip"], 0)

    def test_stacked_choice_queues_exit_without_moving_or_changing_speed(self):
        for edge in self.roads.edges.values():
            options = self.roads.branches(edge, set())
            if self.roads.stacked_choice(edge, set()) and edge.length > 30:
                self.session.point = (
                    self.roads.nodes[edge.b][0] - math.cos(self.roads.angle(edge)) * 12,
                    self.roads.nodes[edge.b][1] - math.sin(self.roads.angle(edge)) * 12,
                )
                self.session.edge, self.session.heading = edge.id, self.roads.angle(edge)
                self.session.history = (edge.way,)
                self.session.speed = 18
                self.session.drive_state["slip"] = 0.25
                old = (self.session.speed, self.session.elapsed, self.session.fuel)
                position = (self.session.point, self.session.heading, self.session.edge, self.session.history)
                self.cmd("select_road", incoming=edge.id, exit=options[0].id)
                self.assertEqual((self.session.speed, self.session.elapsed, self.session.fuel), old)
                self.assertEqual(self.session.selected_exit, options[0].id)
                self.assertEqual(self.session.drive_state["slip"], 0)
                self.assertFalse(self.session.paused)
                chosen = options[0]
                self.assertEqual((self.session.point, self.session.heading, self.session.edge,
                                  self.session.history), position)
                for tick_count in (18, 18, 9):
                    self.cmd(
                        "move", x=self.session.point[0], y=self.session.point[1],
                        heading=self.session.heading, speed=self.session.speed,
                        dt=tick_count / 60, ticks=[{} for _ in range(tick_count)],
                    )
                self.assertIsNone(self.session.selected_exit)
                self.assertEqual(self.session.edge, chosen.id)
                return
        self.fail("No suitable real-data junction found")

    def test_gps_junction_choice_can_select_among_three_or_more_exits(self):
        for edge in self.roads.edges.values():
            options = self.roads.branches(edge, set())
            if len(options) <= 2 or edge.length <= 30:
                continue
            self.session.point = (
                self.roads.nodes[edge.b][0] - math.cos(self.roads.angle(edge)) * 12,
                self.roads.nodes[edge.b][1] - math.sin(self.roads.angle(edge)) * 12,
            )
            self.session.edge, self.session.heading = edge.id, self.roads.angle(edge)
            self.session.history = (edge.way,)
            self.session.paused = True
            self.session.speed = 18
            self.assertTrue(self.game.snapshot(self.session)["junction_choice"])
            self.cmd("select_road", incoming=edge.id, exit=options[0].id)
            self.assertEqual(self.session.selected_exit, options[0].id)
            self.assertEqual(self.session.selected_junction, edge.b)
            self.assertFalse(self.session.paused)
            self.assertEqual(self.session.speed, 18)
            return
        self.fail("No junction with at least three available exits was found")

    def test_selected_exit_cannot_be_bypassed_at_the_junction(self):
        for incoming in self.roads.edges.values():
            options = self.roads.branches(incoming, set())
            alternate_options = [
                option for option in options
                if option.length > 8
                and abs(math.sin(self.roads.angle(option) - self.roads.angle(options[0]))) > 0.7
            ] if options else []
            if (
                len(options) < 2 or incoming.length <= 30
                or not self.roads.junction_choice(incoming, set()) or not alternate_options
            ):
                continue
            self.session.point = (
                self.roads.nodes[incoming.b][0] - math.cos(self.roads.angle(incoming)) * 12,
                self.roads.nodes[incoming.b][1] - math.sin(self.roads.angle(incoming)) * 12,
            )
            self.session.edge, self.session.heading = incoming.id, self.roads.angle(incoming)
            self.session.history = (incoming.way,)
            self.session.paused = True
            chosen, alternate = options[0], alternate_options[0]
            self.cmd("select_road", incoming=incoming.id, exit=chosen.id)
            node = self.roads.nodes[incoming.b]
            length = min(alternate.length * 0.8, 10)
            point = (
                node[0] + (self.roads.nodes[alternate.b][0] - node[0]) * length / alternate.length,
                node[1] + (self.roads.nodes[alternate.b][1] - node[1]) * length / alternate.length,
            )
            with self.assertRaisesRegex(RuleError, "connected road"):
                self.cmd("move", x=point[0], y=point[1], heading=self.roads.angle(alternate),
                         speed=3, dt=1)
            return
        self.fail("No junction with alternate exits was found")

    def test_junction_pause_can_preserve_speed(self):
        self.session.speed = 18
        self.session.drive_state["slip"] = 0.25
        self.cmd("pause", paused=True, preserve_speed=True)
        self.assertTrue(self.session.paused)
        self.assertEqual(self.session.speed, 18)
        self.assertEqual(self.session.drive_state["slip"], 0)

    def test_selected_road_overlap_does_not_reject_a_valid_turn(self):
        from roads import project

        for incoming in self.roads.edges.values():
            options = self.roads.branches(incoming, set())
            long_options = [option for option in options if option.length > 11.5]
            if (
                incoming.length <= 30 or len(options) < 2
                or not self.roads.junction_choice(incoming, set()) or not long_options
            ):
                continue
            chosen = long_options[0]
            self.session.point = (
                self.roads.nodes[incoming.b][0] - math.cos(self.roads.angle(incoming)) * 12,
                self.roads.nodes[incoming.b][1] - math.sin(self.roads.angle(incoming)) * 12,
            )
            self.session.edge, self.session.heading = incoming.id, self.roads.angle(incoming)
            self.session.history = (incoming.way,)
            self.session.paused = True
            self.cmd("select_road", incoming=incoming.id, exit=chosen.id)

            ambiguous_id = "!test-overlap"
            ambiguous = replace(chosen, id=ambiguous_id, way=chosen.way + 1)
            self.roads.edges[ambiguous_id] = ambiguous
            self.roads.outgoing[ambiguous.a].append(ambiguous)
            self.roads.branch_levels[ambiguous_id] = self.roads.branch_levels[chosen.id]
            try:
                start = self.roads.nodes[chosen.a]
                end = self.roads.nodes[chosen.b]
                distance = min(5.7, chosen.length / 2)
                point = (
                    start[0] + (end[0] - start[0]) * distance / chosen.length,
                    start[1] + (end[1] - start[1]) * distance / chosen.length,
                )
                match = self.roads.corridor_match(point, self.roads.angle(chosen), ambiguous)
                self.assertEqual(match.edge.id, ambiguous_id)
                _, selected_distance, _ = project(point, start, end)
                self.assertLessEqual(selected_distance, self.roads.radius(chosen) + 1)
                node = self.roads.nodes[incoming.b]
                self.cmd("move", x=point[0], y=point[1], heading=self.roads.angle(chosen),
                         speed=3, dt=4,
                         trail=[{"x": node[0], "y": node[1], "heading": self.roads.angle(incoming)}])
                self.assertEqual(self.session.point, point)
            finally:
                self.roads.outgoing[ambiguous.a].remove(ambiguous)
                del self.roads.branch_levels[ambiguous_id]
                del self.roads.edges[ambiguous_id]
            return
        self.fail("No suitable selected-junction test case was found")

    def test_reverse_does_not_allow_remote_service_or_recovery_while_moving(self):
        self.cmd("accept")
        self.at_stop(self.session.pickup)
        self.session.speed = -3
        with self.assertRaises(RuleError):
            self.cmd("service")
        self.session.paused = False
        with self.assertRaises(RuleError):
            self.cmd("recover")

    def test_wrongway_and_restricted_turns_warn_without_blocking(self):
        for edge in self.roads.edges.values():
            if edge.oneway and not edge.wrongway and edge.length > 30:
                self.session.edge, self.session.point = edge.id, self.game.midpoint(edge)
                self.session.heading = self.roads.angle(edge)
                self.session.paused = False
                self.session.history = (edge.way,)
                a = self.session.point
                self.cmd("move", x=a[0] - math.cos(self.session.heading),
                         y=a[1] - math.sin(self.session.heading), heading=self.session.heading, speed=-2, dt=0.5)
                self.assertEqual(self.game.snapshot(self.session)["warning"], "wrongway")
                break
        else:
            self.fail("No one-way road found")
        for edge in self.roads.edges.values():
            if edge.wrongway or edge.length < 20:
                continue
            illegal = [e for e in self.roads.branches(edge, set()) if not self.roads.legal(edge, e, (edge.way,))]
            if not illegal:
                continue
            nxt = illegal[0]
            node = self.roads.nodes[edge.b]
            heading = self.roads.angle(edge)
            self.session.edge, self.session.point = edge.id, (node[0] - math.cos(heading), node[1] - math.sin(heading))
            self.session.heading, self.session.history = heading, (edge.way,)
            self.cmd("move", x=node[0], y=node[1], heading=self.roads.angle(nxt), speed=2, dt=0.5)
            self.assertIn(self.game.snapshot(self.session)["warning"], {"restricted", "wrongway"})
            return
        self.fail("No restricted real-road exit found")

    def test_offroad_and_corner_cutting_are_rejected_atomically(self):
        self.cmd("pause", paused=False)
        edge = self.roads.edges[self.session.edge]
        x, y = self.session.point
        heading = self.roads.angle(edge)
        original = (self.session.point, self.session.edge, self.session.fuel)
        with self.assertRaisesRegex(RuleError, "footprint"):
            self.cmd("move", x=x - math.sin(heading) * 15, y=y + math.cos(heading) * 15,
                     heading=heading, speed=10, dt=1)
        self.assertEqual((self.session.point, self.session.edge, self.session.fuel), original)
        with self.assertRaisesRegex(RuleError, "footprint"):
            self.cmd("move", x=x, y=y, heading=heading, speed=0, dt=1,
                     trail=[{"x": x - math.sin(heading) * 12, "y": y + math.cos(heading) * 12, "heading": heading}])
        self.assertEqual((self.session.point, self.session.edge, self.session.fuel), original)

    def test_occupied_closure_allows_driving_out(self):
        edge = self.roads.edges[self.session.edge]
        self.session.closed = {edge.way}
        self.cmd("pause", paused=False)
        a = self.session.point
        heading = self.roads.angle(edge)
        destination = (a[0] + math.cos(heading) * 2, a[1] + math.sin(heading) * 2)
        self.cmd("move", x=destination[0], y=destination[1], speed=2, heading=heading, dt=1)
        self.assertEqual(self.session.point, destination)
        self.cmd("move", x=a[0], y=a[1], speed=-2, heading=heading, dt=1)
        self.assertEqual(self.session.point, a)

    def test_unreachable_job_and_expired_session_are_explicit(self):
        self.cmd("accept")
        target = self.game.stops[self.session.pickup]
        self.session.closed = {self.roads.edges[target.edge].way}
        self.session.route_key = None
        self.assertTrue(self.game.snapshot(self.session)["no_route"])
        self.session.last_seen -= 3601
        with self.assertRaisesRegex(RuleError, "expired"):
            self.cmd("pause", paused=True)


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.state = cls.client.post("/api/sessions").json()

    def test_health_assets_attribution_and_data(self):
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        self.assertIn("OpenStreetMap contributors", self.client.get("/").text)
        self.assertEqual(self.client.get("/api/map").json()["version"], self.state["version"])
        self.assertEqual(self.client.get("/data-license.html").status_code, 200)
        self.assertEqual(self.client.get("/api/source").status_code, 200)
        self.assertTrue(self.client.get("/app.mjs").headers["content-type"].startswith("text/javascript"))

    def test_api_keeps_road_traffic_release_gate_closed(self):
        map_data = self.client.get("/api/map").json()
        self.assertFalse(map_data["transport_simulation"]["enabled"])
        archetypes = map_data["transport_simulation"]["archetypes"]
        self.assertEqual(set(archetypes), {
            "sedan", "hatchback", "taxi", "bus", "green_minibus",
            "red_minibus", "van", "motorcycle",
        })
        for dimensions in archetypes.values():
            self.assertEqual(set(dimensions), {"length", "width", "height"})
            self.assertTrue(all(value > 0 for value in dimensions.values()))
        state = self.client.post("/api/sessions").json()
        self.assertEqual(state["transport"]["actors"], [])
        self.assertNotIn("vehicles", state["transport"])

    def test_strict_payloads_and_expired_session(self):
        url = f"/api/sessions/{self.state['id']}/commands"
        bad = self.client.post(url, json={"seq": 1, "command": {"action": "move", "x": 0, "y": 0, "heading": 0, "dt": 1, "speed": 999}})
        self.assertEqual(bad.status_code, 422)
        missing = self.client.post("/api/sessions/missing/commands", json={"seq": 1, "command": {"action": "accept"}})
        self.assertEqual(missing.status_code, 404)

    def test_api_vehicle_cap_matches_driving_configuration(self):
        state = self.client.post("/api/sessions").json()
        url = f"/api/sessions/{state['id']}/commands"
        command = {"action": "move", "x": state["x"], "y": state["y"],
                   "heading": state["heading"], "dt": 0, "speed": DRIVING["max_speed"]}
        self.assertEqual(self.client.post(url, json={"seq": 1, "command": command}).status_code, 200)
        command["speed"] = DRIVING["max_speed"] + 0.01
        self.assertEqual(self.client.post(url, json={"seq": 2, "command": command}).status_code, 422)
        self.assertEqual(self.client.get("/api/map").json()["driving"]["max_speed"], DRIVING["max_speed"])

    def test_api_acknowledges_tick_inputs_and_rejects_non_boolean_controls(self):
        state = self.client.post("/api/sessions").json()
        url = f"/api/sessions/{state['id']}/commands"
        self.client.post(url, json={"seq": 1, "command": {"action": "pause", "paused": False}})
        move = {
            "action": "move",
            "x": state["x"],
            "y": state["y"],
            "heading": state["heading"],
            "speed": 0,
            "dt": 1 / 60,
            "ticks": [{"gas": True}],
        }
        response = self.client.post(url, json={"seq": 2, "command": move})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["input_ack"], {
            "seq": 2, "tick_start": 0, "tick_end": 1,
        })
        self.assertEqual(self.client.post(url, json={"seq": 2, "command": move}).json(), response.json())

        invalid_state = self.client.post("/api/sessions").json()
        invalid = {**move, "x": invalid_state["x"], "y": invalid_state["y"],
                   "heading": invalid_state["heading"], "ticks": [{"gas": 1}]}
        invalid_url = f"/api/sessions/{invalid_state['id']}/commands"
        self.assertEqual(
            self.client.post(invalid_url, json={"seq": 1, "command": invalid}).status_code,
            422,
        )
        invalid["ticks"] = [{"gas": True}]
        invalid["steering_sensitivity"] = 6.1
        self.assertEqual(
            self.client.post(invalid_url, json={"seq": 1, "command": invalid}).status_code,
            422,
        )

    def test_boundary_rejection_recovers_authoritative_state_and_logs_bounded_diagnostics(self):
        state = self.client.post("/api/sessions").json()
        url = f"/api/sessions/{state['id']}/commands"
        state = self.client.post(url, json={"seq": 1, "command": {"action": "pause", "paused": False}}).json()
        x, y, heading = state["x"], state["y"], state["heading"]
        command = {"action": "move", "x": x - math.sin(heading) * 15,
                   "y": y + math.cos(heading) * 15, "heading": heading, "speed": 10, "dt": 1,
                   "trail": [{"x": x, "y": y, "heading": heading}]}
        api_game.sessions[state["id"]].speed = 5
        with self.assertLogs("app", level="WARNING") as logs:
            response = self.client.post(url, json={"seq": 2, "command": command})
        self.assertEqual(response.status_code, 409)
        body = response.json()
        self.assertEqual(body["code"], "movement_boundary")
        restored = body["state"]
        for key in ["x", "y", "heading", "edge", "fuel", "elapsed", "seq"]:
            self.assertEqual(restored[key], state[key], key)
        self.assertEqual(restored["speed"], 0)
        self.assertFalse(restored["paused"])
        diagnostic = body["diagnostic"]
        self.assertEqual(diagnostic["trail"], command["trail"])
        self.assertEqual(diagnostic["confirmed"]["edge"], state["edge"])
        self.assertIn("rejected_sample", diagnostic)
        self.assertIn("movement_boundary", logs.output[0])
        self.assertEqual(len(logs.output), 1)
        with self.assertNoLogs("app", level="WARNING"):
            self.assertEqual(self.client.post(url, json={"seq": 2, "command": command}).status_code, 409)
        self.assertEqual(api_game.sessions[state["id"]].boundary_logs_suppressed, 1)
        api_game.sessions[state["id"]].last_boundary_log -= 5
        with self.assertLogs("app", level="WARNING") as logs:
            self.assertEqual(self.client.post(url, json={"seq": 2, "command": command}).status_code, 409)
        self.assertIn('"suppressed_since_last_log": 1', logs.output[0])
        command.update(x=x, y=y, speed=0, dt=0, trail=[])
        accepted = self.client.post(url, json={"seq": 2, "command": command})
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json()["seq"], 2)


if __name__ == "__main__":
    unittest.main()
