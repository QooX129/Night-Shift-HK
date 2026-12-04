import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest

from tools.prepare_lanes import DataGap, directed_lanes, prepare, validate_corridor_width


ROOT = Path(__file__).resolve().parents[1]


def fixture(tags=None):
    source = {"elements": [
        {"type": "way", "id": 10, "nodes": [1, 2, 3],
         "tags": {"highway": "primary", **(tags or {})}},
        {"type": "way", "id": 10, "nodes": [1, 2, 3]},
        {"type": "relation", "id": 20,
         "tags": {"type": "restriction", "restriction:conditional": "no_left_turn @ (Mo-Fr)"},
         "members": [{"type": "way", "ref": 10, "role": "from"},
                     {"type": "node", "ref": 2, "role": "via"},
                     {"type": "way", "ref": 99, "role": "to"}]},
    ]}
    district = {"version": "fixture", "edges": [
        {"id": "10:0:1", "way": 10, "a": "1", "b": "2"},
        {"id": "10:0:2", "way": 10, "a": "2", "b": "1"},
    ]}
    return source, district


class PrepareLanesTests(unittest.TestCase):
    def test_preserves_facts_and_way_relative_direction_without_inventing_layout(self):
        source, district = fixture({"lanes": "3", "lanes:forward": "2",
                                    "lanes:backward": "1",
                                    "turn:lanes:forward": "left;through|",
                                    "turn:lanes:backward": "right",
                                    "change:lanes:forward": "yes|no"})
        original = copy.deepcopy(source)
        package = prepare(source, district)
        self.assertEqual(source, original)
        self.assertEqual(package["ways"]["10"]["tags"], source["elements"][0]["tags"])
        self.assertEqual(package["restrictions"][0], {
            key: source["elements"][2][key] for key in ("id", "tags", "members")})
        self.assertEqual(package["edges"]["10:0:2"]["direction"], "backward")
        self.assertEqual(directed_lanes(package, "10:0:1"), {
            "count": 2, "turns": [["left", "through"], []],
            "count_source": "lanes:forward", "turn_source": "turn:lanes:forward"})
        self.assertEqual(directed_lanes(package, "10:0:2")["turns"], [["right"]])

    def test_oneway_reverse_and_lane_order(self):
        source, district = fixture({"oneway": "-1", "lanes": "2",
                                    "turn:lanes": "left|through;right"})
        package = prepare(source, district)
        self.assertEqual(directed_lanes(package, "10:0:2")["turns"],
                         [["left"], ["through", "right"]])
        with self.assertRaisesRegex(DataGap, "direction conflicts"):
            directed_lanes(package, "10:0:1")

    def test_data_gaps_do_not_erase_original_tags(self):
        cases = [
            ({"lanes": "2"}, "missing mapped lanes:forward"),
            ({"lanes": "2", "lanes:forward": "1", "turn:lanes": "left|right"},
             "unqualified turn:lanes"),
            ({"oneway": "yes", "lanes": "2", "turn:lanes": "left"},
             "does not match 2 lanes"),
            ({"oneway": "yes", "lanes": "2", "turn:lanes": "left|unknown"},
             "unsupported turn indication"),
            ({"oneway": "yes", "lanes": "2", "turn:lanes": "left;|right"},
             "empty alternatives"),
            ({"oneway": "yes", "lanes": "2", "turn:lanes": "none;through|right"},
             "combines none with turn indications"),
            ({"lanes": "3", "lanes:forward": "2", "lanes:backward": "2"},
             "directional lane counts do not match"),
            ({"oneway": "yes", "lanes": "2", "lanes:reversible": "1"},
             "shared or reversible"),
            ({"oneway": "yes", "lanes": "2", "oneway:conditional": "no @ (Mo-Fr)"},
             "conditional lane or direction"),
            ({"oneway": "yes", "lanes": "2;3"}, "unsupported lanes"),
        ]
        for tags, message in cases:
            with self.subTest(tags=tags):
                source, district = fixture(tags)
                package = prepare(source, district)
                self.assertEqual(package["ways"]["10"]["tags"], source["elements"][0]["tags"])
                with self.assertRaisesRegex(DataGap, message):
                    directed_lanes(package, "10:0:1")

    def test_missing_turn_tag_remains_unknown(self):
        source, district = fixture({"oneway": "yes", "lanes": "1"})
        self.assertIsNone(directed_lanes(prepare(source, district), "10:0:1")["turns"])

    def test_missing_and_conflicting_source_fail_with_edge_context(self):
        source, district = fixture()
        source["elements"] = []
        with self.assertRaisesRegex(DataGap, "edge 10:0:1: missing source OSM way 10"):
            prepare(source, district)
        source, district = fixture()
        source["elements"][1]["nodes"] = [3, 2, 1]
        with self.assertRaisesRegex(DataGap, "conflicting duplicate"):
            prepare(source, district)
        source, district = fixture()
        district["edges"][0]["b"] = "3"
        with self.assertRaisesRegex(DataGap, "cannot match its segment"):
            prepare(source, district)
        source, district = fixture({"lanes": "2"})
        district["edges"][0]["lanes"] = "3"
        with self.assertRaisesRegex(DataGap, "district lanes differs from source"):
            prepare(source, district)
        source, district = fixture()
        district["source_timestamp"] = "2026-01-01"
        with self.assertRaisesRegex(DataGap, "source_timestamp does not match"):
            prepare(source, district)
        with self.assertRaisesRegex(DataGap, "missing prepared source facts"):
            directed_lanes(prepare(*fixture()), "missing")

    def test_corridor_check_requires_real_envelope_and_clearance(self):
        self.assertTrue(validate_corridor_width(3.2, 2.6, 0.3))
        with self.assertRaisesRegex(DataGap, "less than required"):
            validate_corridor_width(3.1, 2.6, 0.3)
        for width in (None, float("nan"), float("inf"), 0, -1, True):
            with self.subTest(width=width), self.assertRaisesRegex(DataGap, "invalid"):
                validate_corridor_width(width, 2.6)

    def test_existing_offline_extract_and_cli_are_deterministic(self):
        source = json.loads((ROOT / "data/source.osm.json").read_bytes())
        district = json.loads((ROOT / "data/district.json").read_bytes())
        package = prepare(source, district)
        self.assertEqual(len(package["edges"]), len(district["edges"]))
        edge = "4793007:0:9067018568"
        self.assertEqual(directed_lanes(package, edge)["turns"],
                         [["left"], ["left", "through"], ["through"], ["through"]])
        self.assertTrue(package["restrictions"])
        command = [sys.executable, "-B", str(ROOT / "tools/prepare_lanes.py")]
        first = subprocess.check_output(command, cwd=ROOT)
        second = subprocess.check_output(command, cwd=ROOT)
        self.assertEqual(first, second)
        self.assertEqual(json.loads(first)["edges"], package["edges"])


if __name__ == "__main__":
    unittest.main()
