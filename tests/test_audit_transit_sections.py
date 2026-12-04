import hashlib
import json
import unittest

from tools.audit_transit_sections import build_eligibility
from tools.match_transit_roads import MatchDataError


ORIGIN = [22.314, 114.1695]


def fixture():
    route = {
        "mode": "bus",
        "route_id": 1,
        "direction": 1,
        "path": [[0.0, 0.0], [40.0, 0.0]],
        "district_sections": [{"start_m": 5.0, "end_m": 35.0}],
        "portals": [
            {"kind": "entry", "distance_m": 5.0},
            {"kind": "exit", "distance_m": 35.0},
        ],
        "stops": [
            {"stop_id": "first", "stop_sequence": 1, "distance_m": 5.0,
             "in_district": True},
            {"stop_id": "middle", "stop_sequence": 2, "distance_m": 20.0,
             "in_district": True},
            {"stop_id": "last", "stop_sequence": 3, "distance_m": 35.0,
             "in_district": True},
        ],
    }
    package = {
        "schema_version": 1,
        "origin": ORIGIN,
        "route_scope": {
            "kind": "explicit",
            "selected_routes": [{"mode": "bus", "route_id": 1, "direction": 1}],
        },
        "routes": [route],
    }
    package["version"] = hashlib.sha256(
        json.dumps(package, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    matched = {
        "key": ["bus", 1, 1],
        "matched_runs": [
            {"start_m": 0.0, "end_m": 40.0,
             "edge_ids": ["edge-a", "edge-b"]},
        ],
        "matched_stops": [
            {"stop_id": "first", "stop_sequence": 1, "distance_m": 5.0,
             "status": "matched_to_graph", "edge_id": "edge-a"},
            {"stop_id": "middle", "stop_sequence": 2, "distance_m": 20.0,
             "status": "matched_to_graph", "edge_id": "edge-a"},
            {"stop_id": "last", "stop_sequence": 3, "distance_m": 35.0,
             "status": "matched_to_graph", "edge_id": "edge-b"},
        ],
        "unresolved_stops": [],
        "matched_portals": [
            {"kind": "entry", "distance_m": 5.0,
             "status": "matched_to_graph", "edge_id": "edge-a"},
            {"kind": "exit", "distance_m": 35.0,
             "status": "matched_to_graph", "edge_id": "edge-b"},
        ],
        "unresolved_portals": [],
        "line_sample_reasons": {},
    }
    audit = {
        "kind": "offline_transit_road_graph_match_audit",
        "status": "internal_only_not_bus_legality_or_live_traffic",
        "route_package_version": package["version"],
        "district_map_version": "fixture-map",
        "origin": ORIGIN,
        "graph_limitations": {
            "conditional_restriction_notes": 0,
            "unsupported_turn_restrictions": 0,
        },
        "routes": [matched],
    }
    district = {"version": "fixture-map", "origin": ORIGIN}
    return package, audit, district, matched


def rehash(package):
    package.pop("version", None)
    package["version"] = hashlib.sha256(
        json.dumps(package, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


class TransitSectionAuditTests(unittest.TestCase):
    def test_requires_full_run_stops_and_both_boundary_portals(self):
        package, audit, district, _ = fixture()

        report = build_eligibility(package, audit, district)
        section = report["routes"][0]

        self.assertTrue(section["complete_sampled_evidence"])
        self.assertEqual(section["matched_run_index"], 0)
        self.assertEqual([item["matched"] for item in section["required_stop_matches"]],
                         [True, True, True])
        self.assertEqual([item["matched"] for item in section["required_portals"]],
                         [True, True])
        self.assertFalse(section["usable_for_live_buses"])
        self.assertIn("bus_specific_access_not_certified", section["live_bus_blockers"])
        self.assertFalse(report["coverage_method"]["endpoint_extrapolation"])
        self.assertIn(
            "unique directed-edge projections",
            report["coverage_method"]["exact_section_boundary_projections"],
        )

    def test_separate_runs_do_not_cover_a_section_as_one_contiguous_match(self):
        package, audit, district, matched = fixture()
        matched["matched_runs"] = [
            {"start_m": 0.0, "end_m": 19.0, "edge_ids": ["edge-a"]},
            {"start_m": 21.0, "end_m": 40.0, "edge_ids": ["edge-b"]},
        ]

        section = build_eligibility(package, audit, district)["routes"][0]

        self.assertFalse(section["complete_sampled_evidence"])
        self.assertIn("no_connected_run_proves_exact_section_range",
                      section["graph_match_blockers"])

    def test_missing_stop_portal_and_unlocated_restriction_fail_closed(self):
        package, audit, district, matched = fixture()
        matched["matched_stops"] = matched["matched_stops"][:-1]
        matched["unresolved_stops"] = [{
            "stop_id": "last", "stop_sequence": 3, "distance_m": 35.0,
            "status": "unresolved", "reason": "restricted_access_unresolved",
        }]
        matched["unresolved_portals"] = [{
            "kind": "exit", "distance_m": 35.0,
            "status": "unresolved", "reason": "restricted_access_unresolved",
        }]
        matched["matched_portals"] = matched["matched_portals"][:1]
        matched["line_sample_reasons"] = {"restricted_access_unresolved": 1}

        section = build_eligibility(package, audit, district)["routes"][0]

        self.assertFalse(section["complete_sampled_evidence"])
        self.assertIn("unmatched_stop:3", section["graph_match_blockers"])
        self.assertIn("unmatched_portal:exit", section["graph_match_blockers"])
        self.assertIn("route_has_unlocated_restricted_access_gap",
                      section["graph_match_blockers"])

    def test_audit_and_package_versions_must_match(self):
        package, audit, district, _ = fixture()
        audit["route_package_version"] = "stale"

        with self.assertRaisesRegex(MatchDataError, "package hash does not match"):
            build_eligibility(package, audit, district)

    def test_global_conditional_turn_uncertainty_blocks_live_bus_use(self):
        package, audit, district, _ = fixture()
        audit["graph_limitations"]["conditional_restriction_notes"] = 1

        section = build_eligibility(package, audit, district)["routes"][0]

        self.assertTrue(section["complete_sampled_evidence"])
        self.assertFalse(section["usable_for_live_buses"])
        self.assertIn("conditional_turn_restrictions_unresolved",
                      section["live_bus_blockers"])

    def test_exact_boundary_extension_proves_graph_coverage_without_extrapolation(self):
        package, audit, district, matched = fixture()
        matched["matched_runs"] = [
            {"start_m": 7.5, "end_m": 40.0,
             "edge_ids": ["edge-a", "edge-b"]},
        ]
        matched["exact_boundary_extensions"] = [{
            "kind": "entry",
            "distance_m": 5.0,
            "run_index": 0,
            "edge_id": "edge-a",
            "status": "connected",
            "sample_count": 1,
        }]

        section = build_eligibility(package, audit, district)["routes"][0]

        self.assertFalse(section["sampled_run_brackets_section"])
        self.assertFalse(section["complete_sampled_evidence"])
        self.assertTrue(section["complete_graph_evidence"])
        self.assertEqual(section["exact_boundary_extensions"][0]["kind"], "entry")
        self.assertFalse(section["usable_for_live_buses"])

    def test_boundary_extension_with_wrong_run_does_not_cover_section(self):
        package, audit, district, matched = fixture()
        matched["matched_runs"] = [
            {"start_m": 7.5, "end_m": 40.0, "edge_ids": ["edge-a", "edge-b"]},
        ]
        matched["exact_boundary_extensions"] = [{
            "kind": "entry", "distance_m": 5.0, "run_index": 1,
            "edge_id": "edge-a", "status": "connected",
        }]

        section = build_eligibility(package, audit, district)["routes"][0]

        self.assertFalse(section["complete_graph_evidence"])
        self.assertIn("no_connected_run_proves_exact_section_range",
                      section["graph_match_blockers"])

    def test_exact_endpoint_proof_remains_visible_when_other_coverage_is_missing(self):
        package, audit, district, matched = fixture()
        matched["matched_runs"] = [
            {"start_m": 7.5, "end_m": 25.0, "edge_ids": ["edge-a", "edge-b"]},
        ]
        matched["exact_boundary_extensions"] = [{
            "kind": "entry", "distance_m": 5.0, "run_index": 0,
            "edge_id": "edge-a", "status": "connected",
        }]

        section = build_eligibility(package, audit, district)["routes"][0]

        self.assertFalse(section["complete_graph_evidence"])
        self.assertEqual(len(section["exact_boundary_extensions"]), 1)
        self.assertEqual(section["extensions_used_to_cover_section"], [])

    def test_conditional_restriction_still_blocks_exact_boundary_evidence_for_live_use(self):
        package, audit, district, matched = fixture()
        matched["matched_runs"] = [
            {"start_m": 7.5, "end_m": 40.0, "edge_ids": ["edge-a", "edge-b"]},
        ]
        matched["exact_boundary_extensions"] = [{
            "kind": "entry", "distance_m": 5.0, "run_index": 0,
            "edge_id": "edge-a", "status": "connected",
        }]
        audit["graph_limitations"]["conditional_restriction_notes"] = 1

        section = build_eligibility(package, audit, district)["routes"][0]

        self.assertTrue(section["complete_graph_evidence"])
        self.assertFalse(section["usable_for_live_buses"])
        self.assertIn("conditional_turn_restrictions_unresolved",
                      section["live_bus_blockers"])

    def test_route_endpoint_does_not_require_a_fabricated_boundary_portal(self):
        package, audit, district, matched = fixture()
        package["routes"][0]["district_sections"][0]["start_m"] = 0.0
        package["routes"][0]["portals"] = [
            {"kind": "exit", "distance_m": 35.0},
        ]
        matched["matched_portals"] = [
            {"kind": "exit", "distance_m": 35.0,
             "status": "matched_to_graph", "edge_id": "edge-b"},
        ]
        rehash(package)
        audit["route_package_version"] = package["version"]

        section = build_eligibility(package, audit, district)["routes"][0]

        self.assertTrue(section["complete_sampled_evidence"])
        self.assertFalse(section["required_portals"][0]["required"])
        self.assertEqual(section["required_portals"][0]["reason"],
                         "route_endpoint_has_no_boundary_portal")

    def test_multiple_excursions_assign_only_chainage_local_stops_to_each_section(self):
        package, audit, district, matched = fixture()
        route = package["routes"][0]
        route["path"] = [[0.0, 0.0], [100.0, 0.0]]
        route["district_sections"] = [
            {"start_m": 0.0, "end_m": 30.0},
            {"start_m": 70.0, "end_m": 100.0},
        ]
        route["portals"] = [
            {"kind": "exit", "distance_m": 30.0},
            {"kind": "entry", "distance_m": 70.0},
        ]
        route["stops"] = [
            {"stop_id": "first", "stop_sequence": 1, "distance_m": 15.0,
             "in_district": True},
            {"stop_id": "last", "stop_sequence": 2, "distance_m": 85.0,
             "in_district": True},
        ]
        rehash(package)
        audit["route_package_version"] = package["version"]
        matched["matched_runs"] = [
            {"start_m": 0.0, "end_m": 30.0, "edge_ids": ["edge-a"]},
            {"start_m": 70.0, "end_m": 100.0, "edge_ids": ["edge-b"]},
        ]
        matched["matched_stops"] = [
            {"stop_id": "first", "stop_sequence": 1, "distance_m": 15.0,
             "status": "matched_to_graph", "edge_id": "edge-a"},
            {"stop_id": "last", "stop_sequence": 2, "distance_m": 85.0,
             "status": "matched_to_graph", "edge_id": "edge-b"},
        ]
        matched["matched_portals"] = [
            {"kind": "exit", "distance_m": 30.0,
             "status": "matched_to_graph", "edge_id": "edge-a"},
            {"kind": "entry", "distance_m": 70.0,
             "status": "matched_to_graph", "edge_id": "edge-b"},
        ]

        report = build_eligibility(package, audit, district)

        self.assertEqual(
            [section["required_stop_matches"][0]["stop_id"] for section in report["routes"]],
            ["first", "last"],
        )
        self.assertTrue(all(section["complete_sampled_evidence"]
                            for section in report["routes"]))


if __name__ == "__main__":
    unittest.main()
