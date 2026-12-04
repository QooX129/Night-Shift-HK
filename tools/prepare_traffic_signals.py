"""Prepare retained Hong Kong TD traffic-signal points as an offline package.

Usage: python -m tools.prepare_traffic_signals SOURCE.geojson [DISTRICT.json]

The source must be a local WGS84 GeoJSON file. Results are printed as JSON;
this tool never downloads data or assigns signal phases.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
SOURCE_URL = (
    "https://portal.csdi.gov.hk/server/rest/services/common/"
    "td_rcd_1638928986276_39755/FeatureServer/32"
)
DATASET_URL = (
    "https://data.gov.hk/en-data/dataset/hk-td-tis_16-traffic-aids-drawings-v2/"
    "resource/eaec9681-b03a-4a81-ba29-e42aaf0dd153"
)
JUNCTION_MATCH_TOLERANCE_M = 8
REQUIRED_PROPERTIES = {
    "OBJECTID", "REFNAME", "FEATUREID", "COMPLETION_DATE",
    "GAZETTE_DATE", "LAST_UPD_DATE", "ANGLE", "ELEVATION",
}


class DataGap(ValueError):
    """Source or district data cannot support a safe preparation."""


def _finite_numbers(values, length, label):
    try:
        valid = (
            isinstance(values, (list, tuple)) and len(values) == length
            and all(not isinstance(value, bool) and isinstance(value, (int, float))
                    and math.isfinite(value) for value in values)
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
    return [
        round((lon - origin[1]) * 111_320 * math.cos(math.radians(origin[0])), 6),
        round((origin[0] - lat) * 111_320, 6),
    ]


def _junctions(district):
    nodes = district.get("nodes")
    edges = district.get("edges")
    if not isinstance(nodes, dict) or not isinstance(edges, list):
        raise DataGap("district must contain nodes and edges")
    neighbors = {node_id: set() for node_id in nodes}
    for edge in edges:
        if not isinstance(edge, dict):
            raise DataGap("invalid district edge")
        a, b = edge.get("a"), edge.get("b")
        if not isinstance(a, str) or not isinstance(b, str) or a not in nodes or b not in nodes:
            raise DataGap(f"district edge has unknown endpoint: {edge.get('id')!r}")
        if a != b:
            neighbors[a].add(b)
            neighbors[b].add(a)
    return {
        node_id: nodes[node_id]
        for node_id, adjacent in neighbors.items()
        if len(adjacent) >= 3
    }


def prepare(source, district):
    """Return a deterministic local-metre package; preserve source attributes verbatim."""
    if not isinstance(source, dict) or source.get("type") != "FeatureCollection":
        raise DataGap("source must be a GeoJSON FeatureCollection")
    crs = source.get("crs")
    if crs is not None and crs != {
        "type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}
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
    junctions = _junctions(district)
    projected_junctions = {}
    for node_id, point in junctions.items():
        _finite_numbers(point, 2, f"district node {node_id}")
        projected_junctions[node_id] = point

    seen = {key: set() for key in ("feature_id", "OBJECTID", "FEATUREID")}
    prepared = []
    counts = {"matched": 0, "ambiguous": 0, "unmatched": 0}
    for index, feature in enumerate(features):
        context = f"feature {index}"
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise DataGap(f"{context}: invalid GeoJSON feature")
        source_id = feature.get("id")
        properties = feature.get("properties")
        missing = REQUIRED_PROPERTIES - properties.keys() if isinstance(properties, dict) else REQUIRED_PROPERTIES
        if missing:
            raise DataGap(f"{context}: missing properties {sorted(missing)}")
        for key, value in (("feature_id", source_id), ("OBJECTID", properties["OBJECTID"]),
                           ("FEATUREID", properties["FEATUREID"])):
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
            raise DataGap(f"{context}: projected point outside district bounds")

        candidates = sorted(
            (math.dist(point, node_point), node_id)
            for node_id, node_point in projected_junctions.items()
            if math.dist(point, node_point) <= JUNCTION_MATCH_TOLERANCE_M
        )
        if len(candidates) == 1:
            distance, node_id = candidates[0]
            match = {"status": "matched", "node_id": node_id, "distance_m": distance}
        elif candidates:
            match = {
                "status": "ambiguous",
                "reason": "multiple_junctions_within_tolerance",
                "candidates": [
                    {"node_id": node_id, "distance_m": distance}
                    for distance, node_id in candidates
                ],
            }
        else:
            match = {"status": "unmatched", "reason": "no_junction_within_tolerance"}
        counts[match["status"]] += 1
        prepared.append({
            "source_feature_id": source_id,
            "properties": dict(properties),
            "point": point,
            "match": match,
        })

    return {
        "schema_version": 1,
        "source": {
            "service_url": SOURCE_URL,
            "dataset_url": DATASET_URL,
            "last_updated": "2026-10-31",
            "feature_count": len(prepared),
        },
        "origin": origin,
        "bounds": bounds,
        "coordinate_system": "local metres; x east, y south; 111320m/degree",
        "junction_rule": "unique road node with at least 3 distinct adjacent nodes within 8m",
        "angle_semantics": "uninterpreted source value",
        "summary": counts,
        "signals": prepared,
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
        package["district_sha256"] = hashlib.sha256(district_bytes).hexdigest()
        print(json.dumps(package, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    except (OSError, ValueError, TypeError) as error:
        print(f"Traffic-signal preparation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
