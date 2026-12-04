import hashlib
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.match_transit_roads import MatchDataError, RoadIndex, match_package


ORIGIN = [22.314, 114.1695]


def edge(edge_id, a, b, way, *, wrongway=False, restricted=False):
    return SimpleNamespace(
        id=edge_id, a=a, b=b, way=way, wrongway=wrongway, restricted=restricted,
    )


class Graph:
    def __init__(self, nodes, edges, *, forbidden_turns=()):
        self.nodes = nodes
        self.edges = {item.id: item for item in edges}
        self.bounds = [-100, -100, 100, 100]
        self.document = {
            "origin": ORIGIN,
            "unsupported_restrictions": [],
            "conditional_notes": [],
        }
        self.forbidden_turns = set(forbidden_turns)

    @staticmethod
    def history(previous, way):
        return previous if previous and previous[-1] == way else (*previous, way)[-4:]

    @staticmethod
    def route_history(history):
        return history

    def legal(self, incoming, outgoing, history):
        return (
            incoming.b == outgoing.a
            and not outgoing.wrongway
            and (incoming.id, outgoing.id) not in self.forbidden_turns
        )


def package(path, stops, portals=()):
    route = {
        "mode": "bus",
        "route_id": 1,
        "direction": 1,
        "path": path,
        "district_sections": [{"start_m": 0.0, "end_m": 40.0}],
        "portals": [
            {"kind": kind, "distance_m": distance} for kind, distance in portals
        ],
        "stops": [
            {"stop_id": stop_id, "stop_sequence": sequence,
             "distance_m": distance, "point": point}
            for sequence, (stop_id, distance, point) in enumerate(stops, 1)
        ],
    }
    result = {
        "schema_version": 1,
        "origin": ORIGIN,
        "route_scope": {
            "kind": "explicit",
            "selected_routes": [{"mode": "bus", "route_id": 1, "direction": 1}],
        },
        "routes": [route],
    }
    result["version"] = hashlib.sha256(
        json.dumps(result, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return result


def straight_route():
    return package(
        [[0.0, 0.0], [40.0, 0.0]],
        [("middle", 5.0, [5.0, 0.0]), ("terminal", 35.0, [35.0, 0.0])],
        [("entry", 25.0)],
    )


def section_boundary_route():
    result = straight_route()
    route = result["routes"][0]
    route["district_sections"] = [{"start_m": 5.0, "end_m": 35.0}]
    route["portals"] = [
        {"kind": "entry", "distance_m": 5.0},
        {"kind": "exit", "distance_m": 35.0},
    ]
    result.pop("version")
    result["version"] = hashlib.sha256(
        json.dumps(result, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return result


def straight_graph(*, forbidden_turns=()):
    return Graph(
        {"a": [-10.0, 0.0], "b": [10.0, 0.0],
         "c": [30.0, 0.0], "d": [50.0, 0.0]},
        [edge("east-1", "a", "b", 10), edge("east-2", "b", "c", 11),
         edge("east-3", "c", "d", 12)],
        forbidden_turns=forbidden_turns,
    )


class MatchTransitRoadsTests(unittest.TestCase):
    def test_maps_only_a_connected_directional_path_and_reports_points(self):
        result = match_package(
            straight_route(), straight_graph(), district_version="fixture-map")
        route = result["routes"][0]

        self.assertEqual(len(route["matched_runs"]), 1)
        self.assertEqual(route["matched_runs"][0]["edge_ids"],
                         ["east-1", "east-2", "east-3"])
        self.assertEqual(len(route["matched_stops"]), 2)
        self.assertEqual(len(route["matched_portals"]), 1)
        self.assertEqual(result["summary"]["unresolved_stops"], 0)
        self.assertEqual(result["summary"]["in_graph_envelope_path_length_m"], 40.0)
        self.assertEqual(result["summary"]["matched_in_graph_envelope_path_length_m"], 35.0)
        self.assertEqual(result["status"], "internal_only_not_bus_legality_or_live_traffic")

    def test_wrong_direction_does_not_create_reverse_road(self):
        reversed_package = package(
            [[40.0, 0.0], [0.0, 0.0]],
            [("middle", 20.0, [20.0, 0.0])],
        )
        graph = Graph(
            {"a": [0.0, 0.0], "b": [40.0, 0.0]},
            [edge("east", "a", "b", 10)],
        )

        result = match_package(reversed_package, graph, district_version="fixture-map")
        route = result["routes"][0]

        self.assertEqual(route["matched_runs"], [])
        self.assertEqual(route["unresolved_stops"][0]["reason"], "direction_mismatch")
        self.assertGreater(route["line_sample_reasons"]["direction_mismatch"], 0)

    def test_disconnected_nearby_roads_are_not_joined(self):
        graph = Graph(
            {"a": [-10.0, 0.0], "b": [10.0, 0.0],
             "c": [30.0, 0.0], "d": [50.0, 0.0]},
            [edge("left", "a", "b", 10), edge("right", "c", "d", 11)],
        )

        result = match_package(straight_route(), graph, district_version="fixture-map")
        route = result["routes"][0]

        self.assertEqual(route["matched_runs"], [])
        self.assertGreater(
            route["line_sample_reasons"].get("beyond_directed_edge_endpoint", 0), 0)
        self.assertEqual(route["unresolved_portals"][0]["reason"],
                         "beyond_directed_edge_endpoint")

    def test_reports_route_distance_beyond_graph_extent(self):
        graph = Graph(
            {"a": [-10.0, 0.0], "b": [10.0, 0.0]},
            [edge("inside", "a", "b", 10)],
        )
        graph.bounds = [-10.0, -10.0, 10.0, 10.0]

        result = match_package(straight_route(), graph, district_version="fixture-map")

        self.assertEqual(result["routes"][0]["outside_graph_length_m"], 30.0)
        self.assertEqual(result["summary"]["outside_graph_path_length_m"], 30.0)

    def test_parallel_roads_within_ambiguity_margin_are_unresolved(self):
        graph = Graph(
            {"a": [-10.0, 0.0], "b": [50.0, 0.0],
             "c": [-10.0, 1.0], "d": [50.0, 1.0]},
            [edge("lower", "a", "b", 10), edge("upper", "c", "d", 11)],
        )

        result = match_package(straight_route(), graph, district_version="fixture-map")
        route = result["routes"][0]

        self.assertEqual(route["matched_runs"], [])
        self.assertGreater(route["line_sample_reasons"]["ambiguous_directional_match"], 0)
        self.assertEqual(route["unresolved_stops"][0]["reason"],
                         "ambiguous_directional_match")

    def test_route_context_path_limit_fails_closed(self):
        graph = Graph(
            {"a": [-10.0, 0.0], "b": [50.0, 0.0],
             "c": [-10.0, 1.0], "d": [50.0, 1.0]},
            [edge("lower", "a", "b", 10), edge("upper", "c", "d", 11)],
        )
        with patch("tools.match_transit_roads.MAX_CONTEXT_PATHS", 1):
            result = match_package(
                straight_route(), graph, district_version="fixture-map")

        self.assertEqual(result["routes"][0]["matched_runs"], [])
        self.assertGreater(
            result["routes"][0]["line_sample_reasons"]["route_context_path_limit"], 0)

    def test_endpoint_extrapolation_cannot_extend_a_directed_edge(self):
        graph = Graph(
            {"a": [-10.0, 0.0], "joint": [0.0, 0.0], "b": [10.0, 0.0]},
            [edge("before", "a", "joint", 10), edge("after", "joint", "b", 11)],
        )
        index = RoadIndex(graph)

        after, failure = index.candidates((1.0, 0.0), (1.0, 0.0))
        before, before_failure = index.candidates((-1.0, 0.0), (1.0, 0.0))

        self.assertIsNone(failure)
        self.assertIsNone(before_failure)
        self.assertEqual([item.edge.id for item in after], ["after"])
        self.assertEqual([item.edge.id for item in before], ["before"])

    def test_exact_boundary_projection_extends_only_a_connected_same_edge_run(self):
        graph = Graph(
            {"a": [5.0, 0.0], "b": [50.0, 0.0]},
            [edge("east", "a", "b", 10)],
        )

        report = match_package(
            section_boundary_route(), graph, district_version="fixture-map")
        route = report["routes"][0]
        extension = route["exact_boundary_extensions"][0]

        self.assertAlmostEqual(route["matched_runs"][0]["start_m"], 7.5)
        self.assertEqual(extension["status"], "connected")
        self.assertEqual(extension["kind"], "entry")
        self.assertEqual(extension["edge_id"], "east")
        self.assertEqual(extension["sample_count"], 1)
        self.assertEqual(report["summary"]["exact_boundary_extensions"], 1)

    def test_ambiguous_boundary_projection_does_not_extend_a_run(self):
        graph = Graph(
            {"a": [5.0, 0.0], "b": [50.0, 0.0],
             "c": [3.0, 1.0], "d": [10.0, 3.8]},
            [edge("main", "a", "b", 10), edge("nearby", "c", "d", 11)],
        )

        report = match_package(
            section_boundary_route(), graph, district_version="fixture-map")
        extension = report["routes"][0]["exact_boundary_extensions"][0]

        self.assertEqual(extension["status"], "unresolved")
        self.assertEqual(extension["reason"], "ambiguous_boundary_projection")

    def test_wrongway_and_restricted_boundary_candidates_do_not_extend_runs(self):
        for flags, reason in (
                ({"wrongway": True}, "wrong_way_only"),
                ({"restricted": True}, "restricted_access_unresolved")):
            with self.subTest(reason=reason):
                graph = Graph(
                    {"main-a": [5.0, 12.1], "main-b": [50.0, 8.5],
                     "blocked-a": [5.0, 0.0], "blocked-b": [6.0, 0.0]},
                    [edge("main", "main-a", "main-b", 10),
                     edge("blocked", "blocked-a", "blocked-b", 11, **flags)],
                )

                report = match_package(
                    section_boundary_route(), graph, district_version="fixture-map")
                extension = report["routes"][0]["exact_boundary_extensions"][0]

                self.assertEqual(extension["status"], "unresolved")
                self.assertEqual(extension["reason"], reason)

    def test_conditional_turn_context_is_not_assumed_at_boundary(self):
        graph = Graph(
            {"before-a": [4.0, 0.0], "joint": [5.0, 0.0],
             "after-a": [7.5, 0.0], "after-b": [50.0, 0.0]},
            [edge("before", "before-a", "joint", 10),
             edge("after", "after-a", "after-b", 11)],
        )
        graph.document["conditional_notes"] = ["unmapped conditional restriction"]

        report = match_package(
            section_boundary_route(), graph, district_version="fixture-map")
        extension = report["routes"][0]["exact_boundary_extensions"][0]

        self.assertEqual(extension["status"], "unresolved")
        self.assertEqual(extension["reason"], "conditional_turn_context_unresolved")

    def test_full_route_context_resolves_edge_assignment_at_shared_joint(self):
        route = package([[0.0, 0.0], [30.0, 0.0]], [])
        graph = Graph(
            {"a": [-10.0, 0.0], "joint": [12.5, 0.0], "b": [40.0, 0.0]},
            [edge("before", "a", "joint", 10), edge("after", "joint", "b", 11)],
        )

        result = match_package(route, graph, district_version="fixture-map")
        matched = result["routes"][0]

        self.assertEqual(len(matched["matched_runs"]), 1)
        self.assertEqual(matched["matched_runs"][0]["edge_ids"], ["before", "after"])
        self.assertGreater(
            matched["line_sample_reasons"]["ambiguity_resolved_by_route_context"], 0)

    def test_ordered_unique_stop_positions_disambiguate_parallel_corridors(self):
        route = package(
            [[0.0, 1.5], [40.0, 1.5]],
            [("first", 5.0, [5.0, 3.0]), ("last", 35.0, [35.0, 3.0])],
        )
        graph = Graph(
            {"lower-a": [-10.0, 0.0], "lower-b": [50.0, 0.0],
             "upper-a": [-10.0, 3.0], "upper-b": [50.0, 3.0]},
            [edge("lower", "lower-a", "lower-b", 10),
             edge("upper", "upper-a", "upper-b", 11)],
        )

        result = match_package(route, graph, district_version="fixture-map")
        matched = result["routes"][0]

        self.assertEqual(len(matched["matched_runs"]), 1)
        self.assertEqual(matched["matched_runs"][0]["edge_ids"], ["upper"])
        self.assertEqual([stop["edge_id"] for stop in matched["matched_stops"]],
                         ["upper", "upper"])
        self.assertGreater(
            matched["line_sample_reasons"]["ambiguity_resolved_by_stop_order"], 0)

    def test_out_of_order_stops_do_not_anchor_ambiguous_corridors(self):
        route = package(
            [[0.0, 1.5], [40.0, 1.5]],
            [("later", 35.0, [35.0, 3.0]), ("earlier", 5.0, [5.0, 3.0])],
        )
        graph = Graph(
            {"lower-a": [-10.0, 0.0], "lower-b": [50.0, 0.0],
             "upper-a": [-10.0, 3.0], "upper-b": [50.0, 3.0]},
            [edge("lower", "lower-a", "lower-b", 10),
             edge("upper", "upper-a", "upper-b", 11)],
        )

        result = match_package(route, graph, district_version="fixture-map")

        self.assertEqual(result["routes"][0]["matched_runs"], [])
        self.assertGreater(
            result["routes"][0]["line_sample_reasons"]["ambiguous_directional_match"], 0)

    def test_encoded_turn_restriction_splits_match_instead_of_bridging_it(self):
        result = match_package(
            straight_route(),
            straight_graph(forbidden_turns={("east-1", "east-2")}),
            district_version="fixture-map",
        )
        route = result["routes"][0]

        self.assertGreater(route["line_sample_reasons"]["disconnected_or_illegal_transition"], 0)
        self.assertTrue(all(
            not ({"east-1", "east-2"} <= set(run["edge_ids"]))
            for run in route["matched_runs"]
        ))

    def test_package_hash_mismatch_fails_before_matching(self):
        data = straight_route()
        data["routes"][0]["path"][1][0] = 39.0
        with self.assertRaisesRegex(MatchDataError, "version hash mismatch"):
            match_package(data, straight_graph(), district_version="fixture-map")

    def test_explicit_scope_must_match_route_records(self):
        data = straight_route()
        data["route_scope"]["selected_routes"][0]["route_id"] = 2
        data["version"] = hashlib.sha256(
            json.dumps(
                {key: value for key, value in data.items() if key != "version"},
                sort_keys=True, ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()

        with self.assertRaisesRegex(MatchDataError, "scope does not match"):
            match_package(data, straight_graph(), district_version="fixture-map")


if __name__ == "__main__":
    unittest.main()
