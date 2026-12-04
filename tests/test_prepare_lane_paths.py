import math
import unittest

from tools.prepare_lanes import prepare
from tools.prepare_lane_paths import (
    DataGap, _shared_archetype_envelopes, prepare_lane_paths,
)
from transport_simulation import TRAFFIC_ARCHETYPE_DIMENSIONS


def fixture(turns=True, signal=True, width=6):
    source = {"elements": [
        {"type": "node", "id": 2,
         "tags": {"highway": "traffic_signals"} if signal else {}},
        {"type": "way", "id": 100, "nodes": [1, 2],
         "tags": {"highway": "primary", "oneway": "yes", "lanes": "1",
                  **({"turn:lanes:forward": "left"} if turns else {})}},
        {"type": "way", "id": 200, "nodes": [2, 3],
         "tags": {"highway": "primary", "oneway": "yes", "lanes": "1"}},
        {"type": "way", "id": 300, "nodes": [2, 4],
         "tags": {"highway": "primary", "oneway": "yes", "lanes": "1"}},
    ]}
    district = {
        "nodes": {"1": [-20, 0], "2": [0, 0], "3": [0, -20], "4": [20, 0]},
        "edges": [
            {"id": "100:0:1", "way": 100, "a": "1", "b": "2", "layer": "0"},
            {"id": "200:0:2", "way": 200, "a": "2", "b": "3", "layer": "0"},
            {"id": "300:0:2", "way": 300, "a": "2", "b": "4", "layer": "0"},
        ],
    }
    widths = {
        "lane_width_estimate_m": 3,
        "values": {
            "100:1:2": {"width": width, "source": "estimated-fixture-width"},
            "200:2:3": {"width": width, "source": "estimated-fixture-width"},
            "300:2:4": {"width": width, "source": "estimated-fixture-width"},
        },
    }
    return source, district, widths, prepare(source, district)


def quarter_turn():
    return [[-10 + 10 * math.cos(angle), -10 + 10 * math.sin(angle)]
            for angle in [math.pi / 2 - i * math.pi / 16 for i in range(9)]]


class PrepareLanePathsTests(unittest.TestCase):
    def test_directed_paths_and_turns_keep_inferred_and_mapped_provenance(self):
        source, district, widths, package = fixture()
        result = prepare_lane_paths(package, district, widths, source=source)
        incoming = next(lane for lane in result["lanes"] if lane["edge"] == "100:0:1")
        self.assertEqual(incoming["geometry"], [[-20.0, 0.0], [0.0, 0.0]])
        self.assertEqual(incoming["provenance"]["lane_count"], "mapped:lanes")
        self.assertEqual(incoming["provenance"]["lane_center"],
                         "inferred:offset-from-road-centerline")
        self.assertEqual(incoming["provenance"]["turn_indications"],
                         "mapped:turn:lanes:forward")
        self.assertEqual(result["signals"]["status"], "mapped_locations_available")
        self.assertEqual(result["signals"]["locations"][0]["node"], "2")
        self.assertEqual(len(result["connections"]), 1)
        connection = result["connections"][0]
        self.assertEqual(connection["turn"], "left")
        self.assertGreater(len(connection["geometry"]), 2)
        self.assertEqual(connection["provenance"]["geometry"],
                         "inferred:cubic-bezier-from-directed-lane-centrelines")
        self.assertEqual(connection["geometry_validation"]["status"],
                         "within_connected_road_corridor")
        self.assertEqual(connection["vehicle_clearance"], {})

    def test_missing_turn_and_signal_data_are_reported_without_invention(self):
        source, district, widths, package = fixture(turns=False, signal=False)
        result = prepare_lane_paths(package, district, widths, source=source)
        incoming = next(lane for lane in result["lanes"] if lane["edge"] == "100:0:1")
        self.assertEqual(incoming["provenance"]["turn_indications"],
                         "inferred:no-mapped-turn-lane-data")
        self.assertEqual(result["connections"][0]["provenance"]["turn_permission"],
                         "inferred:node-connectivity")
        self.assertEqual(result["signals"]["status"],
                         "no_mapped_signals_in_source_extract")
        self.assertEqual(result["signals"]["locations"], [])
        self.assertIsNotNone(result["connections"][0]["geometry"])
        self.assertTrue(result["connections"][0]["provenance"]["geometry"].startswith(
            "inferred:"))

    def test_lane_order_and_turn_restrictions_control_connections(self):
        source, district, widths, _ = fixture()
        way = next(item for item in source["elements"]
                   if item.get("type") == "way" and item["id"] == 100)
        way["tags"]["lanes"] = "2"
        way["tags"]["turn:lanes:forward"] = "left|through"
        package = prepare(source, district)
        result = prepare_lane_paths(package, district, widths, source=source)
        incoming = [lane for lane in result["lanes"] if lane["edge"] == "100:0:1"]
        self.assertEqual([lane["geometry"][0][1] for lane in incoming], [-1.5, 1.5])
        self.assertEqual([lane["turns"] for lane in incoming], [["left"], ["through"]])
        self.assertEqual(len(result["connections"]), 2)

        package["restrictions"] = [{
            "id": 9, "tags": {"restriction": "no_left_turn"},
            "members": [
                {"type": "way", "ref": 100, "role": "from"},
                {"type": "node", "ref": 2, "role": "via"},
                {"type": "way", "ref": 200, "role": "to"},
            ],
        }]
        restricted = prepare_lane_paths(package, district, widths, source=source)
        self.assertFalse(any(connection["turn"] == "left"
                             for connection in restricted["connections"]))

    def test_unmarked_and_merge_lanes_do_not_create_junction_turn_permissions(self):
        source, district, widths, _ = fixture(width=12)
        tags = next(item["tags"] for item in source["elements"]
                    if item.get("type") == "way" and item["id"] == 100)
        tags["lanes"] = "4"
        tags["turn:lanes:forward"] = "none||merge_to_left|through"
        envelope = {"car": {"length_m": 4.8, "width_m": 1.8, "clearance_m": 0.2,
                            "provenance": "test"}}
        result = prepare_lane_paths(prepare(source, district), district, widths,
                                    envelope, source)
        connections = [c for c in result["connections"]
                       if c["from_lane"].startswith("100:0:1#")]
        self.assertEqual([(c["from_lane"], c["turn"]) for c in connections],
                         [("100:0:1#lane:3", "through")])
        self.assertEqual(connections[0]["provenance"]["turn_permission"],
                         "mapped:turn-lane-indication")
        self.assertIn(connections[0]["vehicle_clearance"]["car"]["status"],
                      {"fits", "does_not_fit", "not_proven_to_fit"})
        gaps = [d["lane"] for d in result["diagnostics"]
                if d["code"] == "turn_indications_unresolved"]
        self.assertEqual(gaps, ["100:0:1#lane:0", "100:0:1#lane:1",
                                "100:0:1#lane:2"])
        tags["turn:lanes:forward"] = "none||merge_to_right|through"
        district["nodes"]["3"] = [0, 20]
        result = prepare_lane_paths(prepare(source, district), district, widths,
                                    envelope, source)
        self.assertFalse(any(c["from_lane"] == "100:0:1#lane:2"
                             for c in result["connections"]))

    def test_opposing_paths_use_their_own_directional_lane_side(self):
        source = {"elements": [{
            "type": "way", "id": 101, "nodes": [1, 2],
            "tags": {"highway": "primary", "lanes": "2",
                     "lanes:forward": "1", "lanes:backward": "1"},
        }]}
        district = {
            "nodes": {"1": [-10, 0], "2": [10, 0]},
            "edges": [
                {"id": "101:0:1", "way": 101, "a": "1", "b": "2"},
                {"id": "101:0:2", "way": 101, "a": "2", "b": "1"},
            ],
        }
        widths = {"values": {
            "101:1:2": {"width": 6, "source": "fixture"},
            "101:2:1": {"width": 6, "source": "fixture"},
        }}
        result = prepare_lane_paths(prepare(source, district), district, widths)
        paths = {lane["way_direction"]: lane["geometry"] for lane in result["lanes"]}
        self.assertEqual(paths["forward"][0][1], -1.5)
        self.assertEqual(paths["backward"][0][1], 1.5)

    def test_conditional_restriction_is_not_treated_as_unconditional_permission(self):
        source, district, widths, package = fixture()
        package["restrictions"] = [{
            "id": 10, "tags": {"type": "restriction",
                               "restriction:conditional": "no_left_turn @ (Mo-Fr)"},
            "members": [
                {"type": "way", "ref": 100, "role": "from"},
                {"type": "node", "ref": 2, "role": "via"},
                {"type": "way", "ref": 200, "role": "to"},
            ],
        }]
        result = prepare_lane_paths(package, district, widths, source=source)
        self.assertFalse(any(connection["turn"] == "left"
                             for connection in result["connections"]))
        self.assertTrue(any(gap["code"] == "conditional_turn_restriction_unresolved"
                            for gap in result["diagnostics"]))

    def test_inferred_and_supplied_turns_check_vehicle_sweep_with_provenance(self):
        source, district, widths, package = fixture(width=8)
        envelopes = {
            "car": {"length_m": 4.8, "width_m": 1.8, "clearance_m": 0.2,
                    "provenance": "shared test envelope"},
            "bus": {"length_m": 10, "width_m": 2.5, "clearance_m": 0.2,
                    "provenance": "shared test envelope"},
        }
        inferred = prepare_lane_paths(package, district, widths, envelopes, source)
        inferred_connection = inferred["connections"][0]
        self.assertEqual(inferred_connection["provenance"]["geometry"],
                         "inferred:cubic-bezier-from-directed-lane-centrelines")
        self.assertEqual(inferred_connection["vehicle_clearance"]["car"]["status"], "fits")
        self.assertEqual(inferred_connection["vehicle_clearance"]["bus"]["status"],
                         "does_not_fit")
        self.assertLess(inferred_connection["vehicle_clearance"]["bus"]
                        ["minimum_sampled_margin_m"], 0)
        self.assertEqual(inferred_connection["vehicle_clearance"]["car"]["evidence"],
                         "estimate; not-survey-verified")
        self.assertEqual(inferred_connection["vehicle_clearance"]["bus"]
                         ["envelope_provenance"], "shared test envelope")

        incoming = "100:0:1#lane:0"
        outgoing = "200:0:2#lane:0"
        approved = [{
            "from_lane": incoming, "to_lane": outgoing, "via": "2",
            "geometry": quarter_turn(), "provenance": "test-supplied turn path",
        }]
        result = prepare_lane_paths(package, district, widths, envelopes, source, approved)
        clearance = result["connections"][0]["vehicle_clearance"]
        self.assertEqual(clearance["car"]["status"], "not_proven_to_fit")
        self.assertGreaterEqual(clearance["car"]["minimum_sampled_margin_m"], 0)
        self.assertLess(clearance["car"]["conservative_margin_lower_bound_m"], 0)
        self.assertEqual(clearance["bus"]["status"], "not_proven_to_fit")
        self.assertGreater(clearance["car"]["rotational_sweep_bound_m"], 0)
        self.assertTrue(next(lane for lane in result["lanes"] if lane["edge"] == "100:0:1")
                         ["corridor_clearance"]["bus"])
        self.assertEqual(result["connections"][0]["provenance"]["geometry"],
                         "test-supplied turn path")

    def test_long_bus_right_angle_turn_includes_rotation_between_headings(self):
        source, district, widths, package = fixture(width=10)
        envelopes = {"bus": {"length_m": 8, "width_m": 2.5, "clearance_m": 0.2,
                             "provenance": "adversarial test envelope"}}
        approved = [{
            "from_lane": "100:0:1#lane:0", "to_lane": "200:0:2#lane:0",
            "via": "2", "geometry": [[-10, 0], [0, 0], [0, -10]],
            "provenance": "sparse right-angle test path",
        }]
        result = prepare_lane_paths(package, district, widths, envelopes, source, approved)
        connection = result["connections"][0]
        self.assertEqual(connection["geometry_validation"]["status"],
                         "within_connected_road_corridor")
        self.assertEqual(connection["vehicle_clearance"]["bus"]["status"],
                         "not_proven_to_fit")
        self.assertGreaterEqual(connection["vehicle_clearance"]["bus"]
                                ["minimum_sampled_margin_m"], 0)
        self.assertLess(connection["vehicle_clearance"]["bus"]
                        ["conservative_margin_lower_bound_m"], 0)
        self.assertGreater(connection["vehicle_clearance"]["bus"]
                           ["rotational_sweep_bound_m"], 3)

    def test_turn_geometry_outside_corridors_is_rejected_with_diagnostic(self):
        source, district, widths, package = fixture(width=6)
        approved = [{
            "from_lane": "100:0:1#lane:0", "to_lane": "200:0:2#lane:0",
            "via": "2", "geometry": [[-10, 0], [-10, -10], [0, -10]],
            "provenance": "out-of-corridor test path",
        }]
        result = prepare_lane_paths(package, district, widths, source=source,
                                    turn_geometries=approved)
        connection = result["connections"][0]
        self.assertIsNone(connection["geometry"])
        self.assertEqual(connection["geometry_validation"]["status"],
                         "outside_connected_road_corridor")
        self.assertEqual(connection["provenance"]["geometry"],
                         "not-usable:outside-connected-road-corridor")
        self.assertEqual(connection["provenance"]["geometry_candidate"],
                         "out-of-corridor test path")
        self.assertTrue(any(gap["code"] == "turn_geometry_outside_connected_corridor"
                            for gap in result["diagnostics"]))

    def test_ambiguous_reverse_turn_is_reported_without_invented_geometry(self):
        source, district, widths, _ = fixture()
        incoming_way = next(item for item in source["elements"]
                            if item.get("type") == "way" and item["id"] == 100)
        incoming_way["tags"]["turn:lanes:forward"] = "reverse"
        district["nodes"]["3"] = [-20, 0]
        package = prepare(source, district)
        result = prepare_lane_paths(package, district, widths, source=source)
        reverse = next(connection for connection in result["connections"]
                       if connection["turn"] == "reverse")
        self.assertIsNone(reverse["geometry"])
        self.assertEqual(reverse["provenance"]["geometry"],
                         "not-inferred:ambiguous-reverse-turn")
        self.assertTrue(any(gap["code"] == "turn_geometry_inference_ambiguous"
                            and gap["from_lane"] == reverse["from_lane"]
                            for gap in result["diagnostics"]))

    def test_turn_geometry_is_not_inferred_across_road_layers(self):
        source, district, widths, package = fixture()
        district["edges"][1]["layer"] = "1"
        result = prepare_lane_paths(package, district, widths, source=source)
        connection = result["connections"][0]
        self.assertIsNone(connection["geometry"])
        self.assertEqual(connection["provenance"]["geometry"],
                         "not-inferred:layer-mismatch")
        self.assertTrue(any(gap["code"] == "turn_geometry_layer_mismatch"
                            for gap in result["diagnostics"]))

    def test_short_adjacent_edges_report_unavailable_inferred_geometry(self):
        source, district, widths, package = fixture()
        district["nodes"]["1"] = [-0.1, 0]
        result = prepare_lane_paths(package, district, widths, source=source)
        self.assertIsNone(result["connections"][0]["geometry"])
        self.assertTrue(any(
            gap["code"] == "turn_geometry_inference_ambiguous"
            and gap["detail"] == "adjacent lane segments are too short to infer a connector"
            for gap in result["diagnostics"]))

    def test_missing_lane_width_and_invalid_shared_envelopes_are_explicit(self):
        source, district, widths, package = fixture()
        source["elements"][1]["tags"].pop("lanes")
        package = prepare(source, district)
        result = prepare_lane_paths(package, district, widths, source=source)
        self.assertFalse(any(lane["edge"] == "100:0:1" for lane in result["lanes"]))
        self.assertTrue(any(gap["code"] == "lane_or_geometry_data_gap"
                            and gap["edge"] == "100:0:1" for gap in result["diagnostics"]))
        with self.assertRaisesRegex(DataGap, "invalid bus length"):
            prepare_lane_paths(package, district, widths,
                               {"bus": {"length_m": float("nan"), "width_m": 2.5,
                                        "clearance_m": 0.2}})

    def test_shared_archetype_audit_uses_estimates_and_reports_counts(self):
        source, district, widths, package = fixture()
        envelopes = _shared_archetype_envelopes()
        result = prepare_lane_paths(package, district, widths, envelopes, source)
        repeated = prepare_lane_paths(package, district, widths, envelopes, source)

        self.assertEqual(set(envelopes), set(TRAFFIC_ARCHETYPE_DIMENSIONS))
        for name, dimensions in TRAFFIC_ARCHETYPE_DIMENSIONS.items():
            with self.subTest(archetype=name):
                self.assertEqual(envelopes[name]["length_m"], dimensions["length"])
                self.assertEqual(envelopes[name]["width_m"], dimensions["width"])
                self.assertEqual(envelopes[name]["clearance_m"], 0)
                self.assertIn("estimated", envelopes[name]["provenance"])
                self.assertIn("not collider-validated", envelopes[name]["provenance"])
        audit = result["vehicle_clearance_audit"]
        self.assertEqual(audit, repeated["vehicle_clearance_audit"])
        self.assertEqual(audit["evidence"],
                         "estimate; not-survey-verified; not-safety-certified")
        self.assertIn("0.5m sampled rectangular sweeps", audit["method"])
        for counts in audit["vehicles"].values():
            self.assertEqual(sum(counts["lane_corridors"].values()), 3)
            self.assertEqual(sum(counts["turn_connections"].values()), 1)

    def test_approved_turn_geometry_must_include_provenance_and_points(self):
        source, district, widths, package = fixture()
        with self.assertRaisesRegex(DataGap, "requires lane ids"):
            prepare_lane_paths(package, district, widths, turn_geometries=[{}])


if __name__ == "__main__":
    unittest.main()
