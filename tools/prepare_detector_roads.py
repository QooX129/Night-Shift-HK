"""Map offline TD detector locations to named, directed local OSM road ways.

Usage: python -m tools.prepare_detector_roads DETECTORS.geojson [DISTRICT.json]

Input must be a retained WGS84 GeoJSON export of the TD detector-location
layer. This tool is offline and does not read or download traffic measurements.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]
DATASET_URL = "https://data.gov.hk/en-data/dataset/hk-td-sm_4-traffic-data-strategic-major-roads"
LAYER_URL = (
    "https://portal.csdi.gov.hk/server/rest/services/common/"
    "td_rcd_1671693191724_92214/FeatureServer/0"
)
METADATA_URL = (
    "https://portal.csdi.gov.hk/csdi-webpage/metadata/"
    "td_rcd_1671693191724_92214/html"
)

MAX_MATCH_DISTANCE_M = 25
MAX_DIRECTION_DIFFERENCE_DEG = 30
WAY_AMBIGUITY_MARGIN_M = 8
EDGE_AMBIGUITY_MARGIN_M = 2
DIRECTION_BEARINGS = {
    "north": 0,
    "north east": 45,
    "east": 90,
    "south east": 135,
    "south": 180,
    "south west": 225,
    "west": 270,
    "north west": 315,
}
REQUIRED_PROPERTIES = {"OBJECTID", "AID_ID_Number", "Road_EN", "Direction"}


class DataGap(ValueError):
    """Source or district data cannot support a safe mapping."""


def _finite_numbers(values, length, label):
    try:
        valid = (
            isinstance(values, (list, tuple))
            and len(values) == length
            and all(
                not isinstance(value, bool)
                and isinstance(value, (int, float))
                and math.isfinite(value)
                for value in values
            )
        )
    except OverflowError:
        valid = False
    if not valid:
        raise DataGap(f"invalid {label}")


def _project(coordinates, origin):
    _finite_numbers(coordinates, 2, "point coordinates")
    lon, lat = coordinates
    if not -180 <= lon <= 180 or not -90 <= lat <= 90:
        raise DataGap("point coordinates outside WGS84 bounds")
    return (
        (lon - origin[1]) * 111_320 * math.cos(math.radians(origin[0])),
        (origin[0] - lat) * 111_320,
    )


def _direction(value):
    if not isinstance(value, str):
        return None
    return DIRECTION_BEARINGS.get(re.sub(r"\s+", " ", value.strip()).casefold())


def _road_label(value):
    prefix = re.split(r"\s+near\s+", value, maxsplit=1, flags=re.IGNORECASE)[0]
    return re.sub(r"\s+", " ", prefix).strip().casefold()


def _angle_difference(a, b):
    return abs((a - b + 180) % 360 - 180)


def _road_index(district):
    nodes, edges = district.get("nodes"), district.get("edges")
    if not isinstance(nodes, dict) or not isinstance(edges, list):
        raise DataGap("district must contain nodes and edges")
    indexed = {}
    seen = set()
    for edge in edges:
        if not isinstance(edge, dict):
            raise DataGap("invalid district edge")
        edge_id, start, end, way = (edge.get(key) for key in ("id", "a", "b", "way"))
        if (not isinstance(edge_id, str) or edge_id in seen
                or not isinstance(start, str) or not isinstance(end, str)
                or start not in nodes or end not in nodes
                or isinstance(way, bool) or not isinstance(way, (str, int))):
            raise DataGap(f"district edge has invalid id, way, or endpoint: {edge_id!r}")
        seen.add(edge_id)
        name = edge.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        a, b = nodes[start], nodes[end]
        _finite_numbers(a, 2, f"node {start}")
        _finite_numbers(b, 2, f"node {end}")
        dx, dy = b[0] - a[0], b[1] - a[1]
        length_squared = dx * dx + dy * dy
        if length_squared <= 0:
            raise DataGap(f"district edge has zero-length geometry: {edge_id}")
        indexed.setdefault(re.sub(r"\s+", " ", name.strip()).casefold(), []).append(
            (edge_id, way, a, b, dx, dy, length_squared)
        )
    return indexed


def _project_to_edge(point, edge):
    edge_id, way, a, _, dx, dy, length_squared = edge
    fraction = max(
        0,
        min(1, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / length_squared),
    )
    nearest = (a[0] + fraction * dx, a[1] + fraction * dy)
    bearing = math.degrees(math.atan2(dx, -dy)) % 360
    return {
        "edge_id": edge_id,
        "way_id": way,
        "distance_m": math.dist(point, nearest),
        "fraction": fraction,
        "bearing_deg": bearing,
    }


def prepare(source, district):
    """Return unique directed-way associations and explicit data gaps."""
    if not isinstance(source, dict) or source.get("type") != "FeatureCollection":
        raise DataGap("source must be a GeoJSON FeatureCollection")
    crs = source.get("crs")
    if crs is not None:
        props = crs.get("properties") if isinstance(crs, dict) else None
        name = props.get("name") if isinstance(props, dict) else None
        if name not in {
            "EPSG:4326",
            "urn:ogc:def:crs:EPSG::4326",
            "urn:ogc:def:crs:OGC:1.3:CRS84",
        }:
            raise DataGap("source CRS must be WGS84/CRS84")
    if not isinstance(district, dict):
        raise DataGap("invalid district")
    origin, bounds = district.get("origin"), district.get("bounds")
    _finite_numbers(origin, 2, "district origin")
    _finite_numbers(bounds, 4, "district bounds")
    if (not -90 < origin[0] < 90 or not -180 <= origin[1] <= 180
            or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]):
        raise DataGap("invalid district origin or bounds")

    features = source.get("features")
    if not isinstance(features, list):
        raise DataGap("source features must be a list")
    roads = _road_index(district)
    seen = {"OBJECTID": set(), "AID_ID_Number": set()}
    records = []
    counts = {"matched": 0, "ambiguous": 0, "unmatched": 0, "outside_bounds": 0}
    segment_ambiguous = 0
    reasons = {}

    def unmatched(reason, candidates=()):
        reasons[reason] = reasons.get(reason, 0) + 1
        return {
            "status": "unmatched",
            "reason": reason,
            "candidates": list(candidates),
        }

    for index, feature in enumerate(features):
        context = f"feature {index}"
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise DataGap(f"{context}: invalid GeoJSON feature")
        properties = feature.get("properties")
        missing = REQUIRED_PROPERTIES - properties.keys() if isinstance(properties, dict) else REQUIRED_PROPERTIES
        if missing:
            raise DataGap(f"{context}: missing properties {sorted(missing)}")
        for key in seen:
            value = properties[key]
            if (isinstance(value, bool) or not isinstance(value, (str, int))
                    or value == "" or value in seen[key]):
                raise DataGap(f"{context}: missing, invalid, or duplicate {key}")
            seen[key].add(value)
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict) or geometry.get("type") != "Point":
            raise DataGap(f"{context}: point geometry required")
        try:
            point = _project(geometry.get("coordinates"), origin)
        except DataGap as error:
            raise DataGap(f"{context}: {error}") from error
        if not (bounds[0] <= point[0] <= bounds[2] and bounds[1] <= point[1] <= bounds[3]):
            counts["outside_bounds"] += 1
            continue

        direction = _direction(properties["Direction"])
        label = properties["Road_EN"]
        if direction is None:
            match = unmatched("unsupported_direction")
        elif not isinstance(label, str) or not label.strip():
            match = unmatched("missing_road_name")
        else:
            road_candidates = roads.get(_road_label(label), [])
            geometry_candidates = [
                _project_to_edge(point, edge)
                for edge in road_candidates
            ]
            nearby = [
                candidate for candidate in geometry_candidates
                if candidate["distance_m"] <= MAX_MATCH_DISTANCE_M
            ]
            aligned = [
                candidate for candidate in nearby
                if _angle_difference(candidate["bearing_deg"], direction)
                <= MAX_DIRECTION_DIFFERENCE_DEG
            ]
            by_way = {}
            for candidate in aligned:
                way_id = candidate["way_id"]
                if way_id not in by_way or (
                    candidate["distance_m"], candidate["edge_id"]
                ) < (
                    by_way[way_id]["distance_m"], by_way[way_id]["edge_id"]
                ):
                    by_way[way_id] = candidate
            way_candidates = sorted(
                by_way.values(),
                key=lambda candidate: (
                    candidate["distance_m"], str(candidate["way_id"]), candidate["edge_id"]
                ),
            )
            if not road_candidates:
                match = unmatched("no_same_name_road")
            elif not nearby:
                match = unmatched("no_road_within_distance")
            elif not aligned:
                match = unmatched(
                    "direction_mismatch",
                    [
                        {key: candidate[key] for key in ("edge_id", "way_id", "distance_m", "bearing_deg")}
                        for candidate in sorted(nearby, key=lambda item: item["distance_m"])[:5]
                    ],
                )
            elif (len(way_candidates) > 1
                  and way_candidates[1]["distance_m"] - way_candidates[0]["distance_m"]
                  < WAY_AMBIGUITY_MARGIN_M):
                counts["ambiguous"] += 1
                match = {
                    "status": "ambiguous",
                    "reason": "competing_directed_ways_within_margin",
                    "candidates": [
                        {
                            "way_id": candidate["way_id"],
                            "edge_id": candidate["edge_id"],
                            "distance_m": candidate["distance_m"],
                            "bearing_deg": candidate["bearing_deg"],
                            "direction_difference_deg": _angle_difference(
                                candidate["bearing_deg"], direction
                            ),
                        }
                        for candidate in way_candidates
                        if candidate["distance_m"] - way_candidates[0]["distance_m"]
                        < WAY_AMBIGUITY_MARGIN_M
                    ],
                }
            else:
                best = way_candidates[0]
                same_way_segments = sorted(
                    (
                        candidate for candidate in aligned
                        if candidate["way_id"] == best["way_id"]
                        and candidate["distance_m"] - best["distance_m"] <= EDGE_AMBIGUITY_MARGIN_M
                    ),
                    key=lambda candidate: (candidate["distance_m"], candidate["edge_id"]),
                )
                edge_ids = sorted({candidate["edge_id"] for candidate in same_way_segments})
                segment_status = "unique" if len(edge_ids) == 1 else "ambiguous"
                segment_ambiguous += segment_status == "ambiguous"
                counts["matched"] += 1
                match = {
                    "status": "matched",
                    "granularity": "directed_osm_way",
                    "way_id": best["way_id"],
                    "edge_ids": edge_ids,
                    "edge_match": segment_status,
                    "distance_m": best["distance_m"],
                    "fraction": best["fraction"],
                    "bearing_deg": best["bearing_deg"],
                    "direction_difference_deg": _angle_difference(
                        best["bearing_deg"], direction
                    ),
                }
        if match["status"] == "unmatched":
            counts["unmatched"] += 1
        records.append({
            "source_feature_id": feature.get("id"),
            "properties": dict(properties),
            "point": [round(point[0], 3), round(point[1], 3)],
            "match": match,
        })

    return {
        "schema_version": 1,
        "source": {
            "dataset": "Locations of traffic detectors",
            "dataset_url": DATASET_URL,
            "layer_url": LAYER_URL,
            "metadata_url": METADATA_URL,
            "metadata_revision": "2026-10-08",
            "feature_count": len(features),
        },
        "district": {
            "map_version": district.get("version"),
            "origin": origin,
            "bounds": bounds,
        },
        "coordinate_system": "local metres; x east, y south; equirectangular at map origin",
        "matching": {
            "road_name": "exact case-insensitive Road_EN prefix before ' near '",
            "direction_field": "Direction",
            "direction_tolerance_degrees": MAX_DIRECTION_DIFFERENCE_DEG,
            "max_distance_m": MAX_MATCH_DISTANCE_M,
            "way_ambiguity_margin_m": WAY_AMBIGUITY_MARGIN_M,
            "edge_match_margin_m": EDGE_AMBIGUITY_MARGIN_M,
            "edge_direction": "existing directed district edge only; no reverse edge is synthesized",
        },
        "summary": {
            **counts,
            "edge_ambiguous": segment_ambiguous,
            "unmatched_reasons": dict(sorted(reasons.items())),
        },
        "detectors": records,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="retained local WGS84 GeoJSON")
    parser.add_argument("district", type=Path, nargs="?", default=ROOT / "data/district.json")
    args = parser.parse_args(argv)
    try:
        source_bytes = args.source.read_bytes()
        district_bytes = args.district.read_bytes()
        package = prepare(json.loads(source_bytes), json.loads(district_bytes))
        package["source"]["sha256"] = hashlib.sha256(source_bytes).hexdigest()
        package["district"]["sha256"] = hashlib.sha256(district_bytes).hexdigest()
        print(json.dumps(package, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    except (OSError, ValueError, TypeError) as error:
        print(f"Detector-road preparation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
