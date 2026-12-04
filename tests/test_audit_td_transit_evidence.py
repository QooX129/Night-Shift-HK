import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from tools.audit_td_transit_evidence import (
    EvidenceError, _hash, _nearest_graph_edges, audit,
)
from tools.prepare_route_package import project
from tools.match_transit_roads import RoadIndex, _path_pose, _route_chainages
from shapely.geometry import LineString, Point, box


ROOT = Path(__file__).resolve().parents[1]


def _inputs():
    package_bytes = (ROOT / "data/route-package-validated-routes.json").read_bytes()
    district_bytes = (ROOT / "data/district.json").read_bytes()
    snapshot_bytes = (ROOT / "data/transit-td-road-evidence.json").read_bytes()
    return (
        json.loads(package_bytes),
        json.loads(district_bytes),
        json.loads(snapshot_bytes),
        snapshot_bytes,
    )


def _rehash_snapshot(snapshot):
    for layer in snapshot["layers"].values():
        layer["features_sha256"] = _hash(layer["features"])
    for relation in snapshot["osm_relations"]:
        relation["elements_sha256"] = _hash(relation["elements"])
    snapshot.pop("version", None)
    snapshot["version"] = _hash(snapshot)


class TdTransitEvidenceTests(unittest.TestCase):
    def test_official_lines_cover_section_directionally_but_stop_does_not_match(self):
        package, district, snapshot, snapshot_bytes = _inputs()

        report = audit(package, district, snapshot, snapshot_bytes)
        alignment = report["official_centerline_alignment"]

        self.assertEqual(alignment["status"], "directed_connected_sampled_alignment")
        self.assertEqual(
            [item["route_id"] for item in alignment["sequence"]],
            [105856, 105882, 105840, 105759],
        )
        self.assertEqual(len(alignment["connected_transitions"]), 3)
        self.assertTrue(all(
            item["endpoint_gap_m"] == 0
            for item in alignment["connected_transitions"]
        ))
        self.assertLessEqual(alignment["maximum_sample_spacing_m"], 1.0)
        self.assertLess(alignment["maximum_offset_m"], 0.1)
        self.assertFalse(alignment["continuous_coverage_proven"])
        self.assertEqual(report["relevant_stop"]["stop_id"], 20012427)
        self.assertAlmostEqual(
            report["relevant_stop"]["td_centerline_distance_m"], 19.359, places=3,
        )
        self.assertFalse(report["relevant_stop"]["within_match_bound"])
        self.assertFalse(report["live_eligibility"]["usable_for_live_buses"])

    def test_graph_boundary_diagnostics_preserve_entry_and_stop_gaps(self):
        package, district, snapshot, snapshot_bytes = _inputs()

        report = audit(package, district, snapshot, snapshot_bytes)
        geometry = report["game_graph_boundary_geometry"]
        entry = geometry["entry"][0]
        endpoint = geometry["endpoint"][0]
        stop = geometry["stop"][0]
        self.assertEqual(geometry["district_content_sha256"], _hash(district))
        self.assertEqual(entry["edge_id"], "150771640:1:6370140834")
        self.assertLess(entry["unclamped_fraction"], 0)
        self.assertFalse(entry["projection_on_segment"])
        self.assertEqual(endpoint["edge_id"], "1299968893:4:12041470180")
        self.assertTrue(endpoint["projection_on_segment"])
        self.assertAlmostEqual(endpoint["distance_m"], 0.634, places=3)
        self.assertEqual(stop["edge_id"], endpoint["edge_id"])
        self.assertAlmostEqual(stop["distance_m"], 19.952, places=3)
        self.assertFalse(report["live_eligibility"]["usable_for_live_buses"])

    def test_graph_boundary_diagnostics_keep_ties_and_do_not_extend_edges(self):
        district = {
            "nodes": {"a": [0, 0], "b": [10, 0], "c": [0, 2], "d": [10, 2]},
            "edges": [
                {"id": "lower", "a": "a", "b": "b"},
                {"id": "upper", "a": "c", "b": "d"},
            ],
        }

        edges = _nearest_graph_edges(district, Point(-1, 1))

        self.assertEqual([edge["edge_id"] for edge in edges], ["lower", "upper"])
        self.assertTrue(all(not edge["projection_on_segment"] for edge in edges))
        self.assertTrue(all(edge["unclamped_fraction"] == -0.1 for edge in edges))
        self.assertTrue(all(edge["distance_m"] == 1.414 for edge in edges))

    def test_retained_osm_has_missing_boundary_crossing_segment(self):
        package, district, _, _ = _inputs()
        source = json.loads((ROOT / "data/source.osm.json").read_bytes())
        way = next(item for item in source["elements"]
                   if item["type"] == "way" and item["id"] == 150771640)
        self.assertEqual(way["nodes"][:2], [1161864045, 6370140834])
        self.assertEqual(way["tags"]["oneway"], "yes")
        nodes = {item["id"]: item for item in source["elements"]
                 if item["type"] == "node" and item["id"] in way["nodes"][:2]}
        segment = LineString([
            project([nodes[node]["lon"], nodes[node]["lat"]], package["origin"], {})
            for node in way["nodes"][:2]
        ])
        route = next(route for route in package["routes"]
                     if (route["mode"], route["route_id"], route["direction"])
                     == ("gmb", 2004762, 2))
        entry = LineString(route["path"]).interpolate(route["district_sections"][1]["start_m"])

        self.assertAlmostEqual(entry.distance(segment), 0.135, places=3)
        self.assertAlmostEqual(segment.intersection(box(*district["bounds"])).length,
                               3.443, places=3)
        self.assertFalse(any(edge["b"] == "6370140834" for edge in district["edges"]))

        clipped = segment.intersection(box(*district["bounds"]))
        start = clipped.coords[0]
        edge = SimpleNamespace(id="candidate", a="boundary", b="6370140834",
                               wrongway=False, restricted=False)
        edges = {item["id"]: SimpleNamespace(**item, wrongway=False)
                 for item in district["edges"]}
        edges[edge.id] = edge
        graph = SimpleNamespace(edges=edges, bounds=district["bounds"],
                                nodes={**district["nodes"], "boundary": start})
        point, tangent = _path_pose(route["path"], _route_chainages(route["path"]),
                                    route["district_sections"][1]["start_m"])
        candidates, reason = RoadIndex(graph).candidates(point, tangent)
        self.assertEqual(candidates, [])
        self.assertEqual(reason, "beyond_directed_edge_endpoint")

    def test_gmb_length_conditions_are_scoped_to_plbs_only(self):
        package, district, snapshot, snapshot_bytes = _inputs()

        report = audit(package, district, snapshot, snapshot_bytes)
        evidence = report["gmb_length_condition_evaluation"]

        self.assertEqual(evidence["maximum_overall_length_m"], 7.5)
        self.assertTrue(evidence["length_conditions_inapplicable_to_gmb"])
        self.assertFalse(evidence["length_conditions_inapplicable_to_standard_buses"])
        self.assertEqual(
            {item["threshold_m"] for item in
             evidence["conditional_restrictions"]["conditions"]},
            {8.0},
        )
        self.assertEqual(
            [item["nearest_td_turn_id"] for item in evidence["td_turn_records"]],
            [140202, 3894],
        )
        self.assertEqual(
            evidence["td_turn_records"][0]["identity_status"],
            "nearby_but_edge_names_do_not_match",
        )
        self.assertEqual(
            evidence["td_turn_records"][1]["identity_status"],
            "approximate_location_only_not_proven",
        )

    def test_missing_directionally_valid_centerline_fails_closed(self):
        package, district, snapshot, snapshot_bytes = _inputs()
        snapshot = copy.deepcopy(snapshot)
        line = next(
            feature for feature in snapshot["layers"]["centerlines"]["features"]
            if feature["attributes"]["OBJECTID"] == 31178
        )
        line["attributes"]["TRAVEL_DIRECTION"] = 2
        _rehash_snapshot(snapshot)

        with self.assertRaisesRegex(EvidenceError, "centerline match is ambiguous|centerline misses"):
            audit(package, district, snapshot)

    def test_changed_source_data_without_new_snapshot_hash_fails(self):
        package, district, snapshot, snapshot_bytes = _inputs()
        snapshot = copy.deepcopy(snapshot)
        snapshot["layers"]["centerlines"]["features"][0]["attributes"]["ROUTE_ID"] = 1

        with self.assertRaisesRegex(EvidenceError, "feature hash does not match"):
            audit(package, district, snapshot, snapshot_bytes)

    def test_lower_turn_threshold_is_not_cleared_for_gmb(self):
        package, district, snapshot, snapshot_bytes = _inputs()
        snapshot = copy.deepcopy(snapshot)
        relation = next(
            item for item in snapshot["osm_relations"]
            if item["relation_id"] == 1446625
        )
        record = next(
            item for item in relation["elements"]
            if item["type"] == "relation" and item["id"] == 1446625
        )
        record["tags"]["restriction:conditional"] = "no_left_turn @ length > 7"
        _rehash_snapshot(snapshot)

        report = audit(package, district, snapshot)

        self.assertFalse(
            report["gmb_length_condition_evaluation"]
            ["length_conditions_inapplicable_to_gmb"]
        )
        self.assertIn(
            "maximum reaches a restriction threshold",
            report["gmb_length_condition_evaluation"]
            ["conditional_restrictions"]["reason"],
        )


if __name__ == "__main__":
    unittest.main()
