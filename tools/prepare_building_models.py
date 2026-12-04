"""Prepare bounded, untextured LandsD building reference geometry offline."""

import argparse
import datetime as dt
import hashlib
import itertools
import json
import math
from pathlib import Path
import struct
import urllib.request
from urllib.parse import parse_qs, urljoin, urlsplit

from pyproj import Transformer
from shapely import STRtree, constrained_delaunay_triangles
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import nearest_points, polygonize, triangulate, unary_union

from roads import RoadMap, project
from .prepare_elevation import sample
from .prepare_pilot import URL, accessor

ROOT = Path(__file__).resolve().parents[1]
TERMS = "https://portal.csdi.gov.hk/csdi-webpage/apidoc/3d-spatial-data-api"
IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
DEFAULT_BOUNDS = (22.3153, 114.1615, 22.3178, 114.1635)
MAX_PACKAGE_BYTES = 2_000_000


def multiply(a, b):
    return [sum(a[row + k * 4] * b[k + col * 4] for k in range(4))
            for col in range(4) for row in range(4)]


def transform_point(matrix, point):
    return [sum(matrix[row + k * 4] * point[k] for k in range(3)) + matrix[row + 12]
            for row in range(3)]


def node_transform(node):
    if "matrix" in node:
        if any(key in node for key in ("translation", "rotation", "scale")):
            raise ValueError("Model node mixes matrix and TRS transforms")
        return node["matrix"]
    x, y, z, w = node.get("rotation", [0, 0, 0, 1])
    if abs(x * x + y * y + z * z + w * w - 1) > .001:
        raise ValueError("Model node has an invalid rotation")
    matrix = [1 - 2 * (y*y + z*z), 2 * (x*y + z*w), 2 * (x*z - y*w), 0,
              2 * (x*y - z*w), 1 - 2 * (x*x + z*z), 2 * (y*z + x*w), 0,
              2 * (x*z + y*w), 2 * (y*z - x*w), 1 - 2 * (x*x + y*y), 0,
              0, 0, 0, 1]
    for col, scale in enumerate(node.get("scale", [1, 1, 1])):
        for row in range(3):
            matrix[row + col * 4] *= scale
    matrix[12:15] = node.get("translation", [0, 0, 0])
    return matrix


def decode_tile(raw, tile_transform):
    if len(raw) < 28:
        raise ValueError("Invalid b3dm length")
    magic, version, length, feature_json, feature_binary, batch_json, batch_binary = struct.unpack_from("<4s6I", raw)
    if magic != b"b3dm" or version != 1 or length != len(raw):
        raise ValueError("Invalid b3dm header or length")
    feature = json.loads(raw[28:28 + feature_json]) if feature_json else {}
    offset = 28 + feature_json + feature_binary + batch_json + batch_binary
    if offset + 12 > len(raw):
        raise ValueError("Missing GLB header")
    magic, version, length = struct.unpack_from("<4sII", raw, offset)
    if magic != b"glTF" or version != 2 or offset + length != len(raw):
        raise ValueError("Invalid GLB header or length")
    chunks = {}
    cursor = offset + 12
    while cursor < len(raw):
        if cursor + 8 > len(raw):
            raise ValueError("Truncated GLB chunk")
        length, kind = struct.unpack_from("<II", raw, cursor)
        if cursor + 8 + length > len(raw) or kind in chunks:
            raise ValueError("Invalid GLB chunk length or duplicate")
        chunks[kind] = raw[cursor + 8:cursor + 8 + length]
        cursor += 8 + length
    gltf, binary = json.loads(chunks[0x4E4F534A]), chunks[0x004E4942]
    if set(gltf.get("extensionsRequired", [])) - {"KHR_texture_basisu"}:
        raise ValueError("Required model extensions are unsupported")
    if len(gltf["buffers"]) != 1 or "uri" in gltf["buffers"][0]:
        raise ValueError("External model buffers are unsupported")
    rtc = feature.get("RTC_CENTER", [0, 0, 0])
    translation = list(IDENTITY)
    translation[12:15] = rtc
    tile_transform = multiply(tile_transform, translation)
    triangles = []

    def visit(index, parent, ancestors):
        if index in ancestors:
            raise ValueError("Model node hierarchy contains a cycle")
        node = gltf["nodes"][index]
        matrix = multiply(parent, node_transform(node))
        if "mesh" in node:
            for primitive in gltf["meshes"][node["mesh"]]["primitives"]:
                if primitive.get("mode", 4) != 4:
                    raise ValueError("Only triangle models are supported")
                points = []
                for point in accessor(gltf, binary, primitive["attributes"]["POSITION"]):
                    x, y, z = transform_point(matrix, point)
                    points.append(transform_point(tile_transform, [x, -z, y]))
                indices = ([v[0] for v in accessor(gltf, binary, primitive["indices"])]
                           if "indices" in primitive else list(range(len(points))))
                if len(indices) % 3 or any(i < 0 or i >= len(points) for i in indices):
                    raise ValueError("Invalid model triangle indices")
                triangles.extend([[points[j] for j in indices[i:i+3]] for i in range(0, len(indices), 3)])
        for child in node.get("children", []):
            visit(child, matrix, ancestors | {index})

    for node in gltf["scenes"][gltf.get("scene", 0)]["nodes"]:
        visit(node, IDENTITY, set())
    if not triangles or not all(math.isfinite(v) for t in triangles for p in t for v in p):
        raise ValueError("Model contains no finite geometry")
    return triangles


class Source:
    def __init__(self, cache, expected=None):
        self.cache = cache
        self.cache.mkdir(parents=True, exist_ok=True)
        self.expected = expected
        # The existing importer uses the access example published in the API documentation.
        self.key = parse_qs(urlsplit(URL).query)["key"][0]
        self.bytes = 0
        self.requests = 0
        self.provenance = {}

    def read(self, url):
        self.requests += 1
        if self.requests > 160:
            raise ValueError("Official model request budget exceeded")
        if urlsplit(url).netloc != "data.map.gov.hk":
            raise ValueError("Unexpected official model host")
        if self.expected is not None and url not in self.expected:
            raise ValueError("Official model source is absent from the pinned manifest")
        path = self.cache / (hashlib.sha256(url.encode()).hexdigest() + Path(urlsplit(url).path).suffix)
        limit = 8_000_000 if path.suffix == ".json" else 5_000_000
        if path.exists():
            raw = path.read_bytes()
        else:
            with urllib.request.urlopen(url + "?key=" + self.key, timeout=60) as response:
                raw = response.read(limit + 1)
            if len(raw) > limit:
                raise ValueError("Official model resource exceeds size budget")
            path.write_bytes(raw)
        self.bytes += len(raw)
        if len(raw) > limit or self.bytes > 32_000_000:
            raise ValueError("Official model download budget exceeded")
        digest = hashlib.sha256(raw).hexdigest()
        if self.expected is not None and digest != self.expected[url]:
            raise ValueError("Official model source hash differs from the pinned manifest")
        self.provenance[url] = {"url": url, "sha256": digest, "bytes": len(raw)}
        return raw


def discover(source, bounds, kind):
    convert = Transformer.from_crs(4978, 4979, always_xy=True)
    south, west, north, east = bounds
    results = []
    visited = set()

    def intersects(tile, matrix):
        volume = tile["boundingVolume"]
        if "region" in volume:
            left, bottom, right, top = map(math.degrees, volume["region"][:4])
        elif "box" in volume:
            box = volume["box"]
            points = [convert.transform(*transform_point(matrix, [
                box[j] + sum(signs[k] * box[3 + k * 3 + j] for k in range(3)) for j in range(3)]))
                for signs in itertools.product((-1, 1), repeat=3)]
            left, right = min(p[0] for p in points), max(p[0] for p in points)
            bottom, top = min(p[1] for p in points), max(p[1] for p in points)
        else:
            raise ValueError("Unsupported official tile bounding volume")
        return left <= east and right >= west and bottom <= north and top >= south

    def walk(tile, base, parent):
        matrix = multiply(parent, tile.get("transform", IDENTITY))
        if not intersects(tile, matrix):
            return
        uri = tile.get("content", {}).get("uri")
        children = tile.get("children", [])
        if uri and uri.endswith(".json"):
            url = urljoin(base, uri)
            if url in visited:
                raise ValueError("Duplicate/cyclic official tileset")
            visited.add(url)
            document = json.loads(source.read(url))
            if document.get("asset", {}).get("gltfUpAxis", "Y") != "Y":
                raise ValueError("Unsupported official model up axis")
            walk(document["root"], url, matrix)
        elif children:
            for child in children:
                walk(child, base, matrix)
        elif uri:
            results.append((urljoin(base, uri), matrix))

    url = f"https://data.map.gov.hk/api/3d-data/3dsd/WGS84/{kind}/tileset.json"
    document = json.loads(source.read(url))
    if document.get("asset", {}).get("gltfUpAxis", "Y") != "Y":
        raise ValueError("Unsupported official model up axis")
    walk(document["root"], url, IDENTITY)
    return results


def footprint(triangles):
    polygons = [Polygon([p[:2] for p in triangle]) for triangle in triangles]
    return unary_union([p for p in polygons if p.area > .001])


def polygon_planes(polygon):
    points = list(polygon.exterior.coords)
    sign = 1 if polygon.exterior.is_ccw else -1
    return [(-sign * (b[1]-a[1]), sign * (b[0]-a[0]), 0,
             sign * ((b[1]-a[1])*a[0] - (b[0]-a[0])*a[1]))
            for a, b in zip(points, points[1:])]


def fit_height(height, alignment):
    ground, deck = alignment["source_ground"], alignment["source_deck"]
    if not deck > ground or not alignment["deck"] > alignment["ground"]:
        raise ValueError("Invalid visual model height alignment")
    if height >= deck:
        return alignment["deck"] + height - deck
    return alignment["ground"] + max(0, height - ground) * (
        alignment["deck"] - alignment["ground"]) / (deck - ground)


def fit_podium_point(point, alignment, roads, edges):
    total, weighted, covered = 1.0, alignment["deck"], []
    for edge in edges:
        _, distance, _ = project(point[:2], roads.nodes[edge.a], roads.nodes[edge.b])
        gap = max(0, distance - roads.radius(edge))
        if gap >= 30:
            continue
        target = roads.surface(edge, point[:2], 0)["height"] + .06
        if gap < 1e-7:
            covered.append(target)
        else:
            weight = ((30 - gap) / gap) ** 2
            total += weight
            weighted += weight * target
    deck = min(covered) if covered else weighted / total
    ground = min(alignment["ground"], deck - .8)
    return [point[0], point[1], min(deck, fit_height(point[2], {**alignment, "ground": ground, "deck": deck}))]


def close_surface_splits(triangles, splits, height):
    # Propagate shared-edge refinement so curved surfaces cannot leave height cracks.
    pending, result = list(triangles), []
    while pending:
        triangle = pending.pop()
        for i in range(3):
            a, b, c = triangle[i], triangle[(i + 1) % 3], triangle[(i + 2) % 3]
            midpoint = splits.get(tuple(sorted((tuple(a[:2]), tuple(b[:2])))))
            if midpoint is not None:
                m = [*midpoint, height(midpoint)]
                pending.extend([[a, m, c], [m, b, c]])
                break
        else:
            result.append(triangle)
    return result


def fit_podium_geometry(area, alignment, roads, edges):
    area = area.buffer(.02).buffer(-.02).simplify(.05, preserve_topology=True)
    regions, result = [], []
    remaining = area
    for edge in edges:
        corridor = LineString([roads.nodes[edge.a], roads.nodes[edge.b]]).buffer(
            roads.radius(edge) + .05, cap_style="flat").buffer(.001, join_style="mitre")
        region = remaining.intersection(corridor)
        regions.append((region, edge))
        remaining = remaining.difference(corridor)
    regions.append((remaining, None))
    def roof(edge, xy):
        return (roads.surface(edge, xy, 0)["height"] + .06 if edge else
                fit_podium_point([*xy, alignment["source_deck"]], alignment, roads, edges)[2])
    for region, edge in regions:
        def height(xy):
            return roof(edge, xy)
        for polygon in getattr(region, "geoms", [region]):
            if polygon.geom_type != "Polygon" or polygon.is_empty:
                continue
            faces = [list(t.exterior.coords)[:3] for t in constrained_delaunay_triangles(polygon).geoms]
            pending, tops, splits = list(faces), [], {}
            while pending:
                a, b, c = pending.pop()
                length, a, b, c = max(((math.dist(a, b), a, b, c), (math.dist(b, c), b, c, a),
                                      (math.dist(c, a), c, a, b)), key=lambda p: p[0])
                midpoint = [(a[i] + b[i]) / 2 for i in range(2)]
                center = [(a[i] + b[i] + c[i]) / 3 for i in range(2)]
                error = max(abs(height(midpoint) - (height(a) + height(b)) / 2),
                            abs(height(center) - (height(a) + height(b) + height(c)) / 3))
                if error > (.01 if edge else .1):
                    if length < .001:
                        raise ValueError(f"Discontinuous podium surface at {midpoint}")
                    splits[tuple(sorted((tuple(a), tuple(b))))] = midpoint
                    pending.extend([[a, midpoint, c], [midpoint, b, c]])
                    continue
                top = [[*p, height(p)] for p in (a, b, c)]
                if Polygon([a, b, c]).exterior.is_ccw:
                    top.reverse()
                tops.append(top)
            tops = close_surface_splits(tops, splits, height)
            floor = min(alignment["ground"], min(p[2] for t in tops for p in t) - .8)
            result.extend(tops)
            for face in faces:
                if not Polygon(face).exterior.is_ccw:
                    face.reverse()
                result.append([[*p, floor] for p in face])
            polygon = orient(polygon)
            for ring in [polygon.exterior, *polygon.interiors]:
                for a, b in zip(ring.coords, list(ring.coords)[1:]):
                    segments = [(a, b)]
                    while segments:
                        p, q = segments.pop()
                        mid = [(p[k] + q[k]) / 2 for k in range(2)]
                        if abs(height(mid) - (height(p) + height(q)) / 2) > .02 and math.dist(p, q) > .001:
                            segments.extend([(p, mid), (mid, q)])
                            continue
                        length = math.dist(p, q)
                        offset = [(q[1] - p[1]) * .002 / length, (p[0] - q[0]) * .002 / length]
                        outside = Point(mid[0] + offset[0], mid[1] + offset[1])
                        neighbor = next(((other, owner) for other, owner in regions
                                         if other is not region and other.covers(outside)), None)
                        lower = [min(height(v), roof(neighbor[1], v)) if neighbor else floor for v in (p, q)]
                        if max(height(p) - lower[0], height(q) - lower[1]) < .02:
                            continue
                        result.extend([[[*p, lower[0]], [*p, height(p)], [*q, height(q)]],
                                       [[*p, lower[0]], [*q, height(q)], [*q, lower[1]]]])
    return result


def open_platform(model, alignment, roads, models, parks):
    parts = getattr(model["footprint"], "geoms", [model["footprint"]])
    area = unary_union([Polygon(p.exterior) for p in parts]).difference(parks)
    edges, corridors, seen = [], [], set()
    for edge in roads.edges.values():
        key = (edge.way, *sorted((edge.a, edge.b)))
        if key in seen or edge.tunnel not in ("no", "", "0", "building_passage"):
            continue
        seen.add(key)
        line = LineString([roads.nodes[edge.a], roads.nodes[edge.b]])
        if line.distance(area) > 32:
            continue
        corridors.append(line.buffer(roads.radius(edge) + .05, cap_style="square"))
        if edge.name == "Hoi Ting Road" and int(edge.layer) == 0:
            edges.append(edge)
    if not edges:
        raise ValueError("Park Avenue platform has no adjacent ground-level Hoi Ting Road")
    nearest_edge = min(edges, key=lambda e: LineString([roads.nodes[e.a], roads.nodes[e.b]]).distance(area)
                       - roads.radius(e))
    road_side = LineString([roads.nodes[nearest_edge.a], roads.nodes[nearest_edge.b]]).buffer(
        roads.radius(nearest_edge) + .05, cap_style="square")
    start, end = nearest_points(area, road_side)
    apron = LineString([start, end]).buffer(roads.radius(nearest_edge), cap_style="square")
    occupied = unary_union([m["footprint"] for m in models if m is not model and not m["tower"]])
    apron = apron.difference(occupied).difference(parks)
    area = area.union(apron)
    model["footprint"] = area
    transition = unary_union([LineString([roads.nodes[e.a], roads.nodes[e.b]]).buffer(roads.radius(e) + 30)
                              for e in edges])
    area = area.difference(unary_union(corridors)).simplify(.005, preserve_topology=True)
    if area.is_empty:
        raise ValueError("Road footprints removed the entire Park Avenue platform")
    anchors = unary_union([tower["source_footprint"].convex_hull for tower in models if tower["tower"]
                           and tower["source_footprint"].intersects(model["source_footprint"])])
    base = fit_height(min(p[2] for t in model["triangles"] for p in t), alignment)
    roof = fit_height(max(p[2] for t in model["triangles"] for p in t), alignment)
    cache = {}

    def height(xy):
        xy = tuple(xy)
        if xy not in cache:
            anchor_distance = anchors.distance(Point(xy)) if not anchors.is_empty else 3
            if anchor_distance < 1e-7:
                cache[xy] = roof
                return roof
            nearest_gap = 30
            total, weighted = 1.0, roof
            for edge in edges:
                _, distance, _ = project(xy, roads.nodes[edge.a], roads.nodes[edge.b])
                gap = max(0, distance - roads.radius(edge) - .05)
                nearest_gap = min(nearest_gap, gap)
                if gap >= 30:
                    continue
                target = roads.surface(edge, xy, 0)["height"] + .08
                if gap < 1e-7:
                    cache[xy] = target
                    return target
                weight = ((30 - gap) / gap) ** 2
                total += weight
                weighted += weight * target
            t = anchor_distance / (anchor_distance + nearest_gap)
            protection = t * t * (3 - 2 * t)
            cache[xy] = roof + protection * (weighted / total - roof)
        return cache[xy]

    triangles, bottom_faces = [], []
    polygons = list(area.geoms) if area.geom_type == "MultiPolygon" else [area]
    surfaces = []
    for region in [area.difference(anchors), area.intersection(anchors)]:
        surfaces.extend(p for p in getattr(region, "geoms", [region])
                        if p.geom_type == "Polygon" and not p.is_empty)
    for polygon in polygons:
        bottom_faces.extend(list(triangle.exterior.coords)[:3]
                            for triangle in constrained_delaunay_triangles(polygon).geoms)
    for polygon in surfaces:
        tops, splits = [], {}
        pending = [list(triangle.exterior.coords)[:3]
                   for triangle in constrained_delaunay_triangles(polygon).geoms]
        while pending:
            a, b, c = pending.pop()
            length, a, b, c = max(((math.dist(a, b), a, b, c), (math.dist(b, c), b, c, a),
                                   (math.dist(c, a), c, a, b)), key=lambda item: item[0])
            midpoint = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            center = ((a[0] + b[0] + c[0]) / 3, (a[1] + b[1] + c[1]) / 3)
            error = max(abs(height(midpoint) - (height(a) + height(b)) / 2),
                        abs(height(center) - (height(a) + height(b) + height(c)) / 3))
            if (length > 12 and Polygon([a, b, c]).intersects(transition)) or error > .05:
                splits[tuple(sorted((tuple(a), tuple(b))))] = midpoint
                pending.extend([[a, midpoint, c], [midpoint, b, c]])
                continue
            top = [[p[0], p[1], height(p)] for p in (a, b, c)]
            if (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) > 0:
                top.reverse()
            tops.append(top)
        triangles.extend(close_surface_splits(tops, splits, height))
    floor = min(base, min(cache.values()) - .8)
    for face in bottom_faces:
        a, b, c = face
        if (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) < 0:
            face = list(reversed(face))
        triangles.append([[p[0], p[1], floor] for p in face])
    for polygon in polygons:
        polygon = orient(polygon)
        for ring in [polygon.exterior, *polygon.interiors]:
            for a, b in zip(ring.coords, list(ring.coords)[1:]):
                steps = max(1, math.ceil(math.dist(a, b) / .5)) if LineString([a, b]).intersects(transition) else 1
                for i in range(steps):
                    p, q = [[a[k] + (b[k] - a[k]) * t / steps for k in range(2)] for t in (i, i + 1)]
                    upper = [[v[0], v[1], height(v)] for v in (p, q)]
                    lower = [[v[0], v[1], floor] for v in upper]
                    triangles.extend([[lower[0], upper[0], upper[1]], [lower[0], upper[1], lower[1]]])
    return triangles


def subtract_prism(triangle, planes):
    if any(all(a*p[0] + b*p[1] + c*p[2] + d < 0 for p in triangle) for a, b, c, d in planes):
        return [triangle]
    polygon = triangle
    outside = []
    for a, b, c, d in planes:
        inside_part, outside_part = [], []
        for p, q in zip(polygon, polygon[1:] + polygon[:1]):
            dp, dq = a*p[0] + b*p[1] + c*p[2] + d, a*q[0] + b*q[1] + c*q[2] + d
            (inside_part if dp >= 0 else outside_part).append(p)
            if (dp >= 0) != (dq >= 0):
                point = [p[i] + (q[i] - p[i]) * dp / (dp - dq) for i in range(3)]
                inside_part.append(point)
                outside_part.append(point)
        if len(outside_part) >= 3:
            outside.extend([[outside_part[0], outside_part[i], outside_part[i+1]]
                            for i in range(1, len(outside_part) - 1)])
        polygon = inside_part
        if len(polygon) < 3:
            break
    return outside


def road_clearances(document, elevation, widths):
    corridors = []
    seen = set()
    for edge in document["edges"]:
        a, b = document["nodes"][edge["a"]], document["nodes"][edge["b"]]
        key = ":".join(map(str, (edge["way"], *sorted((edge["a"], edge["b"])))))
        if key in seen or int(edge["layer"]) != 0 or edge["bridge"] not in ("no", "0", ""):
            continue
        if edge["tunnel"] not in ("no", "0", "", "building_passage"):
            continue
        seen.add(key)
        radius = widths["values"][key]["width"] / 2 + .1
        length = math.dist(a, b)
        dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        ceiling = max(elevation["node_heights"][edge["a"]], elevation["node_heights"][edge["b"]]) + 5.2
        planes = [(dx, dy, 0, radius - dx*a[0] - dy*a[1]),
                  (-dx, -dy, 0, length + radius + dx*a[0] + dy*a[1]),
                  (-dy, dx, 0, radius + dy*a[0] - dx*a[1]),
                  (dy, -dx, 0, radius - dy*a[0] + dx*a[1]), (0, 0, -1, ceiling)]
        corridors.append((LineString([a, b]).buffer(radius, cap_style="square"), planes))
    return corridors


def pack_geometry(triangles, precision=2):
    vertices, indices, lookup = [], [], {}
    for triangle in triangles:
        points = [tuple(round(v, precision) for v in (p[0], p[2], p[1])) for p in triangle]
        a, b, c = points
        cross = [(b[1]-a[1])*(c[2]-a[2]) - (b[2]-a[2])*(c[1]-a[1]),
                 (b[2]-a[2])*(c[0]-a[0]) - (b[0]-a[0])*(c[2]-a[2]),
                 (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0])]
        if sum(v*v for v in cross) < 1e-8:
            continue
        for point in points:
            if point not in lookup:
                lookup[point] = len(vertices) // 3
                vertices.extend(point)
            indices.append(lookup[point])
    return {"positions": vertices, "indices": indices}


def add_foundations(features, roads, elevation, parks):
    def triangles(feature):
        model = feature["building"]["model"]
        vertices = list(zip(model["positions"][0::3], model["positions"][2::3], model["positions"][1::3]))
        return [[vertices[j] for j in model["indices"][i:i + 3]] for i in range(0, len(model["indices"]), 3)]
    low_models = [t for f in features if f["building"]["height"] < 30 for t in triangles(f)]
    ground_edges = [e for e in roads.edges.values() if not e.wrongway and int(e.layer) == 0
                    and e.bridge in ("no", "", "0") and e.tunnel in ("no", "", "0", "building_passage")]
    ground_index = STRtree([LineString([roads.nodes[e.a], roads.nodes[e.b]]).buffer(roads.radius(e) + 12)
                           for e in ground_edges])
    ground_cache = {}
    def ground_height(xy):
        xy = tuple(xy)
        if xy not in ground_cache:
            height = sample(elevation["terrain"], xy)
            for i in ground_index.query(Point(xy)):
                edge = ground_edges[i]
                if project(xy, roads.nodes[edge.a], roads.nodes[edge.b])[1] < roads.radius(edge) + 12:
                    height = min(height, roads.surface(edge, xy, 0)["height"] - .12)
            ground_cache[xy] = height
        return ground_cache[xy]
    corridors = unary_union([LineString([roads.nodes[e.a], roads.nodes[e.b]]).buffer(
        roads.radius(e) + .05, cap_style="square") for e in roads.edges.values()
        if not e.wrongway and e.tunnel in ("no", "", "0", "building_passage")])
    for feature in features:
        building = feature["building"]
        if building["height"] < 30:
            continue
        base = building["base"]
        section, lines = base + .1, []
        for triangle in triangles(feature):
            points = []
            for p, q in zip(triangle, triangle[1:] + triangle[:1]):
                if (p[2] < section) != (q[2] < section):
                    t = (section - p[2]) / (q[2] - p[2])
                    points.append(tuple(round(p[i] + t * (q[i] - p[i]), 6) for i in range(2)))
            if len(points) == 2 and points[0] != points[1]:
                lines.append(LineString(points))
        foot = unary_union(list(polygonize(unary_union(lines))))
        if foot.is_empty:
            raise ValueError(f"No closed lower-wall contour for {building['model_id']}")
        supports = []
        for triangle in low_models:
            a, b, c = triangle
            if ((b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0]) >= -1e-8
                    or max(p[2] for p in triangle) < base - .025):
                continue
            for piece in subtract_prism(triangle, [(0, 0, -1, base - .025)]):
                for band in subtract_prism(piece, [(0, 0, 1, -base - .025)]):
                    polygon = Polygon([p[:2] for p in band])
                    if polygon.area > 1e-8:
                        supports.append(polygon)
        missing = foot.difference(unary_union(supports)).difference(corridors).difference(parks)
        additions = []
        for polygon in getattr(missing, "geoms", [missing]):
            if polygon.geom_type != "Polygon" or polygon.area < .01:
                continue
            polygon = orient(polygon)
            for face in constrained_delaunay_triangles(polygon).geoms:
                points = list(face.exterior.coords)[:3]
                additions.append([[*p, section] for p in reversed(points)])
                additions.append([[*p, min(base, ground_height(p) - .02)] for p in points])
            for ring in [polygon.exterior, *polygon.interiors]:
                for p, q in zip(ring.coords, list(ring.coords)[1:]):
                    a, b = [*p, min(base, ground_height(p) - .02)], [*q, min(base, ground_height(q) - .02)]
                    additions.extend([[a, [*p, section], [*q, section]], [a, [*q, section], b]])
        if additions:
            building["tower_base"] = base
            building["model"] = pack_geometry([*triangles(feature), *additions])
            building["base"] = min(building["model"]["positions"][1::3])
            building["height"] = round(max(building["model"]["positions"][1::3]) - building["base"], 2)
            building["quality"] += "; estimated-foundation-from-lower-wall-contour"


def build(bounds=DEFAULT_BOUNDS, cache=ROOT / ".map-cache" / "landsd", *,
          directory=None, source_seed=None):
    directory = Path(directory) if directory is not None else ROOT / "data"
    document = json.loads((directory / "district.json").read_bytes())
    elevation = json.loads((directory / "elevation.json").read_bytes())
    widths = json.loads((directory / "road-widths.json").read_bytes())
    if elevation.get("map_version") != document["version"] or widths.get("map_version") != document["version"]:
        raise ValueError("Building model inputs are stale")
    expected = None
    if source_seed is not None:
        seed = json.loads(Path(source_seed).read_bytes())
        records = seed.get("sources")
        if (seed.get("schema") != 1 or seed.get("source") != "Hong Kong SAR Government, Lands Department"
                or seed.get("bounds") != list(bounds) or not isinstance(records, list) or not records):
            raise ValueError("Invalid official model source manifest")
        expected = {item["url"]: item["sha256"] for item in records}
        if len(expected) != len(records):
            raise ValueError("Duplicate official model source manifest entries")
    source = Source(cache, expected)
    convert = Transformer.from_crs(4978, 4979, always_xy=True)
    lat0, lon0 = document["origin"]
    sx = 111320 * math.cos(math.radians(lat0))
    models = []
    for kind in ("building", "infrastructure"):
        for url, matrix in discover(source, bounds, kind):
            triangles = []
            for triangle in decode_tile(source.read(url), matrix):
                local = []
                for point in triangle:
                    lon, lat, height = convert.transform(*point)
                    local.append([(lon - lon0) * sx, (lat0 - lat) * 111320, height])
                triangles.append(local)
            heights = [p[2] for t in triangles for p in t]
            models.append({"id": Path(urlsplit(url).path).stem, "kind": kind, "source": url,
                           "triangles": triangles, "footprint": footprint(triangles),
                           "tower": max(heights) - min(heights) > 30})
    if expected is not None and set(source.provenance) != set(expected):
        raise ValueError("Official model source manifest was not fully reproduced")
    # Anchor against the requested roundabout, not against an unrelated tallest roof.
    circle = [edge for edge in document["edges"] if edge["way"] == 114389325]
    if not circle:
        raise ValueError("Mapped Park Avenue roundabout is unavailable")
    points = [document["nodes"][edge["a"]] for edge in circle]
    center_point = Polygon(points).centroid
    center = [center_point.x, center_point.y]
    covering = []
    for model in models:
        if model["kind"] != "building":
            continue
        tops = []
        for point in points:
            heights = []
            for a, b, c in model["triangles"]:
                polygon = Polygon([a[:2], b[:2], c[:2]])
                if polygon.area > .01 and polygon.covers(Point(point)):
                    denominator = (b[1]-c[1])*(a[0]-c[0]) + (c[0]-b[0])*(a[1]-c[1])
                    u = ((b[1]-c[1])*(point[0]-c[0]) + (c[0]-b[0])*(point[1]-c[1])) / denominator
                    v = ((c[1]-a[1])*(point[0]-c[0]) + (a[0]-c[0])*(point[1]-c[1])) / denominator
                    heights.append(u*a[2] + v*b[2] + (1-u-v)*c[2])
            if heights:
                tops.append(max(heights))
        if len(tops) >= len(points) * .8:
            covering.append((model, sorted(tops)[len(tops) // 2]))
    if not covering:
        raise ValueError("Official source has no surface along the roundabout")
    if len(covering) != 1:
        raise ValueError("Ambiguous official roundabout surface")
    ground_model, source_deck = covering[0]
    alignment = {"source_ground": min(p[2] for t in ground_model["triangles"] for p in t),
                 "source_deck": source_deck, "ground": sample(elevation["terrain"], center),
                 "deck": sum(elevation["node_heights"][edge["a"]] for edge in circle) / len(circle),
                 "method": "estimated-piecewise-vertical-fit; tower dimensions retained above deck",
                 "anchor_way": 114389325, "point": [round(v, 3) for v in center]}
    parks = unary_union([Polygon(shape["points"]) for shape in document["backdrop"]
                         if shape["kind"] == "park" and int(shape.get("layer", 0)) > 0])
    park_prisms = [(polygon, polygon_planes(polygon)) for polygon in triangulate(parks)
                   if parks.covers(polygon)]
    excluded = []
    for model in models:
        model["source_footprint"] = model["footprint"]
        if not model["tower"]:
            model["footprint"] = model["footprint"].difference(parks)
        if model["footprint"].is_empty:
            excluded.append({"id": model["id"], "reason": "preserving existing elevated park geometry"})
    models = [m for m in models if not m["footprint"].is_empty]
    metadata = {b["index"]: b for b in elevation["buildings"]}
    replacements = {}
    for index, shape in enumerate(document["backdrop"]):
        if index not in metadata:
            continue
        polygon = Polygon(shape["points"])
        candidates = []
        for model in models:
            if model["kind"] != "building":
                continue
            if (metadata[index]["height"] > 30) != model["tower"]:
                continue
            overlap = model["footprint"].intersection(polygon).area
            if polygon.area and overlap / polygon.area >= .5:
                score = overlap / model["footprint"].union(polygon).area
                candidates.append((score, model["id"]))
        if candidates:
            replacements[index] = max(candidates)[1]
    corridors = road_clearances(document, elevation, widths)
    roads = RoadMap(directory / "district.json")
    podium_edges = [edge for edge in roads.edges.values()
                    if not edge.wrongway and int(edge.layer) > 0
                    and edge.tunnel in ("no", "", "0", "building_passage")
                    and ground_model["source_footprint"].intersects(
                        LineString([roads.nodes[edge.a], roads.nodes[edge.b]]).buffer(roads.radius(edge)))]
    alignment["podium_fit"] = "adjacent elevated roads plus 0.06 m; adaptive 0.01 m surface fit"
    features = []
    for model in models:
        if model["kind"] != "building":
            continue
        platform = model["id"].endswith("+R0_742")
        if platform:
            triangles = open_platform(model, alignment, roads, models, parks)
        elif model is ground_model:
            triangles = fit_podium_geometry(model["footprint"], alignment, roads, podium_edges)
        else:
            triangles = [[[p[0], p[1], fit_height(p[2], alignment)] for p in t] for t in model["triangles"]]
        for corridor, planes in ([] if platform else [*(park_prisms if not model["tower"] else []), *corridors]):
            if not model["source_footprint"].intersects(corridor):
                continue
            clipped = []
            for triangle in triangles:
                xs, ys = zip(*(p[:2] for p in triangle))
                left, top, right, bottom = corridor.bounds
                if max(xs) < left or min(xs) > right or max(ys) < top or min(ys) > bottom:
                    clipped.append(triangle)
                else:
                    clipped.extend(subtract_prism(triangle, planes))
            triangles = clipped
        geometry = pack_geometry(triangles, precision=4 if platform or model is ground_model else 2)
        if not geometry["indices"]:
            raise ValueError(f"Road clearances removed model {model['id']}")
        left, top, right, bottom = model["footprint"].bounds
        if max(right - left, bottom - top) > 512:
            raise ValueError(f"Model {model['id']} exceeds the 512 m streaming footprint budget")
        replaced = [index for index, name in replacements.items() if name == model["id"]]
        building = dict(metadata[replaced[0]]) if replaced else {"building_type": "retail"}
        positions = geometry["positions"]
        base, roof = min(positions[1::3]), max(positions[1::3])
        building.update({"base": base, "height": round(roof - base, 2), "min_height": 0,
                         "quality": "official-model-shape; estimated-vertical-fit-and-road-clearances",
                         "model": geometry, "model_id": model["id"]})
        if platform:
            building["visual_type"] = "platform"
            building["quality"] = "official-footprint; estimated-filled-open-platform-and-ground-road-fit"
        elif model is ground_model:
            building["visual_type"] = "podium"
        building.pop("index", None)
        features.append({"points": [[round(x, 2), round(y, 2)] for x, y in
                                     [(left, top), (right, top), (right, bottom), (left, bottom)]],
                         "kind": "building", "building": building, "replaces": replaced})
    add_foundations(features, roads, elevation, parks)
    package = {"schema": 1, "map_version": document["version"],
               "built": dt.datetime.now(dt.timezone.utc).isoformat(), "bounds": bounds,
               "source": "Hong Kong SAR Government, Lands Department", "terms": TERMS,
               "sources": list(source.provenance.values()), "alignment": alignment,
               "excluded": excluded,
               "district_sha256": hashlib.sha256((directory / "district.json").read_bytes()).hexdigest(),
               "elevation_sha256": hashlib.sha256((directory / "elevation.json").read_bytes()).hexdigest(),
               "widths_sha256": hashlib.sha256((directory / "road-widths.json").read_bytes()).hexdigest(),
               "features": features, "triangles": sum(len(f["building"]["model"]["indices"]) // 3 for f in features)}
    raw = json.dumps(package, separators=(",", ":"), ensure_ascii=False).encode()
    if len(raw) > MAX_PACKAGE_BYTES or package["triangles"] > 20000:
        raise ValueError(f"Prepared building geometry exceeds runtime budget "
                         f"({len(raw)} bytes, {package['triangles']} triangles)")
    output = directory / "building-models.json"
    output.write_bytes(raw)
    print(f"Prepared {len(features)} models, {package['triangles']} triangles, {len(raw)} bytes")
    print(f"Replaced {len(replacements)} OSM extrusions; road heights and physics unchanged")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / ".map-cache" / "landsd")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--source-seed", type=Path, help="Require exact source URLs and hashes from an existing package")
    args = parser.parse_args()
    build(cache=args.cache, directory=args.data_dir, source_seed=args.source_seed)
