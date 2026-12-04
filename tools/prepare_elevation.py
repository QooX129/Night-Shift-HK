"""Build a small offline district package; never mistake a DTM for bare earth."""

import argparse
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import urllib.request
import zlib

ROOT = Path(__file__).resolve().parents[1]
DTM_URL = "https://www.landsd.gov.hk/landsd_psi_data/SMO/data/Whole_HK_DTM_5m.zip"
DTM_PAGE = "https://data.gov.hk/en-data/dataset/hk-landsd-openmap-5m-grid-dtm"
TERMS = "https://portal.csdi.gov.hk/csdi-webpage/apidoc/3d-spatial-data-api"


def request(start, end):
    req = urllib.request.Request(DTM_URL, headers={"Range": f"bytes={start}-{end}"})
    response = urllib.request.urlopen(req, timeout=120)
    if response.status != 206:
        response.close()
        raise ValueError("Server must support range requests; refusing unbounded download")
    return response


def district_dtm(document):
    """Stream one 28 MB compressed ASC; retain only district rows, not whole HK."""
    import struct
    from pyproj import Transformer
    with request(0, 255) as response:
        header = response.read(256)
    if header[:4] != b"PK\x03\x04":
        raise ValueError("Unexpected DTM archive")
    fields = struct.unpack_from("<4s5H3L2H", header)
    method, compressed = fields[3], fields[7]
    offset = 30 + fields[9] + fields[10]
    if method != 8 or compressed > 40_000_000:
        raise ValueError("Unexpected archive size/compression")
    lonlat = Transformer.from_crs(4326, 2326, always_xy=True)
    lat, lon = document["origin"]
    sx, sy = 111320 * math.cos(math.radians(lat)), 111320
    left, top, right, bottom = document["bounds"]
    corners = [lonlat.transform(lon + x / sx, lat - y / sy)
               for x in (left - 30, right + 30) for y in (top - 30, bottom + 30)]
    xmin, xmax = min(p[0] for p in corners), max(p[0] for p in corners)
    ymin, ymax = min(p[1] for p in corners), max(p[1] for p in corners)
    decoder, pending, metadata, rows = zlib.decompressobj(-15), b"", {}, []
    row_index = 0
    digest = hashlib.sha256()
    with request(offset, offset + compressed - 1) as response:
        while chunk := response.read(65536):
            digest.update(chunk)
            pending += decoder.decompress(chunk)
            lines = pending.split(b"\n")
            pending = lines.pop()
            for line in lines:
                if len(metadata) < 6:
                    key, value = line.split()
                    metadata[key.decode().lower()] = float(value)
                    continue
                cell = metadata["cellsize"]
                y = metadata["yllcorner"] + (metadata["nrows"] - row_index - .5) * cell
                if ymin <= y <= ymax:
                    first = max(0, math.floor((xmin - metadata["xllcorner"]) / cell))
                    last = min(int(metadata["ncols"]) - 1, math.ceil((xmax - metadata["xllcorner"]) / cell))
                    values = line.split()
                    rows.append([float(v) for v in values[first:last + 1]])
                    if len(rows) == 1:
                        x0, y0 = metadata["xllcorner"] + (first + .5) * cell, y
                row_index += 1
    if not rows or any(len(r) != len(rows[0]) for r in rows):
        raise ValueError("No complete district DTM")
    # Resample HK1980 grid to the game's metric coordinate system, retaining datum.
    origin, spacing = [left, top], 10
    width, height = math.ceil((right - left) / spacing) + 1, math.ceil((bottom - top) / spacing) + 1
    result = []
    for j in range(height):
        for i in range(width):
            east, north = lonlat.transform(lon + (left + i * spacing) / sx, lat - (top + j * spacing) / sy)
            col, row = round((east - x0) / cell), round((y0 - north) / cell)
            value = rows[max(0, min(len(rows) - 1, row))][max(0, min(len(rows[0]) - 1, col))]
            if value == metadata["nodata_value"]:
                raise ValueError("DTM has missing data in district")
            result.append(value)
    return {"origin": origin, "spacing": spacing, "width": width, "height": height,
            "values": result, "source_grid_m": cell, "compressed_sha256": digest.hexdigest()}


def sample(grid, point):
    x = max(0, min(grid["width"] - 1, (point[0] - grid["origin"][0]) / grid["spacing"]))
    y = max(0, min(grid["height"] - 1, (point[1] - grid["origin"][1]) / grid["spacing"]))
    i, j = min(int(x), grid["width"] - 2), min(int(y), grid["height"] - 2)
    u, v = x - i, y - j
    a, b = j * grid["width"] + i, (j + 1) * grid["width"] + i
    values = grid["values"]
    return ((1 - u) * values[a] + u * values[a + 1]) * (1 - v) + ((1 - u) * values[b] + u * values[b + 1]) * v


def reconstruct_ground_beneath_parks(grid, backdrop):
    raised = [shape["points"] for shape in backdrop
              if shape["kind"] == "park" and int(shape.get("layer", "0")) > 0]
    if not raised:
        return grid
    width, height, spacing = grid["width"], grid["height"], grid["spacing"]
    ox, oy = grid["origin"]
    covered = set()
    for polygon in raised:
        left, right = min(p[0] for p in polygon), max(p[0] for p in polygon)
        top, bottom = min(p[1] for p in polygon), max(p[1] for p in polygon)
        for j in range(max(0, math.floor((top - oy) / spacing) - 1),
                       min(height - 1, math.ceil((bottom - oy) / spacing) + 1) + 1):
            y = oy + j * spacing
            for i in range(max(0, math.floor((left - ox) / spacing) - 1),
                           min(width - 1, math.ceil((right - ox) / spacing) + 1) + 1):
                x = ox + i * spacing
                inside = False
                near = False
                for a, b in zip(polygon, polygon[1:] + polygon[:1]):
                    if (a[1] > y) != (b[1] > y) and x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]:
                        inside = not inside
                    dx, dy = b[0] - a[0], b[1] - a[1]
                    length2 = dx * dx + dy * dy
                    if length2:
                        t = max(0, min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / length2))
                        near |= math.hypot(x - a[0] - t * dx, y - a[1] - t * dy) <= spacing
                if inside or near:
                    covered.add((i, j))
    values = list(grid["values"])
    max_radius = math.hypot(width, height)
    for i, j in covered:
        radius = max(1, math.ceil(80 / spacing))
        while True:
            samples = [grid["values"][y * width + x]
                       for y in range(max(0, j - radius), min(height, j + radius + 1))
                       for x in range(max(0, i - radius), min(width, i + radius + 1))
                       if (x, y) not in covered and (x - i) ** 2 + (y - j) ** 2 <= radius ** 2]
            if len(samples) >= 5:
                break
            if radius >= max_radius:
                raise ValueError("Insufficient terrain outside elevated parks to estimate ground")
            radius = min(math.ceil(max_radius), radius * 2)
        samples.sort()
        values[j * width + i] = min(values[j * width + i], samples[len(samples) // 5])
    return {**grid, "values": values}


def building_height(tags):
    try:
        height = float(tags.get("height", "").removesuffix(" m"))
        if 2 <= height <= 500:
            return height, "osm-tagged-height-not-survey-verified"
    except ValueError:
        pass
    try:
        levels = float(tags.get("building:levels", ""))
        if 1 <= levels <= 150:
            return round(levels * 3.2, 2), "estimated-levels-times-3.2m"
    except ValueError:
        pass
    return 18, "estimated-default-18m"


def building_min_height(tags):
    for key, multiplier in (("min_height", 1), ("building:min_level", 3.2)):
        try:
            value = float(tags.get(key, "").removesuffix(" m"))
            if math.isfinite(value) and 0 <= value <= 500:
                return round(value * multiplier, 2)
        except ValueError:
            pass
    return 0


def road_layer_offset(edge):
    try:
        layer = int(edge["layer"])
    except (TypeError, ValueError):
        layer = 0
    bridge = edge["bridge"] not in ("no", "0", "")
    tunnel = edge["tunnel"] not in ("no", "0", "", "building_passage")
    if bridge:
        return max(1, layer) * 6
    if tunnel:
        return min(-1, layer) * 6
    return layer * 6


def validated_seed_grid(seed, seed_district, document):
    if (seed["map_version"] != seed_district["version"]
            or seed_district["origin"] != document["origin"]
            or seed_district["bounds"] != document["bounds"]):
        raise ValueError("DTM seed is stale or covers a different district")
    grid = seed["dtm"]
    width, height, spacing = grid["width"], grid["height"], grid["spacing"]
    x, y = grid["origin"]
    left, top, right, bottom = document["bounds"]
    if (type(width) is not int or type(height) is not int or width < 2 or height < 2
            or not isinstance(spacing, (int, float)) or not math.isfinite(spacing)
            or spacing <= 0 or len(grid["values"]) != width * height
            or any(not isinstance(value, (int, float)) or not math.isfinite(value)
                   for value in grid["values"])
            or not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (x, y))
            or x > left or y > top or x + (width - 1) * spacing < right
            or y + (height - 1) * spacing < bottom):
        raise ValueError("DTM seed grid does not cover the district")
    return grid


def road_node_heights(document, ground):
    nodes = document["nodes"]
    boundary = set(document.get("boundary_nodes", {}))
    incident = {n: [] for n in nodes if n not in boundary}
    leaf_edges = {}
    normal_edges = []
    for edge in document["edges"]:
        a, b = edge["a"], edge["b"]
        synthetic = {a, b} & boundary
        if synthetic:
            if len(synthetic) != 1:
                raise ValueError("A boundary edge must have one original endpoint")
            leaf = next(iter(synthetic))
            inner = b if a == leaf else a
            previous = leaf_edges.setdefault(leaf, (inner, edge))
            if (previous[0] != inner or
                    any(previous[1][key] != edge[key]
                        for key in ("way", "layer", "bridge", "tunnel"))):
                raise ValueError("A boundary node must be a single-source leaf")
        else:
            normal_edges.append(edge)
            incident[a].append(edge)
            incident[b].append(edge)
    if set(leaf_edges) != boundary or any(not edges for edges in incident.values()):
        raise ValueError("Road node has no valid original or boundary edge")
    heights = {
        n: sample(ground, nodes[n]) + sum(road_layer_offset(e) for e in edges) / len(edges)
        for n, edges in incident.items()
    }
    for _ in range(200):
        changed = False
        for edge in normal_edges:
            a, b = edge["a"], edge["b"]
            limit = math.dist(nodes[a], nodes[b]) * .12
            if heights[a] > heights[b] + limit:
                heights[a], changed = heights[b] + limit, True
            elif heights[b] > heights[a] + limit:
                heights[b], changed = heights[a] + limit, True
        if not changed:
            break
    for leaf, (inner, edge) in leaf_edges.items():
        if not any(all(candidate[key] == edge[key]
                       for key in ("way", "layer", "bridge", "tunnel"))
                   for candidate in incident[inner]):
            raise ValueError("Boundary edge has no same-way original continuation")
        estimate = sample(ground, nodes[leaf]) + road_layer_offset(edge)
        limit = math.dist(nodes[inner], nodes[leaf]) * .12
        heights[leaf] = max(heights[inner] - limit, min(heights[inner] + limit, estimate))
    return heights


def build(refresh=False, *, directory=None, source_path=None, dtm_seed=None):
    directory = Path(directory) if directory is not None else ROOT / "data"
    source_path = Path(source_path) if source_path is not None else ROOT / "data/source.osm.json"
    document = json.loads((directory / "district.json").read_text())
    cache = directory / "elevation.json"
    seed_hash = None
    if dtm_seed is not None:
        if refresh:
            raise ValueError("A DTM seed cannot be combined with refresh")
        seed_path = Path(dtm_seed)
        seed_bytes = seed_path.read_bytes()
        seed = json.loads(seed_bytes)
        seed_district = json.loads(seed_path.with_name("district.json").read_bytes())
        grid = validated_seed_grid(seed, seed_district, document)
        seed_hash = hashlib.sha256(seed_bytes).hexdigest()
    else:
        grid = district_dtm(document) if refresh or not cache.exists() else json.loads(cache.read_text())["dtm"]
    # DTM includes decks and vegetation. A smoothed local lower envelope is an
    # explicitly estimated ground surface, not another claimed measurement.
    ground = {**grid, "values": []}
    for j in range(grid["height"]):
        for i in range(grid["width"]):
            values = [grid["values"][y * grid["width"] + x]
                      for y in range(max(0, j - 3), min(grid["height"], j + 4))
                      for x in range(max(0, i - 3), min(grid["width"], i + 4))]
            ground["values"].append(round(sorted(values)[len(values) // 5], 2))
    ground = reconstruct_ground_beneath_parks(ground, document["backdrop"])
    source = json.loads(source_path.read_text())
    if "boundary_nodes" in document:
        if __package__:
            from .prepare_lanes import prepare as prepare_lane_facts
        else:
            from prepare_lanes import prepare as prepare_lane_facts
        prepare_lane_facts(source, document)
    heights = road_node_heights(document, ground)
    osm_nodes = {e["id"]: e for e in source["elements"] if e["type"] == "node"}
    lat, lon = document["origin"]
    sx = 111320 * math.cos(math.radians(lat))
    footprints = {}
    for e in source["elements"]:
        if e["type"] != "way" or "building" not in e.get("tags", {}):
            continue
        points = [[round((osm_nodes[n]["lon"] - lon) * sx, 2),
                   round((lat - osm_nodes[n]["lat"]) * 111320, 2)] for n in e["nodes"]]
        tags = e["tags"]
        use = next((tags[key] for key in ("amenity", "tourism", "shop", "office") if tags.get(key)), None)
        footprints[json.dumps(points, separators=(",", ":"))] = (
            e["id"], *building_height(tags), tags.get("building"), use, building_min_height(tags),
            tags.get("layer", "0"), tags.get("temporary") == "yes", tags.get("building:prefabricated") == "yes")
    buildings = []
    for index, footprint in enumerate(document["backdrop"]):
        if footprint["kind"] != "building":
            continue
        osm_id, height, quality, building_type, building_use, min_height, building_layer, temporary, prefabricated = footprints.get(
            json.dumps(footprint["points"], separators=(",", ":")),
            (None, 18, "estimated-default-18m", None, None, 0, "0", False, False))
        if min_height >= height:
            raise ValueError(f"Building {osm_id} minimum height {min_height} is not below total height {height}")
        buildings.append({"index": index, "osm_way": osm_id, "height": height, "quality": quality,
                          "base": round(sample(ground, footprint["points"][0]), 3),
                          "building_type": building_type, "building_use": building_use,
                          "min_height": min_height, "building_layer": building_layer,
                          "temporary": temporary, "prefabricated": prefabricated})
    package = {
        "schema": 1, "map_version": document["version"], "built": dt.datetime.now(dt.timezone.utc).isoformat(),
        "datum": "Hong Kong Principal Datum (DTM); road/building bases estimated in same datum",
        "dtm": grid, "terrain": ground, "node_heights": {n: round(z, 6) for n, z in heights.items()},
        "buildings": buildings,
        "road_quality": "estimated-ground-envelope-reconstructed-under-raised-parks-plus-6m-per-OSM-layer-grade-limited",
        "max_grade": .12, "pilot": {"status": "topology-only; heights estimated, not survey verified"},
        "sources": [
            {"name": "Lands Department, HKSAR Government", "url": DTM_URL, "description": DTM_PAGE,
             "terms": "https://data.gov.hk/en/terms-and-conditions",
             "copyright": "© Hong Kong SAR Government, Lands Department; DATA.GOV.HK", "accuracy_m": 5,
             "warning": "5m DTM includes elevated roads/bridges and vegetation. NOT bare earth."},
            {"name": "OpenStreetMap contributors", "license": "ODbL-1.0",
             "timestamp": document.get("source_timestamp"),
             "warning": "Layer/bridge/tunnel and height tags are not survey measurements."},
        ],
    }
    if seed_hash:
        package["dtm_seed_sha256"] = seed_hash
    if document.get("boundary_nodes"):
        package["boundary_node_quality"] = (
            "estimated DTM and OSM layer, grade-clamped to the rebuilt "
            "same-way interior node; not surveyed"
        )
    cache.write_text(json.dumps(package, separators=(",", ":")), encoding="utf-8")
    print(f"Packaged {len(grid['values'])} district DTM samples, {len(heights)} road nodes, {len(buildings)} buildings")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="Stream up to 40 MB official compressed DTM, retain district only")
    parser.add_argument("--district-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--source", type=Path, default=ROOT / "data/source.osm.json")
    parser.add_argument("--dtm-seed", type=Path, help="Reuse a matching district elevation DTM")
    args = parser.parse_args()
    build(args.refresh, directory=args.district_dir, source_path=args.source, dtm_seed=args.dtm_seed)
