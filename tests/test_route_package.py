import contextlib
import copy
import hashlib
import io
import json
import math
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
import uuid

from tools.prepare_route_package import DataGapError, build, main, measured_route_line


ORIGIN = [22.314, 114.1695]


def lonlat(x, y):
    return [ORIGIN[1] + x / (111_320 * math.cos(math.radians(ORIGIN[0]))),
            ORIGIN[0] - y / 111_320]


def line(points, route=1, direction=1):
    return {
        "type": "Feature", "id": "official-line",
        "properties": {"ROUTE_ID": route, "ROUTE_SEQ": direction},
        "geometry": {"type": "LineString", "coordinates": [lonlat(*p) for p in points]},
    }


def multipart(parts):
    """Synthetic CSDI-shaped fixture; part order/orientation is not route order."""
    feature = line([], route=1001)
    feature["geometry"] = {
        "type": "MultiLineString",
        "coordinates": [[lonlat(*point) for point in part] for part in parts],
    }
    return feature


def stop(x, y, sequence, route=1, direction=1, stop_id=None):
    return {
        "type": "Feature", "id": f"occurrence-{sequence}",
        "properties": {
            "routeId": route, "routeSeq": direction, "stopSeq": sequence,
            "stopId": stop_id or f"stop-{sequence}", "lastUpdateDate": "2026-11-19",
        },
        "geometry": {"type": "Point", "coordinates": lonlat(x, y)},
    }


class RoutePackageTests(unittest.TestCase):
    def setUp(self):
        # Keep test inputs inside the repository, never in system temp directories.
        self.root = Path.cwd() / f".route-package-test-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.manifest = self.root / "manifest.json"
        self.district = self.root / "district.json"
        self.write(self.district, {"origin": ORIGIN, "bounds": [-50, -50, 50, 50]})
        self.sources = []
        self.features = {
            ("bus", "lines"): [line([(-200, 0), (200, 0)])],
            ("bus", "stops"): [stop(150, 0, 2), stop(-150, 0, 1)],
            ("gmb", "lines"): [],
            ("gmb", "stops"): [],
        }
        for mode in ("bus", "gmb"):
            for kind in ("lines", "stops"):
                fields = ({"route_id": "ROUTE_ID", "direction": "ROUTE_SEQ"} if kind == "lines"
                          else {"route_id": "routeId", "direction": "routeSeq",
                                "stop_id": "stopId", "stop_sequence": "stopSeq",
                                "updated_at": "lastUpdateDate"})
                self.sources.append({
                    "mode": mode, "kind": kind, "path": f"{mode}-{kind}.geojson",
                    "url": ("https://portal.csdi.gov.hk/official-lines" if kind == "lines"
                            else "https://static.data.gov.hk/official-stops"),
                    "retrieved_at": "2026-12-02T12:00:00Z", "source_date": "2026-11-19",
                    "fields": fields,
                })
        self.save()

    def write(self, path, value):
        path.write_text(json.dumps(value), encoding="utf-8")

    def save(self):
        self.write(self.manifest, {"sources": self.sources})
        for (mode, kind), features in self.features.items():
            self.write(self.root / f"{mode}-{kind}.geojson", {
                "type": "FeatureCollection", "features": features,
            })

    def build(self):
        self.save()
        return build(self.manifest, self.district)

    def gap(self, code):
        with self.assertRaises(DataGapError) as raised:
            self.build()
        self.assertEqual(raised.exception.gaps[0]["code"], code)
        return raised.exception.gaps[0]

    def measured_fixture(self):
        feature = multipart([
            [(-200, -100), (200, 100)], [(200, 100), (-200, 100)],
            [(-200, 100), (200, -100)], [(200, -100), (300, -100)],
        ])
        feature["properties"].update(ST_STOP_ID="stop-1", ED_STOP_ID="stop-3")
        self.features["bus", "lines"] = [feature]
        self.features["bus", "stops"] = [
            stop(-180, -90, 1, route=1001), stop(0, 100, 2, route=1001),
            stop(180, -90, 3, route=1001),
        ]
        paths, measure = [], 0
        for part in feature["geometry"]["coordinates"]:
            measured = []
            for index, point in enumerate(part):
                if paths or index:
                    measure += 0 if index == 0 else 1
                measured.append(point + [measure])
            paths.append(measured)
        document = {
            "geometryType": "esriGeometryPolyline", "hasM": True,
            "spatialReference": {"wkid": 4326}, "features": [{
                "attributes": copy.deepcopy(feature["properties"]),
                "geometry": {"hasM": True, "paths": paths},
            }],
        }
        path = self.root / "bus-measured.json"
        self.write(path, document)
        self.sources[0]["measured"] = {
            "path": path.name, "url": "https://portal.csdi.gov.hk/measured",
            "retrieved_at": "2026-12-03T00:00:00Z",
            "terminal_fields": {"start": "ST_STOP_ID", "end": "ED_STOP_ID"},
        }
        return document, path

    def test_official_measures_preserve_intersecting_route_with_ordered_stops(self):
        document, path = self.measured_fixture()
        package = self.build()
        route = package["routes"][0]
        self.assertEqual(route["geometry_traversal"], "official-measured-polyline")
        self.assertFalse(route["geometry_reversed"])
        self.assertEqual(route["path"], [
            [-200, -100], [200, 100], [-200, 100], [200, -100], [300, -100],
        ])
        self.assertTrue(all(a["distance_m"] < b["distance_m"]
                            for a, b in zip(route["stops"], route["stops"][1:])))
        reference = next(s["measured"] for s in package["sources"] if "measured" in s)
        self.assertEqual(reference["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.features["bus", "stops"] = [
            stop(180, -90, 1, route=1001, stop_id="stop-1"),
            stop(-180, -90, 2, route=1001, stop_id="stop-3"),
        ]
        self.gap("stop_order_geometry_mismatch")
        self.features["bus", "stops"][-1]["properties"]["stopId"] = "other"
        self.gap("measured_terminal_mismatch")
        self.assertTrue(document["hasM"])

    def test_measured_geometry_must_match_source_and_increase_without_gaps(self):
        document, path = self.measured_fixture()
        for mutation in ("attributes", "coordinate", "direction", "part-join", "missing-measure"):
            altered = copy.deepcopy(document)
            feature = altered["features"][0]
            paths = feature["geometry"]["paths"]
            if mutation == "attributes":
                feature["attributes"]["ROUTE_NAME"] = "different"
            elif mutation == "coordinate":
                paths[0][1][0] += .00001
            elif mutation == "direction":
                paths[0][1][2] = paths[0][0][2]
            elif mutation == "part-join":
                paths[1][0][2] += 1
            else:
                paths[0][0].pop()
            self.write(path, altered)
            with self.subTest(mutation=mutation):
                self.gap("invalid_measured_geometry")
        self.sources[0].pop("measured")
        self.gap("ambiguous_geometry")

    def test_measured_source_requires_explicit_terminals_and_cannot_be_overwritten(self):
        document, path = self.measured_fixture()
        self.sources[0]["measured"].pop("terminal_fields")
        self.gap("invalid_measured_source")
        self.sources[0]["measured"]["terminal_fields"] = {
            "start": "ST_STOP_ID", "end": "ED_STOP_ID",
        }
        self.save()
        original = path.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(main([str(self.manifest), str(self.district), str(path)]), 1)
        self.assertEqual(json.loads(errors.getvalue())["errors"][0]["code"],
                         "output_overwrites_input")
        self.assertEqual(path.read_bytes(), original)
        document["hasM"] = False
        self.write(path, document)
        self.gap("invalid_measured_source")

    def test_pinned_source_hashes_reject_changed_geometry_and_measures(self):
        _, path = self.measured_fixture()
        self.save()
        self.sources[0]["sha256"] = hashlib.sha256(
            (self.root / "bus-lines.geojson").read_bytes()).hexdigest()
        self.sources[0]["measured"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.build()
        self.sources[0]["measured"]["sha256"] = "wrong"
        self.gap("source_hash_mismatch")
        self.sources[0]["measured"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.sources[0]["sha256"] = "wrong"
        self.gap("source_hash_mismatch")

    def test_measured_path_rejects_projection_closing_open_source(self):
        points = [lonlat(0, 0), lonlat(10, 0), lonlat(0, .0000001)]
        geometry = {"type": "MultiLineString", "coordinates": [points]}
        measured = {"attributes": {}, "geometry": {
            "hasM": True, "paths": [[point + [index] for index, point in enumerate(points)]],
        }}
        with self.assertRaisesRegex(DataGapError, "projection closes an open measured path"):
            measured_route_line(geometry, {}, measured, ORIGIN, {})

    def test_crossing_without_interior_vertex_keeps_order_provenance_and_portals(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")):
            package = self.build()
        route = package["routes"][0]
        self.assertEqual((route["mode"], route["route_id"], route["direction"]), ("bus", 1, 1))
        self.assertEqual([s["stop_sequence"] for s in route["stops"]], [1, 2])
        self.assertEqual([s["stop_id"] for s in route["stops"]], ["stop-1", "stop-2"])
        self.assertTrue(all(not s["in_district"] for s in route["stops"]))
        self.assertEqual(route["source_feature_id"], "official-line")
        self.assertEqual(route["stops"][0]["source_feature_id"], "occurrence-1")
        self.assertEqual(route["stops"][0]["updated_at"], "2026-11-19")
        self.assertEqual([p["kind"] for p in route["portals"]], ["entry", "exit"])
        self.assertAlmostEqual(route["portals"][0]["point"][0], -50)
        self.assertAlmostEqual(route["portals"][1]["point"][0], 50)
        self.assertEqual(len(route["district_sections"]), 1)
        self.assertAlmostEqual(route["district_sections"][0]["end_m"]
                               - route["district_sections"][0]["start_m"], 100)
        self.assertEqual(package["red_minibuses"], "ambient-only")
        self.assertIn("not relicensed", package["attribution"])
        for source in package["sources"]:
            self.assertEqual(source["sha256"], hashlib.sha256(
                (self.root / source["path"]).read_bytes()).hexdigest())
            self.assertEqual(source["retrieved_at"], "2026-12-02T12:00:00Z")
            self.assertEqual(source["source_date"], "2026-11-19")
        self.assertEqual(package, self.build())

    def test_source_bytes_and_dates_change_package_version(self):
        first = self.build()
        path = self.root / "bus-lines.geojson"
        path.write_text(path.read_text() + "\n")
        second = build(self.manifest, self.district)
        self.assertNotEqual(first["version"], second["version"])
        self.sources[0]["retrieved_at"] = "2026-12-03T00:00:00Z"
        self.assertNotEqual(first["version"], self.build()["version"])

    def test_unpublished_update_dates_keep_publication_frequency_and_retrieval_basis_separate(self):
        for source in self.sources:
            source.update(source_date=None, source_date_status="unpublished",
                          retrieved_at_basis="local_file_mtime")
            if source["kind"] == "stops":
                source.update(published_date="2023-02-24", update_frequency="biweekly")
        self.save()
        stops = self.root / "bus-stops.geojson"
        stops.write_bytes(b"\xef\xbb\xbf" + stops.read_bytes())
        package = build(self.manifest, self.district)
        for source in package["sources"]:
            self.assertIsNone(source["source_date"])
            self.assertEqual(source["source_date_status"], "unpublished")
            self.assertEqual(source["retrieved_at_basis"], "local_file_mtime")
            if source["kind"] == "stops":
                self.assertEqual(source["published_date"], "2023-02-24")
                self.assertEqual(source["update_frequency"], "biweekly")
        self.assertEqual(package["routes"][0]["stops"][0]["updated_at"], "2026-11-19")
        self.assertEqual(next(s for s in package["sources"]
                              if (s["mode"], s["kind"]) == ("bus", "stops"))["sha256"],
                         hashlib.sha256(stops.read_bytes()).hexdigest())

    def test_unknown_update_dates_require_explicit_status_and_reject_contradictions(self):
        self.sources[0]["source_date"] = None
        self.sources[0]["published_date"] = "2023-02-24"
        self.gap("invalid_source_date")
        self.sources[0]["source_date_status"] = "unpublished"
        self.sources[0]["source_date"] = "2023-02-24"
        self.gap("invalid_source_date")
        self.sources[0]["source_date"] = None
        self.sources[0]["published_date"] = "not-a-date"
        self.gap("invalid_source_date")

    def test_bus_and_gmb_ids_and_directions_do_not_collide(self):
        self.features["gmb", "lines"] = [line([(-200, 10), (200, 10)])]
        self.features["gmb", "stops"] = [stop(-150, 10, 1), stop(150, 10, 2)]
        self.features["bus", "lines"].append(line([(200, 20), (-200, 20)], direction=2))
        self.features["bus", "stops"] += [
            stop(150, 20, 1, direction=2), stop(-150, 20, 2, direction=2),
        ]
        routes = self.build()["routes"]
        self.assertEqual([(r["mode"], r["direction"]) for r in routes],
                         [("bus", 1), ("bus", 2), ("gmb", 1)])

    def test_reversed_geometry_is_oriented_by_official_stop_order(self):
        self.features["bus", "lines"][0] = line([(200, 0), (-200, 0)])
        route = self.build()["routes"][0]
        self.assertTrue(route["geometry_reversed"])
        self.assertLess(route["path"][0][0], route["path"][-1][0])
        self.assertLess(route["stops"][0]["distance_m"], route["stops"][1]["distance_m"])
        self.assertEqual([p["kind"] for p in route["portals"]], ["entry", "exit"])

    def test_multipart_reorders_and_reverses_adjacent_parts_without_new_segments(self):
        self.features["bus", "lines"] = [multipart([
            [(0, 0), (100, 0)],
            [(200, 0), (100, 0)],
            [(0, 0), (-100, 0), (-200, 0)],
        ])]
        self.features["bus", "stops"] = [
            stop(-150, 0, 1, route=1001), stop(150, 0, 2, route=1001),
        ]
        route = self.build()["routes"][0]
        self.assertEqual(route["route_id"], 1001)
        self.assertEqual(route["path"], [[-200, 0], [-100, 0], [0, 0], [100, 0], [200, 0]])
        self.assertEqual([p["kind"] for p in route["portals"]], ["entry", "exit"])
        self.assertEqual([s["stop_sequence"] for s in route["stops"]], [1, 2])
        self.features["bus", "stops"] = [
            stop(150, 0, 1, route=1001), stop(-150, 0, 2, route=1001),
        ]
        reverse = self.build()["routes"][0]
        self.assertTrue(reverse["geometry_reversed"])
        self.assertEqual(reverse["path"], route["path"][::-1])
        self.assertEqual([p["point"][0] for p in reverse["portals"]], [50, -50])

    def test_single_part_multilinestring_is_supported(self):
        self.features["bus", "lines"] = [multipart([[(-200, 0), (200, 0)]])]
        self.features["bus", "stops"] = [
            stop(-150, 0, 1, route=1001), stop(150, 0, 2, route=1001),
        ]
        self.assertEqual(self.build()["routes"][0]["path"], [[-200, 0], [200, 0]])

    def test_self_crossing_within_source_part_keeps_its_explicit_vertex_order(self):
        parts = [
            [(-200, 0), (-100, 0)],
            [(-100, 0), (100, 0), (200, 100), (250, 150),
             (200, 150), (250, 100), (300, 150)],
        ]
        self.features["bus", "lines"] = [multipart(parts)]
        self.features["bus", "stops"] = [
            stop(-150, 0, 1, route=1001), stop(300, 150, 2, route=1001),
        ]
        self.assertEqual(self.build()["routes"][0]["path"],
                         [list(p) for p in parts[0] + parts[1][1:]])

    def test_disconnected_multipart_never_bridges_even_submicrometre_gaps(self):
        for gap in (10, .0000001):
            with self.subTest(gap=gap):
                self.features["bus", "lines"] = [multipart([
                    [(-200, 0), (0, 0)], [(gap, 0), (200, 0)],
                ])]
                error = self.gap("disconnected_geometry")
                self.assertEqual((error["route_id"], error["direction"]), (1001, 1))

    def test_simple_multipart_cycle_uses_stop_order_to_set_seam_and_direction(self):
        self.write(self.district, {"origin": ORIGIN, "bounds": [-150, -150, 150, 150]})
        self.features["bus", "lines"] = [multipart([
            [(100, -100), (100, 100)],
            [(-100, 100), (100, 100)],
            [(-100, -100), (-100, 100)],
            [(100, -100), (-100, -100)],
        ])]
        self.features["bus", "stops"] = [
            stop(0, -100, 1, route=1001, stop_id="terminus"),
            stop(100, 0, 2, route=1001),
            stop(0, 100, 3, route=1001),
            stop(0, -100, 4, route=1001, stop_id="terminus"),
        ]
        route = self.build()["routes"][0]
        self.assertEqual(route["path"][0], [0, -100])
        self.assertEqual(route["path"][-1], [0, -100])
        self.assertEqual(route["path"][1], [100, -100])
        self.assertEqual([s["stop_id"] for s in route["stops"]],
                         ["terminus", "stop-2", "stop-3", "terminus"])
        self.assertEqual(route["stops"][0]["distance_m"], 0)
        self.assertAlmostEqual(route["stops"][-1]["distance_m"], 800)
        self.assertTrue(all(a["distance_m"] < b["distance_m"]
                            for a, b in zip(route["stops"], route["stops"][1:])))
        self.assertEqual(route["portals"], [])

        geometry = self.features["bus", "lines"][0]["geometry"]["coordinates"]
        self.features["bus", "lines"][0]["geometry"]["coordinates"] = [
            part[::-1] for part in geometry[::-1]
        ]
        reordered = self.build()["routes"][0]
        self.assertEqual(reordered["path"], route["path"])

        self.features["bus", "stops"] = [
            stop(0, -100, 1, route=1001, stop_id="terminus"),
            stop(0, 100, 2, route=1001),
            stop(100, 0, 3, route=1001),
            stop(0, -100, 4, route=1001, stop_id="terminus"),
        ]
        reverse = self.build()["routes"][0]
        self.assertEqual(reverse["path"], route["path"][::-1])
        self.assertNotEqual(reverse["geometry_reversed"], reordered["geometry_reversed"])

    def test_cycles_require_matching_terminal_and_unambiguous_stop_order(self):
        self.write(self.district, {"origin": ORIGIN, "bounds": [-150, -150, 150, 150]})
        self.features["bus", "lines"] = [multipart([
            [(-100, -100), (100, -100)], [(100, -100), (100, 100)],
            [(100, 100), (-100, 100)], [(-100, 100), (-100, -100)],
        ])]
        self.features["bus", "stops"] = [
            stop(0, -100, 1, route=1001, stop_id="terminus"),
            stop(100, 0, 2, route=1001),
            stop(0, -100, 3, route=1001, stop_id="terminus"),
        ]
        self.gap("ambiguous_direction")
        self.features["bus", "stops"].insert(2, stop(0, 100, 3, route=1001))
        self.features["bus", "stops"][-1]["properties"]["stopSeq"] = 4
        self.features["bus", "stops"][-1]["properties"]["stopId"] = "other"
        self.gap("ambiguous_direction")
        self.features["bus", "stops"][-1] = stop(1, -100, 4, route=1001, stop_id="terminus")
        self.gap("ambiguous_direction")

    def test_closed_linestring_cycle_preserves_district_crossings(self):
        self.features["bus", "lines"] = [line([
            (-100, -20), (100, -20), (100, 20), (-100, 20), (-100, -20),
        ])]
        self.features["bus", "stops"] = [
            stop(-100, -20, 1, stop_id="terminus"),
            stop(100, -20, 2),
            stop(100, 20, 3),
            stop(-100, -20, 4, stop_id="terminus"),
        ]
        route = self.build()["routes"][0]
        self.assertEqual([p["kind"] for p in route["portals"]],
                         ["entry", "exit", "entry", "exit"])
        self.assertEqual(len(route["district_sections"]), 2)
        self.assertAlmostEqual(route["stops"][-1]["distance_m"], 480)

    def test_projection_rounding_does_not_close_open_route(self):
        self.features["bus", "lines"] = [line([
            (-20, -20), (20, -20), (20, 20), (-20, 20), (-20, -20 + 0.0000001),
        ])]
        self.gap("invalid_geometry")

    def test_branching_overlapping_and_interior_junction_parts_are_ambiguous(self):
        fixtures = [
            [[(-200, 0), (0, 0)], [(0, 0), (200, 0)], [(0, 0), (0, 100)]],
            [[(-200, 0), (100, 0)], [(100, 0), (0, 0)]],
            [[(-200, 0), (200, 0)], [(200, 0), (200, 100), (0, 0)]],
            [[(-200, -100), (200, 100)], [(200, 100), (-200, 100)],
             [(-200, 100), (200, -100)], [(200, -100), (-200, -100)]],
        ]
        for parts in fixtures:
            with self.subTest(parts=parts):
                self.features["bus", "lines"] = [multipart(parts)]
                self.gap("ambiguous_geometry")

    def test_outside_excursion_has_separate_sections_and_ordered_portals(self):
        self.features["bus", "lines"][0] = line([
            (-200, 0), (200, 0), (200, 20), (-200, 20),
        ])
        self.features["bus", "stops"] = [stop(-150, 0, 1), stop(-150, 20, 2)]
        route = self.build()["routes"][0]
        self.assertEqual([p["kind"] for p in route["portals"]],
                         ["entry", "exit", "entry", "exit"])
        self.assertEqual(len(route["district_sections"]), 2)

    def test_local_terminus_does_not_invent_boundary_portal(self):
        self.features["bus", "lines"][0] = line([(-200, 0), (0, 0)])
        self.features["bus", "stops"] = [stop(-150, 0, 1), stop(0, 0, 2)]
        route = self.build()["routes"][0]
        self.assertEqual([p["kind"] for p in route["portals"]], ["entry"])
        self.assertTrue(route["stops"][1]["in_district"])

    def test_outside_routes_are_excluded_but_crossing_routes_are_not(self):
        self.features["bus", "lines"].append(line([(-200, 500), (200, 500)], route=2))
        package = self.build()
        self.assertEqual(len(package["routes"]), 1)
        self.assertEqual(package["route_scope"]["kind"], "all_district_routes")
        self.assertEqual(package["route_scope"]["district_route_count"], 1)
        self.assertEqual(package["route_scope"]["included_route_count"], 1)
        self.assertEqual(package["route_scope"]["excluded_routes"], [])

    def test_explicit_route_scope_reports_district_routes_it_excludes(self):
        excluded = multipart([
            [(-200, 20), (0, 20)],
            [(0, 20), (200, 20)],
            [(0, 20), (0, 100)],
        ])
        excluded["properties"]["ROUTE_ID"] = 2
        self.features["bus", "lines"].append(excluded)
        self.features["bus", "stops"] += [
            stop(-150, 20, 1, route=2), stop(150, 20, 2, route=2),
        ]
        self.save()
        manifest = json.loads(self.manifest.read_text())
        manifest["route_scope"] = [{"mode": "bus", "route_id": 1, "direction": 1}]
        manifest["route_exclusion_reasons"] = [{
            "mode": "bus", "route_id": 2, "direction": 1,
            "failure": {
                "code": "ambiguous_geometry",
                "detail": "parts overlap away from shared endpoints",
                "mode": "bus", "route_id": 2, "direction": 1,
            },
        }]
        self.write(self.manifest, manifest)
        package = build(self.manifest, self.district)
        self.assertEqual([(r["route_id"], r["direction"]) for r in package["routes"]],
                         [(1, 1)])
        self.assertEqual(package["route_scope"], {
            "kind": "explicit",
            "exclusion_reason_basis": "first_strict_validation_error_per_route",
            "selected_routes": [{"mode": "bus", "route_id": 1, "direction": 1}],
            "district_route_count": 2,
            "included_route_count": 1,
            "excluded_routes": [{
                "mode": "bus", "route_id": 2, "direction": 1,
                "failure": {
                    "code": "ambiguous_geometry",
                    "detail": "parts overlap away from shared endpoints",
                },
            }],
        })

    def test_explicit_route_scope_must_be_nonempty_unique_and_in_district(self):
        for scope, code in (
            ([], "invalid_route_scope"),
            ([{"mode": "bus", "route_id": 1, "direction": 1},
              {"mode": "bus", "route_id": 1, "direction": 1}], "invalid_route_scope"),
            ([{"mode": "bus", "route_id": 99, "direction": 1}],
             "route_scope_not_in_district"),
        ):
            with self.subTest(scope=scope):
                self.save()
                manifest = json.loads(self.manifest.read_text())
                manifest["route_scope"] = scope
                self.write(self.manifest, manifest)
                with self.assertRaises(DataGapError) as raised:
                    build(self.manifest, self.district)
                self.assertEqual(raised.exception.gaps[0]["code"], code)

    def test_exclusion_reason_report_must_cover_only_excluded_routes(self):
        self.features["bus", "lines"].append(line([(-200, 20), (200, 20)], route=2))
        self.features["bus", "stops"] += [
            stop(-150, 20, 1, route=2), stop(150, 20, 2, route=2),
        ]
        self.save()
        manifest = json.loads(self.manifest.read_text())
        manifest["route_scope"] = [{"mode": "bus", "route_id": 1, "direction": 1}]
        manifest["route_exclusion_reasons"] = []
        self.write(self.manifest, manifest)
        with self.assertRaises(DataGapError) as raised:
            build(self.manifest, self.district)
        self.assertEqual(raised.exception.gaps[0]["code"],
                         "route_exclusion_report_mismatch")

    def test_missing_and_duplicate_geometry_are_explicit(self):
        original = copy.deepcopy(self.features)
        self.features["bus", "lines"] = []
        self.features["bus", "stops"][0] = stop(0, 0, 2)
        self.gap("missing_route_geometry")
        self.features = original
        self.features["bus", "lines"] *= 2
        self.gap("ambiguous_route_geometry")

    def test_missing_stops_and_sequence_holes_are_explicit(self):
        self.features["bus", "stops"] = []
        self.gap("missing_stops")
        self.features["bus", "stops"] = [stop(-150, 0, 1), stop(150, 0, 3)]
        self.gap("missing_stop_sequence")

    def test_repeated_stop_id_preserves_distinct_occurrences(self):
        self.features["bus", "stops"] = [
            stop(-150, 0, 1, stop_id="shared"), stop(150, 0, 2, stop_id="shared"),
        ]
        self.assertEqual([s["stop_id"] for s in self.build()["routes"][0]["stops"]],
                         ["shared", "shared"])

    def test_duplicate_stop_sequences_are_not_deduplicated(self):
        self.features["bus", "stops"][0]["properties"]["stopSeq"] = 1
        self.gap("ambiguous_stop_sequence")

    def test_matching_does_not_coerce_identifiers_or_guess_directions(self):
        for field in ("routeId", "routeSeq"):
            with self.subTest(field=field):
                original = copy.deepcopy(self.features)
                for feature in self.features["bus", "stops"]:
                    feature["properties"][field] = "1"
                self.gap("missing_stops")
                self.features = original

    def test_over_100m_outlier_even_outside_district_is_a_data_gap(self):
        self.features["bus", "stops"][0] = stop(150, 101, 2)
        gap = self.gap("stop_outlier")
        self.assertEqual((gap["mode"], gap["route_id"], gap["stop_sequence"]), ("bus", 1, 2))
        self.assertGreater(gap["distance_m"], 100)
        for offset in (99, 100):
            with self.subTest(offset=offset):
                self.features["bus", "stops"][0] = stop(150, offset, 2)
                self.assertAlmostEqual(self.build()["routes"][0]["stops"][1]["offset_m"],
                                       offset)

    def test_nonmonotone_stop_locations_and_ambiguous_direction_fail(self):
        self.features["bus", "stops"] = [
            stop(-150, 0, 1), stop(150, 0, 2), stop(0, 0, 3),
        ]
        self.gap("stop_order_geometry_mismatch")
        self.features["bus", "stops"] = [stop(0, 0, 1)]
        self.gap("ambiguous_direction")

    def test_overlapping_line_segments_do_not_guess_stop_occurrence(self):
        self.features["bus", "lines"][0] = line([(-200, 0), (200, 0), (-100, 0)])
        self.features["bus", "stops"] = [stop(0, 0, 1), stop(150, 0, 2)]
        gap = self.gap("ambiguous_stop_position")
        self.assertEqual(gap["stop_sequence"], 1)

    def test_full_stop_order_resolves_only_one_equal_nearest_projection_sequence(self):
        self.write(self.district, {"origin": ORIGIN, "bounds": [-300, -300, 300, 300]})
        self.features["bus", "lines"][0] = line([
            (-200, 0), (200, 0), (200, 100), (-200, 0), (0, 0), (200, 0),
        ])
        self.features["bus", "stops"] = [
            stop(-150, 0, 1), stop(0, 0, 2), stop(200, 100, 3), stop(150, 0, 4),
        ]
        route = self.build()["routes"][0]
        self.assertEqual([round(stop["distance_m"], 3) for stop in route["stops"]],
                         [50, 200, 500, 1262.311])

    def test_full_stop_order_does_not_resolve_multiple_valid_projection_sequences(self):
        self.write(self.district, {"origin": ORIGIN, "bounds": [-300, -300, 300, 300]})
        self.features["bus", "lines"][0] = line([
            (-200, 0), (200, 0), (200, 100), (-200, 0), (0, 0), (200, 0),
        ])
        self.features["bus", "stops"] = [stop(-150, 0, 1), stop(0, 0, 2), stop(150, 0, 3)]
        gap = self.gap("ambiguous_stop_position")
        self.assertEqual(gap["stop_sequence"], 1)

    def test_full_stop_order_can_uniquely_select_reverse_line_direction(self):
        self.write(self.district, {"origin": ORIGIN, "bounds": [-300, -300, 300, 300]})
        self.features["bus", "lines"][0] = line([
            (-200, 0), (200, 0), (200, 100), (-200, 0), (0, 0), (200, 0),
        ])
        self.features["bus", "stops"] = [
            stop(150, 0, 1), stop(200, 100, 2), stop(0, 0, 3), stop(-150, 0, 4),
        ]
        route = self.build()["routes"][0]
        self.assertTrue(route["geometry_reversed"])
        self.assertTrue(all(first["distance_m"] < second["distance_m"]
                            for first, second in zip(route["stops"], route["stops"][1:])))

    def test_null_empty_and_invalid_geometry_fail(self):
        original = copy.deepcopy(self.features)
        cases = [
            (None, "missing_geometry"),
            ({"type": "MultiLineString", "coordinates": []}, "missing_geometry"),
            ({"type": "MultiLineString", "coordinates": [[]]}, "missing_geometry"),
            ({"type": "MultiLineString", "coordinates": [[[114, 22], [114, 22]]]},
             "invalid_geometry"),
            ({"type": "LineString", "coordinates": [[0, 0], [0, 0]]}, "invalid_geometry"),
            ({"type": "LineString", "coordinates": [[114, float("nan")], [114, 22]]},
             "invalid_coordinates"),
        ]
        for geometry, expected in cases:
            with self.subTest(code=expected):
                self.features = copy.deepcopy(original)
                self.features["bus", "lines"][0]["geometry"] = geometry
                self.gap(expected)
        self.features = original
        self.features["bus", "stops"][0]["geometry"] = None
        self.gap("missing_geometry")

    def test_empty_district_selection_is_not_a_valid_package(self):
        self.features["bus", "lines"] = []
        self.features["bus", "stops"] = []
        self.gap("no_district_routes")

    def test_boundary_overlap_tangent_and_endpoint_are_explicit(self):
        cases = [
            [(-200, -50), (200, -50)],
            [(-200, -200), (0, -50), (200, -200)],
            [(-50, 0), (200, 0)],
        ]
        for points in cases:
            with self.subTest(points=points):
                self.features["bus", "lines"] = [line(points)]
                self.features["bus", "stops"] = [
                    stop(*points[0], 1), stop(*points[-1], 2),
                ]
                self.gap("ambiguous_boundary")

    def test_invalid_provenance_fields_crs_and_red_minibus_are_rejected(self):
        original = copy.deepcopy(self.sources)
        for field, value, code in [
            ("url", "https://example.com/feed", "unofficial_source_url"),
            ("path", "https://static.data.gov.hk/feed", "local_path_required"),
            ("retrieved_at", "2026-12-02", "invalid_source_date"),
            ("source_date", "", "invalid_source_date"),
            ("fields", {"route_id": "ROUTE_ID"}, "missing_field_mapping"),
            ("mode", "red-minibus", "invalid_source_set"),
        ]:
            with self.subTest(field=field):
                self.sources = copy.deepcopy(original)
                self.sources[0][field] = value
                self.gap(code)
        self.sources = original
        self.save()
        path = self.root / "bus-lines.geojson"
        data = json.loads(path.read_text())
        data["crs"] = {"type": "name", "properties": {"name": "EPSG:2326"}}
        self.write(path, data)
        with self.assertRaisesRegex(DataGapError, "unsupported_crs"):
            build(self.manifest, self.district)

    def test_cli_writes_package_and_failure_preserves_existing_output_and_inputs(self):
        output = self.root / "package.json"
        args = [str(self.manifest), str(self.district), str(output)]
        self.assertEqual(main(args), 0)
        retained = output.read_bytes()
        self.assertEqual(json.loads(retained)["schema_version"], 1)
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(main([str(self.manifest), str(self.district), str(self.manifest)]), 1)
        self.assertEqual(json.loads(errors.getvalue())["errors"][0]["code"],
                         "output_overwrites_input")
        self.features["bus", "stops"] = []
        self.save()
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(main(args), 1)
        self.assertEqual(json.loads(errors.getvalue())["errors"][0]["code"], "missing_stops")
        self.assertEqual(output.read_bytes(), retained)


if __name__ == "__main__":
    unittest.main()
