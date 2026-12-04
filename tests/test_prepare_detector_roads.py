import copy
import unittest

from tools.prepare_detector_roads import DataGap, prepare


ORIGIN = [22.314, 114.1695]


def coordinate(x, y):
    import math

    return [
        ORIGIN[1] + x / (111_320 * math.cos(math.radians(ORIGIN[0]))),
        ORIGIN[0] - y / 111_320,
    ]


def feature(aid, x, y, direction="East", road="Queen Road"):
    return {
        "type": "Feature",
        "id": aid,
        "geometry": {"type": "Point", "coordinates": coordinate(x, y)},
        "properties": {
            "OBJECTID": aid,
            "AID_ID_Number": f"AID{aid:05d}",
            "Road_EN": road,
            "Direction": direction,
            "Rotation": 90,
        },
    }


def district(edges):
    nodes = {}
    for edge in edges:
        nodes.update(edge.pop("nodes"))
    return {
        "version": "test-map",
        "origin": ORIGIN,
        "bounds": [-100, -100, 100, 100],
        "nodes": nodes,
        "edges": edges,
    }


def road(edge_id, way, a, b, points, name="Queen Road", oneway=True):
    return {
        "id": edge_id,
        "way": way,
        "a": a,
        "b": b,
        "name": name,
        "oneway": oneway,
        "nodes": {a: points[0], b: points[1]},
    }


class PrepareDetectorRoadsTests(unittest.TestCase):
    def test_matches_exact_named_directed_way_and_preserves_source_fields(self):
        source = {"type": "FeatureCollection", "features": [
            feature(1, 50, 5, road="Queen Road near Central Market - Eastbound"),
        ]}
        original = copy.deepcopy(source)
        map_data = district([road("east", 42, "a", "b", [[0, 0], [100, 0]])])

        package = prepare(source, map_data)

        match = package["detectors"][0]["match"]
        self.assertEqual(source, original)
        self.assertEqual(match["status"], "matched")
        self.assertEqual(match["granularity"], "directed_osm_way")
        self.assertEqual(match["way_id"], 42)
        self.assertEqual(match["edge_ids"], ["east"])
        self.assertAlmostEqual(match["distance_m"], 5, places=2)
        self.assertEqual(package["detectors"][0]["properties"]["Rotation"], 90)
        self.assertNotIn("speed", package["detectors"][0])
        self.assertEqual(package["summary"]["matched"], 1)

    def test_parallel_named_ways_are_reported_ambiguous(self):
        source = {"type": "FeatureCollection", "features": [feature(1, 50, 4)]}
        map_data = district([
            road("near", 1, "a", "b", [[0, 0], [100, 0]]),
            road("parallel", 2, "c", "d", [[0, 10], [100, 10]]),
        ])

        package = prepare(source, map_data)

        match = package["detectors"][0]["match"]
        self.assertEqual(match["status"], "ambiguous")
        self.assertEqual(
            {candidate["way_id"] for candidate in match["candidates"]},
            {1, 2},
        )
        self.assertNotIn("way_id", match)

    def test_direction_mismatch_does_not_create_a_reverse_edge(self):
        source = {"type": "FeatureCollection", "features": [
            feature(1, 50, 1, direction="West"),
        ]}
        map_data = district([
            road("east", 42, "a", "b", [[0, 0], [100, 0]], oneway=False),
        ])

        package = prepare(source, map_data)

        match = package["detectors"][0]["match"]
        self.assertEqual(match["status"], "unmatched")
        self.assertEqual(match["reason"], "direction_mismatch")
        self.assertEqual(match["candidates"][0]["edge_id"], "east")

    def test_same_way_segment_boundary_is_marked_edge_ambiguous(self):
        source = {"type": "FeatureCollection", "features": [feature(1, 50, 2)]}
        map_data = district([
            road("segment-a", 42, "a", "b", [[0, 0], [50, 0]]),
            road("segment-b", 42, "b", "c", [[50, 0], [100, 0]]),
        ])

        package = prepare(source, map_data)

        match = package["detectors"][0]["match"]
        self.assertEqual(match["status"], "matched")
        self.assertEqual(match["edge_match"], "ambiguous")
        self.assertEqual(match["edge_ids"], ["segment-a", "segment-b"])
        self.assertEqual(package["summary"]["edge_ambiguous"], 1)

    def test_out_of_bounds_and_missing_coverage_are_counted_not_guessed(self):
        source = {"type": "FeatureCollection", "features": [
            feature(1, 101, 0),
            feature(2, 80, 80),
        ]}
        map_data = district([road("east", 42, "a", "b", [[0, 0], [10, 0]])])

        package = prepare(source, map_data)

        self.assertEqual(package["summary"]["outside_bounds"], 1)
        self.assertEqual(package["summary"]["unmatched"], 1)
        self.assertEqual(package["detectors"][0]["match"]["reason"], "no_road_within_distance")
        self.assertEqual(package["summary"]["matched"], 0)

    def test_rejects_unknown_crs_and_duplicate_detector_ids(self):
        map_data = district([road("east", 42, "a", "b", [[0, 0], [100, 0]])])
        with self.assertRaisesRegex(DataGap, "CRS must be WGS84"):
            prepare(
                {"type": "FeatureCollection", "crs": {"properties": {"name": "EPSG:3857"}},
                 "features": []},
                map_data,
            )
        duplicate = feature(1, 10, 0)
        with self.assertRaisesRegex(DataGap, "duplicate OBJECTID"):
            prepare(
                {"type": "FeatureCollection", "features": [duplicate, copy.deepcopy(duplicate)]},
                map_data,
            )
        duplicate_aid = copy.deepcopy(duplicate)
        duplicate_aid["id"] = 2
        duplicate_aid["properties"]["OBJECTID"] = 2
        with self.assertRaisesRegex(DataGap, "duplicate AID_ID_Number"):
            prepare(
                {"type": "FeatureCollection", "features": [duplicate, duplicate_aid]},
                map_data,
            )


if __name__ == "__main__":
    unittest.main()
