import hashlib
import json
import math
import struct
import unittest
from copy import deepcopy
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from building_models import apply_building_models
from roads import RoadMap
from tools.prepare_building_models import IDENTITY, close_surface_splits, decode_tile, fit_height, subtract_prism


ROOT = Path(__file__).resolve().parents[1]


def triangle_tile(nodes=None, position_count=3):
    binary = struct.pack("<9f3H", 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 1, 2)
    gltf = {
        "asset": {"version": "2.0"}, "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 36},
                        {"buffer": 0, "byteOffset": 36, "byteLength": 6}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": position_count, "type": "VEC3"},
                      {"bufferView": 1, "componentType": 5123, "count": 3, "type": "SCALAR"}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "nodes": nodes or [{"mesh": 0}], "scenes": [{"nodes": [0]}], "scene": 0,
    }
    text = json.dumps(gltf).encode()
    text += b" " * (-len(text) % 4)
    binary += b"\0" * (-len(binary) % 4)
    glb = (struct.pack("<4sII", b"glTF", 2, 28 + len(text) + len(binary))
           + struct.pack("<II", len(text), 0x4E4F534A) + text
           + struct.pack("<II", len(binary), 0x004E4942) + binary)
    return struct.pack("<4s6I", b"b3dm", 1, 28 + len(glb), 0, 0, 0, 0) + glb


class BuildingModelTests(unittest.TestCase):
    def test_curved_surface_refinement_closes_shared_edge_height_cracks(self):
        a, b, c, d, midpoint = (0, 0), (2, 0), (0, 2), (2, -2), (1, 0)
        def height(xy):
            return xy[0] ** 2 + xy[1] ** 2
        triangles = [[[*p, height(p)] for p in face]
                     for face in ((a, midpoint, c), (midpoint, b, c), (b, a, d))]
        closed = close_surface_splits(triangles, {(a, b): midpoint}, height)
        seam_heights = []
        for p, q, r in closed:
            if not Polygon([v[:2] for v in (p, q, r)]).covers(Point(midpoint)):
                continue
            denominator = (q[1]-r[1])*(p[0]-r[0]) + (r[0]-q[0])*(p[1]-r[1])
            u = ((q[1]-r[1])*(midpoint[0]-r[0]) + (r[0]-q[0])*(midpoint[1]-r[1])) / denominator
            v = ((r[1]-p[1])*(midpoint[0]-r[0]) + (p[0]-r[0])*(midpoint[1]-r[1])) / denominator
            seam_heights.append(u*p[2] + v*q[2] + (1-u-v)*r[2])
        self.assertGreaterEqual(len(seam_heights), 2)
        for value in seam_heights:
            self.assertAlmostEqual(value, height(midpoint))

    def test_podium_meets_runtime_road_profiles_without_roof_intrusions(self):
        package = json.loads((ROOT / "data/building-models.json").read_bytes())
        model = next(f["building"]["model"] for f in package["features"]
                     if f["building"]["model_id"].endswith("R0_721"))
        vertices = list(zip(model["positions"][0::3], model["positions"][2::3], model["positions"][1::3]))
        tops = []
        for i in range(0, len(model["indices"]), 3):
            a, b, c = [vertices[j] for j in model["indices"][i:i + 3]]
            if (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0]) < -1e-8:
                tops.append((Polygon([p[:2] for p in (a, b, c)]), a, b, c))
        roads = RoadMap(ROOT / "data/district.json")
        checked = 0
        for edge in roads.edges.values():
            if edge.wrongway or edge.way not in (114389325, 101515906, 101515889, 185084430):
                continue
            a, b = roads.nodes[edge.a], roads.nodes[edge.b]
            for t in (.1, .25, .5, .75, .9):
                xy = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
                heights = []
                for polygon, p, q, r in tops:
                    if not polygon.covers(Point(xy)):
                        continue
                    denominator = (q[1]-r[1])*(p[0]-r[0]) + (r[0]-q[0])*(p[1]-r[1])
                    u = ((q[1]-r[1])*(xy[0]-r[0]) + (r[0]-q[0])*(xy[1]-r[1])) / denominator
                    v = ((r[1]-p[1])*(xy[0]-r[0]) + (p[0]-r[0])*(xy[1]-r[1])) / denominator
                    heights.append(u*p[2] + v*q[2] + (1-u-v)*r[2])
                if not heights:
                    continue
                gap = roads.surface(edge, xy, 0)["height"] + .08 - max(heights)
                self.assertGreaterEqual(gap, -.002, (edge.id, xy, gap))
                self.assertLess(gap, .05, (edge.id, xy, gap))
                checked += 1
        self.assertGreater(checked, 80)

    def test_park_avenue_open_platform_does_not_cover_road_surfaces(self):
        package = json.loads((ROOT / "data/building-models.json").read_bytes())
        platform = next(f["building"] for f in package["features"] if f["building"]["model_id"].endswith("R0_742"))
        model = platform["model"]
        vertices = [model["positions"][i:i + 3] for i in range(0, len(model["positions"]), 3)]
        tops, top_vertices = [], set()
        for i in range(0, len(model["indices"]), 3):
            a, b, c = [vertices[j] for j in model["indices"][i:i + 3]]
            if (b[2] - a[2]) * (c[0] - a[0]) - (b[0] - a[0]) * (c[2] - a[2]) > 1e-10:
                tops.append(Polygon([(p[0], p[2]) for p in (a, b, c)]))
                top_vertices.update(tuple(p) for p in (a, b, c))
        surface = unary_union(tops)
        roads = RoadMap(ROOT / "data/district.json")
        seen = set()
        boundary_points, voids = [], []
        for edge in roads.edges.values():
            key = (edge.way, *sorted((edge.a, edge.b)))
            if key in seen or edge.tunnel not in ("no", "", "0", "building_passage"):
                continue
            seen.add(key)
            line = LineString([roads.nodes[edge.a], roads.nodes[edge.b]])
            if line.distance(surface) > 32:
                continue
            voids.append(line.buffer(roads.radius(edge) + .06, cap_style="square"))
            self.assertLess(surface.intersection(line.buffer(roads.radius(edge), cap_style="square")).area, .001)
            if edge.name == "Hoi Ting Road" and int(edge.layer) == 0:
                for vertex in top_vertices:
                    xy = (vertex[0], vertex[2])
                    if abs(line.distance(Point(xy)) - roads.radius(edge)) < .08:
                        boundary_points.append((vertex[1], roads.surface(edge, xy, 0)["height"] + .08))
        self.assertEqual(platform.get("visual_type"), "platform")
        self.assertTrue(boundary_points, "the filled platform must actually reach ground-level Hoi Ting Road")
        for height, road_height in boundary_points:
            self.assertAlmostEqual(height, road_height, delta=.04)
        voids.extend(Polygon(shape["points"]) for shape in roads.document["backdrop"]
                     if shape["kind"] == "park" and int(shape.get("layer", 0)) > 0)
        allowed_voids = unary_union(voids)
        for polygon in getattr(surface, "geoms", [surface]):
            for hole in polygon.interiors:
                unfilled = Polygon(hole).difference(surface).difference(allowed_voids)
                self.assertLess(unfilled.area, .005,
                                "the open platform must not contain unfilled interior gaps")

    def test_tile_and_node_transforms_are_applied_before_y_up_conversion(self):
        transform = list(IDENTITY)
        transform[12:15] = [10, 20, 30]
        triangles = decode_tile(triangle_tile([{"mesh": 0, "translation": [2, 3, 4]}]), transform)
        self.assertEqual(triangles, [[[12, 16, 33], [13, 16, 33], [12, 16, 34]]])

    def test_invalid_model_length_and_out_of_bounds_accessors_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "length"):
            decode_tile(triangle_tile()[:-1], IDENTITY)
        with self.assertRaisesRegex(ValueError, "Accessor exceeds"):
            decode_tile(triangle_tile(position_count=4), IDENTITY)

    def test_height_fit_preserves_tower_height_above_the_podium(self):
        alignment = {"source_ground": 5.8, "source_deck": 21.5, "ground": 7, "deck": 13}
        self.assertAlmostEqual(fit_height(5.8, alignment), 7)
        self.assertAlmostEqual(fit_height(21.5, alignment), 13)
        self.assertAlmostEqual(fit_height(154.8, alignment) - fit_height(23.2, alignment), 131.6)
        self.assertTrue(math.isfinite(fit_height(4.8, alignment)))

    def test_road_prism_cuts_vertical_walls_but_keeps_the_overhead_roof(self):
        planes = [(1, 0, 0, 1), (-1, 0, 0, 1), (0, 1, 0, 1),
                  (0, -1, 0, 1), (0, 0, -1, 12.2)]
        wall = [[0, -2, 7], [0, 2, 7], [0, 0, 13]]
        pieces = subtract_prism(wall, planes)
        self.assertTrue(pieces)
        self.assertTrue(all(not (-.99 < sum(p[1] for p in triangle) / 3 < .99
                                 and sum(p[2] for p in triangle) / 3 < 12.19)
                            for triangle in pieces))
        roof = [[0, -2, 13], [0, 2, 13], [2, 0, 13]]
        self.assertEqual(subtract_prism(roof, planes), [roof])

    def test_reference_installation_preserves_roads_and_original_2d_footprints(self):
        document = json.loads((ROOT / "data/district.json").read_bytes())
        document["elevation"] = json.loads((ROOT / "data/elevation.json").read_bytes())
        before = deepcopy(document)
        apply_building_models(document, ROOT / "data")
        for key in before:
            if key not in ("backdrop", "elevation"):
                self.assertEqual(document[key], before[key])
        for key in before["elevation"]:
            if key != "buildings":
                self.assertEqual(document["elevation"][key], before["elevation"][key])
        osm = [{k: v for k, v in shape.items() if k != "model_replaced"}
               for shape in document["backdrop"] if not shape.get("model_reference")]
        self.assertEqual(osm, before["backdrop"])
        package = json.loads((ROOT / "data/building-models.json").read_bytes())
        replaced = {i for f in package["features"] for i in f["replaces"]}
        self.assertEqual({i for i, shape in enumerate(document["backdrop"]) if shape.get("model_replaced")}, replaced)
        self.assertEqual(sum("model" in b for b in document["elevation"]["buildings"]), len(package["features"]))

    def test_reference_accepts_equivalent_input_line_endings(self):
        document = json.loads((ROOT / "data/district.json").read_bytes())
        document["elevation"] = json.loads((ROOT / "data/elevation.json").read_bytes())
        package = json.loads((ROOT / "data/building-models.json").read_bytes())
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for name, key in (("district.json", "district_sha256"),
                              ("elevation.json", "elevation_sha256"),
                              ("road-widths.json", "widths_sha256")):
                data = (ROOT / "data" / name).read_bytes()
                (directory / name).write_bytes(data)
                package[key] = hashlib.sha256(data).hexdigest()
            widths = (directory / "road-widths.json").read_bytes().replace(b"\r\n", b"\n")
            for expected, actual in ((widths, widths.replace(b"\n", b"\r\n")),
                                     (widths.replace(b"\n", b"\r\n"), widths)):
                package["widths_sha256"] = hashlib.sha256(expected).hexdigest()
                (directory / "road-widths.json").write_bytes(actual)
                (directory / "building-models.json").write_text(json.dumps(package), encoding="utf-8")
                with self.subTest(expected_crlf=b"\r\n" in expected):
                    apply_building_models(deepcopy(document), directory)

    def test_stale_and_invalid_references_fail_before_changing_the_map(self):
        document = json.loads((ROOT / "data/district.json").read_bytes())
        document["elevation"] = json.loads((ROOT / "data/elevation.json").read_bytes())
        original = deepcopy(document)
        package = json.loads((ROOT / "data/building-models.json").read_bytes())
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for name in ("district.json", "elevation.json", "road-widths.json"):
                copyfile(ROOT / "data" / name, directory / name)
            for failure in ("stale", "indices", "nonfinite", "footprint", "duplicate"):
                invalid = deepcopy(package)
                if failure == "stale":
                    invalid["elevation_sha256"] = "outdated"
                elif failure == "indices":
                    model = invalid["features"][0]["building"]["model"]
                    model["indices"][0] = len(model["positions"]) // 3
                elif failure == "nonfinite":
                    invalid["features"][0]["building"]["model"]["positions"][0] = float("nan")
                elif failure == "footprint":
                    invalid["features"][0]["points"][0] = [-20000, -20000]
                else:
                    index = next(i for f in package["features"] for i in f["replaces"])
                    invalid["features"][0]["replaces"] = [index]
                (directory / "building-models.json").write_text(json.dumps(invalid), encoding="utf-8")
                with self.subTest(failure=failure), self.assertRaises(ValueError):
                    apply_building_models(document, directory)
                self.assertEqual(document, original)
