import copy
import unittest

from tools.prepare_traffic_signals import DataGap, prepare


ORIGIN = [22.314, 114.1695]


def coordinate(x, y):
    import math

    return [
        ORIGIN[1] + x / (111_320 * math.cos(math.radians(ORIGIN[0]))),
        ORIGIN[0] - y / 111_320,
    ]


def junction(node_id, x, y, neighbor_start):
    nodes = {node_id: [x, y]}
    edges = []
    for offset in range(3):
        neighbor_id = str(neighbor_start + offset)
        nodes[neighbor_id] = [x + 20 + offset, y + 20]
        edges.append({"id": f"{node_id}:{neighbor_id}", "a": node_id, "b": neighbor_id})
    return nodes, edges


def district_with_junctions(*junctions):
    nodes, edges = {}, []
    for node_id, x, y, first_neighbor in junctions:
        junction_nodes, junction_edges = junction(node_id, x, y, first_neighbor)
        nodes.update(junction_nodes)
        edges.extend(junction_edges)
    return {"origin": ORIGIN, "bounds": [-100, -100, 100, 100], "nodes": nodes, "edges": edges}


def signal(feature_id, x, y, **overrides):
    properties = {
        "OBJECTID": feature_id,
        "REFNAME": "S01",
        "FEATUREID": feature_id + 100,
        "COMPLETION_DATE": None,
        "GAZETTE_DATE": None,
        "LAST_UPD_DATE": 1514736000000,
        "ANGLE": 294.00600000000003,
        "ELEVATION": None,
    }
    properties.update(overrides)
    return {
        "type": "Feature",
        "id": feature_id,
        "geometry": {"type": "Point", "coordinates": coordinate(x, y)},
        "properties": properties,
    }


class PrepareTrafficSignalsTests(unittest.TestCase):
    def test_preserves_raw_ids_dates_and_angle_and_matches_unique_junction(self):
        feature = signal(42, 2, 1, COMPLETION_DATE="2020-03-04", ANGLE=101.116)
        source = {"type": "FeatureCollection", "features": [feature]}
        original = copy.deepcopy(source)
        district = district_with_junctions(("junction", 0, 0, 10))

        package = prepare(source, district)

        record = package["signals"][0]
        self.assertEqual(source, original)
        self.assertEqual(record["source_feature_id"], 42)
        self.assertEqual(record["properties"], feature["properties"])
        self.assertEqual(record["properties"]["COMPLETION_DATE"], "2020-03-04")
        self.assertEqual(record["properties"]["LAST_UPD_DATE"], 1514736000000)
        self.assertEqual(record["properties"]["ANGLE"], 101.116)
        self.assertEqual(record["point"], [2, 1])
        self.assertEqual(record["match"]["status"], "matched")
        self.assertEqual(record["match"]["node_id"], "junction")
        self.assertEqual(package["summary"], {"matched": 1, "ambiguous": 0, "unmatched": 0})
        self.assertEqual(package["source"]["dataset_url"], (
            "https://data.gov.hk/en-data/dataset/hk-td-tis_16-traffic-aids-drawings-v2/"
            "resource/eaec9681-b03a-4a81-ba29-e42aaf0dd153"
        ))
        self.assertEqual(package["source"]["last_updated"], "2026-10-31")

    def test_reports_ambiguous_and_unmatched_without_assigning_a_node(self):
        source = {
            "type": "FeatureCollection",
            "features": [signal(1, 2, 0), signal(2, 50, 50)],
        }
        district = district_with_junctions(
            ("junction-a", 0, 0, 10), ("junction-b", 5, 0, 20),
        )

        package = prepare(source, district)

        ambiguous, unmatched = package["signals"]
        self.assertEqual(ambiguous["match"]["status"], "ambiguous")
        self.assertEqual(
            {candidate["node_id"] for candidate in ambiguous["match"]["candidates"]},
            {"junction-a", "junction-b"},
        )
        self.assertNotIn("node_id", ambiguous["match"])
        self.assertEqual(unmatched["match"], {
            "status": "unmatched", "reason": "no_junction_within_tolerance",
        })
        self.assertEqual(package["summary"], {"matched": 0, "ambiguous": 1, "unmatched": 1})

    def test_only_nodes_with_three_distinct_road_neighbors_are_candidates(self):
        district = district_with_junctions()
        district["nodes"]["dead-end"] = [0, 0]
        district["nodes"]["leaf"] = [1, 0]
        district["edges"].append({"id": "dead-end:leaf", "a": "dead-end", "b": "leaf"})

        package = prepare(
            {"type": "FeatureCollection", "features": [signal(1, 0, 0)]},
            district,
        )

        self.assertEqual(package["signals"][0]["match"]["status"], "unmatched")

    def test_junction_tolerance_is_inclusive(self):
        package = prepare(
            {"type": "FeatureCollection", "features": [signal(1, 8, 0)]},
            district_with_junctions(("junction", 0, 0, 10)),
        )

        self.assertEqual(package["signals"][0]["match"]["status"], "matched")
        self.assertAlmostEqual(package["signals"][0]["match"]["distance_m"], 8)

    def test_rejects_points_outside_projected_district_bounds(self):
        source = {"type": "FeatureCollection", "features": [signal(1, 101, 0)]}
        with self.assertRaisesRegex(DataGap, "outside district bounds"):
            prepare(source, district_with_junctions())

    def test_rejects_unknown_crs_and_duplicate_source_identifiers(self):
        district = district_with_junctions(("junction", 0, 0, 10))
        with self.assertRaisesRegex(DataGap, "CRS must be WGS84"):
            prepare({"type": "FeatureCollection", "crs": {"name": "EPSG:3857"},
                     "features": []}, district)
        duplicate = signal(1, 0, 0)
        with self.assertRaisesRegex(DataGap, "duplicate feature_id"):
            prepare({"type": "FeatureCollection", "features": [duplicate, duplicate]}, district)


if __name__ == "__main__":
    unittest.main()
