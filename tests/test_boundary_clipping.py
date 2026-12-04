import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from roads import RoadMap
from walking_network import WalkingNetwork
from tools.boundary_geometry import boundary_clip, source_content_hash
from tools.prepare_lanes import DataGap, prepare
from tools.prepare_elevation import road_node_heights, validated_seed_grid
from tools.prepare_map import LAT, LON, SCALE_X, SCALE_Y, add_boundary_segments, build as build_map, xy
from tools.prepare_pilot import URL, validated_pilot_seed, verify_pilot_crossing, verify_pilot_source
from tools.prepare_road_widths import boundary_junction_evidence, prepare as prepare_widths
from tools.prepare_building_models import Source, build as build_models


ROOT = Path(__file__).resolve().parents[1]


def fixture():
    coordinates = {1: (-5, 5), 2: (5, 5), 3: (10, 5),
                   4: (5, 7), 5: (10, 7), 6: (25, 7),
                   7: (-5, 5), 8: (5, 5), 9: (10, 5)}
    elements = [
        {"type": "node", "id": node, "lon": LON + x / SCALE_X,
         "lat": LAT - y / SCALE_Y}
        for node, (x, y) in coordinates.items()
    ]
    for way, nodes, direction in ((10, [1, 2, 3], "yes"),
                                  (20, [4, 5, 6], "-1"),
                                  (30, [7, 8, 9], "no")):
        elements.append({"type": "way", "id": way, "nodes": nodes,
                         "tags": {"highway": "unclassified", "oneway": direction}})
    edges = [
        {"id": "10:1:2", "way": 10, "a": "2", "b": "3", "oneway": True},
        {"id": "20:0:5", "way": 20, "a": "5", "b": "4", "oneway": True},
        {"id": "30:1:8", "way": 30, "a": "8", "b": "9", "oneway": False},
        {"id": "30:1:9", "way": 30, "a": "9", "b": "8", "oneway": False},
    ]
    for edge in edges:
        edge.update(kind="unclassified", lanes=None, length=5,
                    layer="1", bridge="yes", tunnel="no")
    points = {str(item["id"]): xy(item["lat"], item["lon"])
              for item in elements if item["type"] == "node"}
    nodes = {key: points[key] for key in ("2", "3", "4", "5", "8", "9")}
    source = {"elements": elements}
    return source, points, {
        "version": "fixture", "origin": [LAT, LON], "bounds": [0, 0, 20, 10],
        "nodes": nodes, "edges": edges, "source_content_sha256": source_content_hash(source),
    }


class BoundaryClippingTests(unittest.TestCase):
    def test_clips_direction_and_distinct_junctions_with_verified_provenance(self):
        source, points, district = fixture()
        original = copy.deepcopy(district)
        district["boundary_nodes"] = add_boundary_segments(
            source["elements"], points, district["nodes"], district["edges"], district["bounds"])
        self.assertEqual(len(district["boundary_nodes"]), 3)
        self.assertEqual(district["edges"][:len(original["edges"])], original["edges"])
        self.assertEqual(district["nodes"]["boundary-10-0"], [0, 5])
        self.assertEqual(district["nodes"]["boundary-30-0"], [0, 5])
        self.assertNotEqual("boundary-10-0", "boundary-30-0")
        added = {edge["id"]: edge for edge in district["edges"][len(original["edges"]):]}
        self.assertEqual(set(added), {"10:0:boundary-10-0", "20:1:boundary-20-1",
                                      "30:0:boundary-30-0", "30:0:8"})
        self.assertEqual(added["20:1:boundary-20-1"]["b"], "5")
        self.assertTrue(all(edge["bridge"] == "yes" and edge["layer"] == "1"
                            for edge in added.values()))
        prepared = prepare(source, district)
        self.assertEqual(prepared["edges"]["10:0:boundary-10-0"]["direction"], "forward")
        self.assertEqual(prepared["edges"]["20:1:boundary-20-1"]["direction"], "backward")
        self.assertEqual(prepared["edges"]["30:0:8"]["direction"], "backward")
        self.assertIsNone(boundary_junction_evidence(
            added["10:0:boundary-10-0"], added["30:0:boundary-30-0"],
            district["boundary_nodes"], {10: {"oneway": "yes"}, 30: {"oneway": "no"}}))

    def test_tampered_node_source_or_topology_fails_closed(self):
        source, points, district = fixture()
        district["boundary_nodes"] = add_boundary_segments(
            source["elements"], points, district["nodes"], district["edges"], district["bounds"])
        for mutate in ("coordinate", "source", "hash", "way", "outside-index", "unused"):
            altered, changed_source = copy.deepcopy(district), copy.deepcopy(source)
            if mutate == "coordinate":
                altered["nodes"]["boundary-10-0"][1] += 1
            elif mutate == "source":
                next(item for item in changed_source["elements"] if item.get("id") == 1)["lat"] += 0.0001
                altered["source_content_sha256"] = source_content_hash(changed_source)
            elif mutate == "hash":
                altered["source_content_sha256"] = "wrong"
            elif mutate == "way":
                altered["boundary_nodes"]["boundary-10-0"]["segment_index"] = 1
            elif mutate == "outside-index":
                altered["boundary_nodes"]["boundary-10-0"]["outside_index"] = False
            else:
                altered["edges"] = [edge for edge in altered["edges"]
                                    if "boundary-10-0" not in (edge["a"], edge["b"])]
            with self.subTest(mutate=mutate), self.assertRaises(DataGap):
                prepare(changed_source, altered)

    def test_no_outside_only_or_boundary_touch_segments(self):
        self.assertIsNone(boundary_clip([-5, 5], [25, 5], [0, 0, 20, 10]))
        self.assertIsNone(boundary_clip([-5, 5], [0, 5], [0, 0, 20, 10]))
        self.assertEqual(boundary_clip([-5, -5], [5, 5], [0, 0, 20, 10]),
                         ([0, 0], 0))

    def test_real_graph_only_adds_bounded_leaf_segments_and_preserves_rules(self):
        source = json.loads((ROOT / "data/source.osm.json").read_bytes())
        original = json.loads((ROOT / "data/district.json").read_bytes())
        district = copy.deepcopy(original)
        district["source_content_sha256"] = source_content_hash(source)
        points = {str(item["id"]): xy(item["lat"], item["lon"])
                  for item in source["elements"] if item["type"] == "node"}
        district["boundary_nodes"] = add_boundary_segments(
            source["elements"], points, district["nodes"], district["edges"], district["bounds"])
        self.assertEqual(len(district["boundary_nodes"]), 77)
        self.assertEqual(len(district["edges"]) - len(original["edges"]), 92)
        self.assertEqual(district["edges"][:len(original["edges"])], original["edges"])
        self.assertEqual(district["restrictions"], original["restrictions"])
        for node in district["boundary_nodes"]:
            x, y = district["nodes"][node]
            left, top, right, bottom = district["bounds"]
            self.assertTrue(left <= x <= right and top <= y <= bottom)
            self.assertTrue(x in (left, right) or y in (top, bottom))
        target = next(edge for edge in district["edges"]
                      if edge["id"] == "150771640:0:boundary-150771640-0")
        self.assertEqual(target["b"], "6370140834")
        self.assertAlmostEqual(target["length"], 3.44, places=2)
        prepared = prepare(source, district)
        self.assertEqual(prepared["edges"][target["id"]]["direction"], "forward")
        previous_widths = prepare_widths(original, source)
        candidate_widths = prepare_widths(district, source)
        self.assertTrue(all(previous_widths["values"][key] == candidate_widths["values"][key]
                            for key in previous_widths["values"]))
        self.assertEqual([conflict["edges"] for conflict in candidate_widths["conflicts"]], [[
            "680332378:0:boundary-680332378-0", "1021370935:0:boundary-1021370935-0",
        ]])
        self.assertEqual(candidate_widths["conflicts"][0]["boundary_junction_evidence"], {
            "source_node_id": "6370140272", "kind": "diverging", "clearance_proven": False,
        })
        ground = json.loads((ROOT / "data/elevation.json").read_bytes())["terrain"]
        before, after = road_node_heights(original, ground), road_node_heights(district, ground)
        self.assertEqual({key: after[key] for key in before}, before)

    def test_boundary_heights_use_fresh_terrain_without_changing_original_nodes(self):
        source, points, district = fixture()
        original = copy.deepcopy(district)
        district["boundary_nodes"] = add_boundary_segments(
            source["elements"], points, district["nodes"], district["edges"], district["bounds"])
        ground = {"origin": [0, 0], "width": 3, "height": 2, "spacing": 10,
                  "values": [0, 10, 20, 0, 10, 20]}
        before = road_node_heights(original, ground)
        after = road_node_heights(district, ground)
        self.assertEqual({key: after[key] for key in before}, before)
        edge = next(edge for edge in district["edges"] if edge["id"] == "10:0:boundary-10-0")
        self.assertAlmostEqual(after[edge["a"]], after[edge["b"]] - .6)
        shifted = dict(ground, values=[value + 5 for value in ground["values"]])
        refreshed = road_node_heights(district, shifted)
        self.assertTrue(all(abs(refreshed[key] - height - 5) < 1e-8
                            for key, height in after.items()))

    def test_pilot_rebuild_rejects_stale_seed_changed_source_and_crossing(self):
        district = {"version": "old", "origin": [1, 2], "bounds": [0, 0, 10, 10]}
        pilot = {"source": URL, "sha256": hashlib.sha256(b"source").hexdigest(),
                 "point": [1, 2], "bridge": "bridge", "ground": "ground"}
        seed = {"map_version": "old", "pilot": pilot}
        self.assertEqual(validated_pilot_seed(seed, district, district), pilot)
        verify_pilot_source(b"source", pilot)
        verify_pilot_crossing(pilot, pilot)
        with self.assertRaisesRegex(ValueError, "stale or covers"):
            validated_pilot_seed(dict(seed, map_version="other"), district, district)
        with self.assertRaisesRegex(ValueError, "source hash differs"):
            verify_pilot_source(b"changed", pilot)
        with self.assertRaisesRegex(ValueError, "crossing differs"):
            verify_pilot_crossing(dict(pilot, bridge="other"), pilot)

    def test_seed_must_match_district_and_cover_bounds(self):
        district = {"version": "old", "origin": [1, 2], "bounds": [0, 0, 10, 10]}
        grid = {"origin": [0, 0], "width": 2, "height": 2, "spacing": 10,
                "values": [1, 2, 3, 4]}
        seed = {"map_version": "old", "dtm": grid}
        self.assertEqual(validated_seed_grid(seed, district, district), grid)
        with self.assertRaisesRegex(ValueError, "stale or covers"):
            validated_seed_grid(dict(seed, map_version="other"), district, district)
        with self.assertRaisesRegex(ValueError, "does not cover"):
            validated_seed_grid(dict(seed, dtm=dict(grid, spacing=9)), district, district)
        with self.assertRaisesRegex(ValueError, "does not cover"):
            validated_seed_grid(dict(seed, dtm=dict(grid, values=[1, 2, 3, float("nan")])),
                                district, district)

    def test_preview_cli_refuses_production_and_nonempty_directories(self):
        for directory in ("data", "."):
            result = subprocess.run(
                [sys.executable, "-m", "tools.prepare_map", "--clip-boundaries",
                 "--output-dir", directory, "--dtm-seed", "data/elevation.json"],
                cwd=ROOT, capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Experimental output", result.stderr)

    def test_exact_crlf_source_reproduces_shipped_graph_without_weakening_hash(self):
        source = (ROOT / "data/source.osm.json").read_bytes()
        crlf = source.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        shipped = json.loads((ROOT / "data/district.json").read_bytes())
        with patch.object(Path, "read_bytes", return_value=crlf), \
                patch.object(Path, "mkdir"), patch.object(Path, "write_text") as write, \
                patch("tools.prepare_map.build_road_widths"), patch("tools.prepare_places.build"):
            build_map(Path("source.osm.json"), Path("preview/district.json"))
        rebuilt = json.loads(write.call_args.args[0])
        rebuilt.pop("downloaded")
        shipped.pop("downloaded")
        self.assertEqual(rebuilt, shipped)
        self.assertNotEqual(hashlib.sha256(source).digest(), hashlib.sha256(crlf).digest())
        self.assertEqual(rebuilt["version"], hashlib.sha256(crlf + b"|district-schema-9").hexdigest()[:12])

    def test_source_override_requires_isolated_output(self):
        result = subprocess.run(
            [sys.executable, "-m", "tools.prepare_map", "--source", "data/source.osm.json"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--source requires an isolated --output-dir", result.stderr)

    def test_isolated_pedestrian_save_never_uses_default_path(self):
        destination = Mock()
        network = WalkingNetwork([], [], [], {})
        with patch("walking_network.geometry_key", return_value="key"), \
                patch("walking_network.NETWORK_FILE") as default:
            network.save(object(), [], destination)
        default.write_text.assert_not_called()
        self.assertEqual(json.loads(destination.write_text.call_args.args[0])["key"], "key")

    def test_building_preparer_rejects_stale_preview_before_source_access(self):
        inputs = {
            "district.json": b'{"version":"new"}',
            "elevation.json": b'{"map_version":"old"}',
            "road-widths.json": b'{"map_version":"new"}',
        }
        with patch.object(Path, "read_bytes", lambda path: inputs[path.name]), \
                patch("tools.prepare_building_models.Source") as source:
            with self.assertRaisesRegex(ValueError, "inputs are stale"):
                build_models(directory=Path("isolated"))
        source.assert_not_called()

    def test_building_source_manifest_rejects_changed_or_unlisted_content(self):
        url = "https://data.map.gov.hk/test.json"
        with patch.object(Path, "mkdir"), patch.object(Path, "exists", return_value=True), \
                patch.object(Path, "read_bytes", return_value=b"changed"):
            source = Source(Path("isolated"), {url: hashlib.sha256(b"original").hexdigest()})
            with self.assertRaisesRegex(ValueError, "hash differs"):
                source.read(url)
            with self.assertRaisesRegex(ValueError, "absent from"):
                source.read("https://data.map.gov.hk/other.json")

    def test_original_node_and_via_way_restrictions_still_apply(self):
        graph = RoadMap.__new__(RoadMap)
        graph.neighbors = {"junction": {"before", "after"}}
        graph.node_rules = {"junction": [{"from": 10, "to": 20, "rule": "no_left_turn"}]}
        graph.way_rules = {}
        graph.outgoing = {}
        incoming = SimpleNamespace(a="boundary-10-0", b="junction", way=10, wrongway=False)
        outgoing = SimpleNamespace(a="junction", b="after", way=20, wrongway=False)
        self.assertFalse(graph.legal(incoming, outgoing, (10,)))
        graph.node_rules = {}
        graph.way_rules = {11: [{"from": 10, "via_ways": [11], "to": 20,
                                 "rule": "no_straight_on"}]}
        incoming.way = 11
        self.assertFalse(graph.legal(incoming, outgoing, (10, 11)))
        self.assertTrue(graph.legal(incoming, outgoing, (99, 11)))


if __name__ == "__main__":
    unittest.main()
