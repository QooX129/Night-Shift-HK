"""Build an offline bus/GMB package from retained official WGS84 GeoJSON.

Usage: .venv/bin/python -m tools.prepare_route_package MANIFEST DISTRICT OUTPUT

DISTRICT uses data/district.json's origin [lat, lon] and metre bounds
[west, north, east, south] (game y increases southwards). MANIFEST is JSON:

    {"sources": [
      {"mode": "bus", "kind": "lines", "path": "bus-lines.geojson",
       "url": "https://portal.csdi.gov.hk/...",
       "retrieved_at": "2026-12-02T12:00:00+00:00",
       "source_date": "2026-11-19",
       "fields": {"route_id": "ROUTE_ID", "direction": "ROUTE_SEQ"}},
      ...
    ]}

Provide exactly lines and stops for each of bus and gmb. Paths are local and
relative to the manifest. Field mappings are explicit, not guessed from route
names: both kinds require route_id/direction; stops additionally require
stop_id/stop_sequence/updated_at (e.g. stopSeq/lastUpdateDate). Identifiers must
match exactly across feeds; do not strip prefixes, coerce strings to numbers,
or merge route variants. An optional manifest ``route_scope`` list can request
an explicit pilot subset; the output records every district route excluded by
that scope. An optional ``route_exclusion_reasons`` list records a strict
single-route validation failure for every excluded key. source_date is the
publisher's dataset update date.
When unpublished, supply source_date: null and source_date_status: "unpublished";
never substitute a resource creation/publication date. Optional published_date
and update_frequency record resource metadata separately. updated_at retains
each stop occurrence's source update date. retrieved_at_basis defaults to
"provided"; use "local_file_mtime" to explicitly label a retrieval-time proxy.

Only single, directed paths are supported. MultiLineString parts are reordered
and reversed only when exact source endpoints form an open chain or simple cycle;
no snapping, gap bridging, splitting or new connections are allowed. Disconnected
parts report disconnected_geometry; branches and between-part overlaps
or interior intersections report ambiguous_geometry. Self-crossings within a
source part retain their explicit vertex order, as with LineString inputs;
simple cycles require an identical first and last stop and enough ordered stops
to identify a unique direction, with the seam at the first stop's unique
projection on the existing line.
An optional official Esri measured-polyline source for a line feed can
establish traversal through otherwise ambiguous multipart geometry. Its
attributes and every source coordinate must match the GeoJSON exactly; all
parts must be joined in order with strictly increasing M values. The measured
source's exact bytes, URL and retrieval time are recorded separately. Explicit
line-feed terminal ID field mappings must agree with the first and last stops.
Stops must still have one strictly increasing assignment on that traversal, and all
other stop and district-boundary checks remain unchanged.
Duplicate route/direction lines or stop
sequences, nonmonotone stop locations and stops over 100m from the line are
explicit data gaps. On open lines, equal nearest stop projections are resolved
only when the complete ordered stop sequence has exactly one strictly monotone
assignment; cycles and zero-or-multiple assignments remain ambiguous. No route
is silently excluded on validation failure. Lines are oriented by ordered
stops, not a guessed direction code. Full paths and outside stops are retained;
district_sections and entry/exit portals bound local playback. Boundary touches
and boundary-following segments fail rather than invent continuation.

No downloads, schedules, road snapping or red-minibus services are generated.
Official attribution URLs are provenance supplied by the preparer, not proof
of authenticity; review retained files and current reuse terms before release.
Requires the existing requirements-map.txt dependencies.
"""

import argparse
from collections import defaultdict
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import sys
from urllib.parse import urlsplit

from shapely.geometry import LineString, MultiLineString, Point, box
from shapely.ops import substring


ATTRIBUTION = (
    "© Hong Kong SAR Government, Transport Department, DATA.GOV.HK and CSDI. "
    "Government data; not relicensed as MIT or ODbL. Review source reuse terms."
)
OFFICIAL_HOSTS = {"portal.csdi.gov.hk", "data.gov.hk", "static.data.gov.hk"}


class DataGapError(ValueError):
    """Preparation failed; gaps is a JSON-serializable diagnostic report."""

    def __init__(self, code, **context):
        self.gaps = [{"code": code, **context}]
        super().__init__(json.dumps(self.gaps, ensure_ascii=False))


def fail(code, **context):
    raise DataGapError(code, **context)


def identifier(value, context):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or value == "":
        fail("invalid_identifier", **context)
    return value


def date_value(value, context, timestamp=False):
    try:
        if not isinstance(value, str):
            raise ValueError
        if timestamp:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.utcoffset() is None:
                raise ValueError
        else:
            # TD feature dates can be ISO dates or ISO timestamps.
            if len(value) == 10:
                dt.date.fromisoformat(value)
            else:
                dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        fail("invalid_source_date", value=value, **context)
    return value


def read_json(path):
    try:
        raw = path.read_bytes()
        return json.loads(raw), hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError) as error:
        fail("invalid_local_input", path=str(path), detail=str(error))


def project(coordinate, origin, context):
    if (not isinstance(coordinate, (list, tuple)) or len(coordinate) != 2
            or any(isinstance(v, bool) or not isinstance(v, (int, float))
                   or not math.isfinite(v) for v in coordinate)):
        fail("invalid_coordinates", **context)
    lon, lat = coordinate
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        fail("invalid_coordinates", **context)
    # Micrometre precision removes lon/lat round-trip noise at district edges.
    return [round((lon - origin[1]) * 111_320 * math.cos(math.radians(origin[0])), 6),
            round((origin[0] - lat) * 111_320, 6)]


def route_line(geometry, origin, context):
    kind, coordinates = geometry.get("type"), geometry.get("coordinates")
    if kind not in {"LineString", "MultiLineString"}:
        fail("ambiguous_geometry", detail="LineString or MultiLineString required", **context)
    if not isinstance(coordinates, list) or not coordinates:
        fail("missing_geometry", **context)
    parts = [coordinates] if kind == "LineString" else coordinates
    projected = []
    for index, part in enumerate(parts):
        if not isinstance(part, list) or len(part) < 2:
            fail("missing_geometry", part=index, **context)
        points = [project(point, origin, context) for point in part]
        line = LineString(points)
        if not line.is_valid or line.length == 0:
            fail("invalid_geometry", part=index, **context)
        projected.append(points)
    if kind == "LineString":
        line = LineString(projected[0])
        if line.is_ring and parts[0][0] != parts[0][-1]:
            fail("invalid_geometry", detail="projection closes an open line", **context)
        return line

    # Match unrounded source endpoints: projection rounding must not bridge gaps.
    endpoints = defaultdict(list)
    for index, part in enumerate(parts):
        endpoints[tuple(part[0])].append(index)
        endpoints[tuple(part[-1])].append(index)
    visited, pending = set(), [0]
    while pending:
        index = pending.pop()
        if index in visited:
            continue
        visited.add(index)
        for endpoint in (parts[index][0], parts[index][-1]):
            pending.extend(other for other in endpoints[tuple(endpoint)] if other not in visited)
    if len(visited) != len(parts):
        fail("disconnected_geometry", detail="parts lack exact endpoint connections", **context)
    ends = [point for point, incident in endpoints.items() if len(incident) == 1]
    if len(ends) not in (0, 2) or any(len(incident) != 2 for point, incident in endpoints.items()
                                         if point not in ends):
        fail("ambiguous_geometry",
             detail="parts must form an open chain or simple cycle without branches",
             **context)
    multipart = MultiLineString(parts)
    if not multipart.is_simple:
        # A part already defines its own vertex order; only inter-part joins are inferred.
        source_lines = list(multipart.geoms)
        for index, a in enumerate(source_lines):
            for b in source_lines[index + 1:]:
                shared_endpoints = a.boundary.intersection(b.boundary)
                if not a.intersection(b).difference(shared_endpoints).is_empty:
                    fail("ambiguous_geometry",
                         detail="parts overlap or intersect away from shared endpoints", **context)
    joined, used, endpoint = [], set(), min(ends or endpoints)
    while len(used) < len(parts):
        index = next(index for index in endpoints[endpoint] if index not in used)
        forward = tuple(parts[index][0]) == endpoint
        points = projected[index] if forward else projected[index][::-1]
        joined.extend(points if not joined else points[1:])
        endpoint = tuple(parts[index][-1] if forward else parts[index][0])
        used.add(index)
    line = LineString(joined)
    if ends and line.is_ring:
        fail("invalid_geometry", detail="projection closes an open chain", **context)
    if not ends and not line.is_simple:
        fail("ambiguous_geometry", detail="cycle intersects or overlaps itself", **context)
    return line


def route_extent(geometry, origin, context):
    """Project line parts for scope filtering without joining or validating a path."""
    kind, coordinates = geometry.get("type"), geometry.get("coordinates")
    if kind not in {"LineString", "MultiLineString"}:
        fail("ambiguous_geometry", detail="LineString or MultiLineString required", **context)
    if not isinstance(coordinates, list) or not coordinates:
        fail("missing_geometry", **context)
    parts = [coordinates] if kind == "LineString" else coordinates
    lines = []
    for index, part in enumerate(parts):
        if not isinstance(part, list) or len(part) < 2:
            fail("missing_geometry", part=index, **context)
        line = LineString([project(point, origin, context) for point in part])
        if not line.is_valid or line.length == 0:
            fail("invalid_geometry", part=index, **context)
        lines.append(line)
    return lines[0] if kind == "LineString" else MultiLineString(
        [list(line.coords) for line in lines])


def measured_source(source, base, fields, context):
    reference = source.get("measured")
    if reference is None:
        return None, None
    if source["kind"] != "lines" or not isinstance(reference, dict):
        fail("invalid_measured_source", **context)
    url = urlsplit(reference.get("url", ""))
    if url.scheme != "https" or url.hostname not in OFFICIAL_HOSTS or url.username:
        fail("unofficial_source_url", **context)
    retrieved = date_value(reference.get("retrieved_at"), context, timestamp=True)
    terminal_fields = reference.get("terminal_fields")
    if (not isinstance(terminal_fields, dict)
            or any(not isinstance(terminal_fields.get(key), str) or not terminal_fields[key]
                   for key in ("start", "end"))):
        fail("invalid_measured_source", detail="explicit terminal field mappings required", **context)
    path = reference.get("path")
    if not isinstance(path, str) or not path or "://" in path:
        fail("local_path_required", **context)
    document, digest = read_json(base / path)
    if "sha256" in reference and reference["sha256"] != digest:
        fail("source_hash_mismatch", path=str(base / path), **context)
    if (not isinstance(document, dict) or document.get("geometryType") != "esriGeometryPolyline"
            or document.get("hasM") is not True or document.get("exceededTransferLimit")
            or not isinstance(document.get("spatialReference"), dict)
            or document["spatialReference"].get("wkid") != 4326
            or not isinstance(document.get("features"), list)):
        fail("invalid_measured_source", **context)
    indexed = defaultdict(list)
    for feature in document["features"]:
        if not isinstance(feature, dict) or not isinstance(feature.get("attributes"), dict):
            fail("invalid_measured_source", **context)
        attributes = feature["attributes"]
        if fields["route_id"] not in attributes or fields["direction"] not in attributes:
            fail("invalid_measured_source", **context)
        key = tuple(identifier(attributes[fields[name]], {**context, "field": name})
                    for name in ("route_id", "direction"))
        indexed[key].append(feature)
    return indexed, {"path": path, "url": reference["url"], "retrieved_at": retrieved,
                     "sha256": digest, "feature_count": len(document["features"]),
                     "terminal_fields": terminal_fields}


def measured_route_line(geometry, properties, feature, origin, context):
    measured = feature.get("geometry")
    parts = geometry.get("coordinates")
    if geometry.get("type") not in {"LineString", "MultiLineString"}:
        fail("invalid_measured_geometry", **context)
    if geometry.get("type") == "LineString":
        parts = [parts]
    paths = measured.get("paths") if isinstance(measured, dict) else None
    if (feature.get("attributes") != properties or not isinstance(paths, list)
            or measured.get("hasM") is not True or not isinstance(parts, list)
            or len(paths) != len(parts)):
        fail("invalid_measured_geometry", **context)
    joined, previous = [], None
    for source_part, measured_part in zip(parts, paths):
        if (not isinstance(source_part, list) or not isinstance(measured_part, list)
                or len(source_part) != len(measured_part) or len(source_part) < 2):
            fail("invalid_measured_geometry", **context)
        for index, (point, measured_point) in enumerate(zip(source_part, measured_part)):
            if (not isinstance(measured_point, list) or len(measured_point) != 3
                    or measured_point[:2] != point or isinstance(measured_point[2], bool)
                    or not isinstance(measured_point[2], (int, float))
                    or not math.isfinite(measured_point[2])):
                fail("invalid_measured_geometry", **context)
            if previous is not None:
                if index == 0:
                    if measured_point != previous:
                        fail("invalid_measured_geometry", detail="disconnected measured parts", **context)
                    continue
                if (measured_point[2] <= previous[2] or measured_point[:2] == previous[:2]
                        or project(point, origin, context) == project(previous[:2], origin, context)):
                    fail("invalid_measured_geometry", detail="non-increasing measured traversal", **context)
            joined.append(project(point, origin, context))
            previous = measured_point
    line = LineString(joined)
    if not line.is_valid or not line.length:
        fail("invalid_measured_geometry", **context)
    if parts[0][0] != parts[-1][-1] and line.is_closed:
        fail("invalid_geometry", detail="projection closes an open measured path", **context)
    return line


def source_features(source, base, origin, route_scope=None):
    context = {"mode": source["mode"], "kind": source["kind"]}
    url = urlsplit(source.get("url", ""))
    if url.scheme != "https" or url.hostname not in OFFICIAL_HOSTS or url.username:
        fail("unofficial_source_url", **context)
    retrieved = date_value(source.get("retrieved_at"), context, timestamp=True)
    date_status = source.get("source_date_status", "known")
    if date_status == "unpublished" and source.get("source_date") is None:
        date = None
    elif date_status == "known":
        date = date_value(source.get("source_date"), context)
    else:
        fail("invalid_source_date", detail="source_date and status contradict", **context)
    retrieval_basis = source.get("retrieved_at_basis", "provided")
    if retrieval_basis not in ("provided", "local_file_mtime"):
        fail("invalid_retrieval_basis", **context)
    resource_metadata = {}
    if "published_date" in source:
        resource_metadata["published_date"] = date_value(
            source["published_date"], {**context, "field": "published_date"})
    if "update_frequency" in source:
        if not isinstance(source["update_frequency"], str) or not source["update_frequency"].strip():
            fail("invalid_update_frequency", **context)
        resource_metadata["update_frequency"] = source["update_frequency"]
    path_value = source.get("path")
    if not isinstance(path_value, str) or not path_value or "://" in path_value:
        fail("local_path_required", **context)
    path = base / path_value
    document, digest = read_json(path)
    if "sha256" in source and source["sha256"] != digest:
        fail("source_hash_mismatch", path=str(path), **context)
    if (not isinstance(document, dict) or document.get("type") != "FeatureCollection"
            or not isinstance(document.get("features"), list)):
        fail("invalid_geojson", path=str(path), **context)
    crs = document.get("crs")
    if crs is not None and crs != {
        "type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}
    }:
        fail("unsupported_crs", path=str(path), **context)
    fields = source.get("fields")
    required = {"route_id", "direction"}
    if source["kind"] == "stops":
        required |= {"stop_id", "stop_sequence", "updated_at"}
    if (not isinstance(fields, dict) or not required <= fields.keys()
            or any(not isinstance(fields[key], str) or not fields[key] for key in required)):
        fail("missing_field_mapping", required=sorted(required), **context)
    measured, measured_metadata = measured_source(source, base, fields, context)
    features = []
    for index, feature in enumerate(document["features"]):
        where = {**context, "feature": index}
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            fail("invalid_feature", **where)
        properties = feature.get("properties")
        if not isinstance(properties, dict):
            fail("missing_properties", **where)
        missing = [key for key in required if fields[key] not in properties]
        if missing:
            fail("missing_properties", fields=sorted(missing), **where)
        values = {key: properties[fields[key]] for key in required}
        key = tuple(identifier(values[name], {**where, "field": name})
                    for name in ("route_id", "direction"))
        where.update(route_id=key[0], direction=key[1])
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict):
            fail("missing_geometry", **where)
        coordinates = geometry.get("coordinates")
        measured_traversal = False
        measured_terminals = None
        if source["kind"] == "lines":
            if route_scope is None or (source["mode"], *key) in route_scope:
                try:
                    geom = route_line(geometry, origin, where)
                except DataGapError as error:
                    if error.gaps[0]["code"] != "ambiguous_geometry" or measured is None:
                        raise
                    candidates = measured[key]
                    if len(candidates) != 1:
                        fail("invalid_measured_geometry", detail="measured feature is not unique", **where)
                    geom = measured_route_line(geometry, properties, candidates[0], origin, where)
                    terminal_fields = measured_metadata["terminal_fields"]
                    if any(terminal_fields[name] not in properties for name in ("start", "end")):
                        fail("invalid_measured_geometry", detail="missing official terminal IDs", **where)
                    measured_terminals = tuple(
                        identifier(properties[terminal_fields[name]], {**where, "field": name})
                        for name in ("start", "end"))
                    measured_traversal = True
            else:
                geom = route_extent(geometry, origin, where)
        else:
            if geometry.get("type") != "Point":
                fail("invalid_stop_geometry", **where)
            geom = Point(project(coordinates, origin, where))
            identifier(values["stop_id"], {**where, "field": "stop_id"})
            sequence = values["stop_sequence"]
            if isinstance(sequence, str) and sequence.isascii() and sequence.isdigit():
                sequence = int(sequence)
            if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 1:
                fail("invalid_stop_sequence", **where)
            values["stop_sequence"] = sequence
            date_value(values["updated_at"], where)
        features.append({
            **values, "key": key, "geometry": geom,
            "source_feature_id": feature.get("id", index),
            "measured_traversal": measured_traversal,
            "measured_terminals": measured_terminals,
        })
    return features, {
        **context, "path": path_value, "url": source["url"],
        "retrieved_at": retrieved, "retrieved_at_basis": retrieval_basis,
        "source_date": date, "source_date_status": date_status, "sha256": digest,
        **resource_metadata,
        "fields": fields, "feature_count": len(features),
        **({"measured": measured_metadata} if measured_metadata is not None else {}),
    }


def nearest_positions(line, point, context):
    distance = line.distance(point)
    if distance > 100:
        fail("stop_outlier", distance_m=distance, limit_m=100, **context)
    candidates = []
    offset = 0
    for a, b in zip(line.coords, list(line.coords)[1:]):
        segment = LineString([a, b])
        if segment.length and abs(segment.distance(point) - distance) < 1e-6:
            candidates.append(offset + segment.project(point))
        offset += segment.length
    unique = []
    for candidate in candidates:
        if not any(abs(candidate - prior) <= 1e-5 for prior in unique):
            unique.append(candidate)
    return unique, distance


def stop_position(line, point, context, closed_seam=False):
    """Find a unique nearest chainage, including repeated/looped line segments."""
    candidates, distance = nearest_positions(line, point, context)
    if closed_seam and line.is_ring and all(
        p < 1e-5 or line.length - p < 1e-5 for p in candidates
    ):
        return 0.0, distance
    if max(candidates) - min(candidates) > 1e-5:
        fail("ambiguous_stop_position", **context)
    return candidates[0], distance


def ordered_stop_positions(line, ordered, context, *, measured=False):
    """Resolve repeated nearest projections only when full stop order has one path."""
    candidates = []
    for stop in ordered:
        stop_context = {
            **context, "stop_id": stop["stop_id"],
            "stop_sequence": stop["stop_sequence"],
        }
        positions, distance = nearest_positions(line, stop["geometry"], stop_context)
        candidates.append((positions, distance, stop_context))
    ambiguous = next((entry for entry in candidates if len(entry[0]) > 1), None)
    if ambiguous is None:
        return [(positions[0], distance) for positions, distance, _ in candidates]
    if line.is_ring and not measured:
        fail("ambiguous_stop_position", **ambiguous[2])

    solutions = []
    for increasing in ((True,) if measured else (True, False)):
        counts = [1] * len(candidates[0][0])
        paths = [[position] for position in candidates[0][0]]
        for stop_index, (positions, _, _) in enumerate(candidates[1:], start=1):
            previous_positions = candidates[stop_index - 1][0]
            next_counts, next_paths = [], []
            for position in positions:
                options = [
                    index for index, previous in enumerate(previous_positions)
                    if (previous < position - 1e-5 if increasing
                        else previous > position + 1e-5)
                ]
                count = min(2, sum(counts[index] for index in options))
                next_counts.append(count)
                next_paths.append(next((paths[index] + [position] for index in options
                                        if counts[index]), []))
            counts, paths = next_counts, next_paths
        total = min(2, sum(counts))
        if total:
            solutions.append((total, next((path for count, path in zip(counts, paths)
                                           if count), [])))
    if sum(count for count, _ in solutions) != 1:
        fail("ambiguous_stop_position", **ambiguous[2])
    return [
        (position, candidates[index][1])
        for index, position in enumerate(solutions[0][1])
    ]


def orient_cycle(line, ordered, positions, context):
    if (len(ordered) < 4 or ordered[0]["stop_id"] != ordered[-1]["stop_id"]
            or not ordered[0]["geometry"].equals(ordered[-1]["geometry"])):
        fail("ambiguous_direction", detail="cycle requires matching terminal stops", **context)
    seam = positions[0][0]
    candidates = []
    for reverse in (False, True):
        chainages = [
            ((seam - position) if reverse else (position - seam)) % line.length
            for position, _ in positions
        ]
        chainages[0], chainages[-1] = 0.0, line.length
        if all(a < b - 1e-5 for a, b in zip(chainages, chainages[1:])):
            candidates.append((reverse, chainages))
    if len(candidates) != 1:
        fail("ambiguous_direction", detail="cycle stop order does not determine one direction",
             **context)
    reverse, chainages = candidates[0]
    if 0 < seam < line.length:
        after = substring(line, seam, line.length)
        before = substring(line, 0, seam)
        line = LineString(list(after.coords) + list(before.coords)[1:])
    if reverse:
        line = LineString(list(line.coords)[::-1])
    return line, [(chainage, original[1])
                  for chainage, original in zip(chainages, positions)], reverse


def district_sections(line, district, context):
    """Clip by chainage so outside excursions remain separate ordered sections."""
    boundary = line.intersection(district.boundary)
    if boundary.is_empty:
        crossings = []
    elif boundary.geom_type == "Point":
        crossings = [boundary]
    elif boundary.geom_type == "MultiPoint":
        crossings = list(boundary.geoms)
    else:
        fail("ambiguous_boundary", detail="route follows district boundary", **context)
    offsets = []
    for point in crossings:
        offset, _ = stop_position(line, point, context)
        if offset < 1e-5 or line.length - offset < 1e-5:
            fail("ambiguous_boundary", detail="route endpoint is on boundary", **context)
        offsets.append(offset)
    offsets.sort()
    positions = [0, *offsets, line.length]
    inside = [district.contains(line.interpolate((a + b) / 2))
              for a, b in zip(positions, positions[1:])]
    if any(inside[index] == inside[index + 1] for index in range(len(offsets))):
        fail("ambiguous_boundary", detail="tangent boundary contact", **context)
    portals = [
        {"kind": "exit" if inside[index] else "entry", "distance_m": offset,
         "point": list(line.interpolate(offset).coords[0])}
        for index, offset in enumerate(offsets)
    ]
    sections = [{"start_m": a, "end_m": b}
                for a, b, local in zip(positions, positions[1:], inside) if local]
    return sections, portals


def build(manifest_path, district_path):
    """Return a deterministic package or raise DataGapError; never fetch or write."""
    manifest_path, district_path = Path(manifest_path), Path(district_path)
    manifest, manifest_hash = read_json(manifest_path)
    district_data, district_hash = read_json(district_path)
    if not isinstance(district_data, dict):
        fail("invalid_district")
    origin, bounds = district_data.get("origin"), district_data.get("bounds")
    if (not isinstance(origin, list) or len(origin) != 2
            or not isinstance(bounds, list) or len(bounds) != 4
            or any(isinstance(v, bool) or not isinstance(v, (int, float))
                   or not math.isfinite(v) for v in origin + bounds)
            or not -90 < origin[0] < 90 or not -180 <= origin[1] <= 180
            or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]):
        fail("invalid_district")
    district = box(*bounds)
    sources = manifest.get("sources") if isinstance(manifest, dict) else None
    expected = {(mode, kind) for mode in ("bus", "gmb") for kind in ("lines", "stops")}
    if (not isinstance(sources, list) or len(sources) != 4
            or any(not isinstance(source, dict)
                   or not isinstance(source.get("mode"), str)
                   or not isinstance(source.get("kind"), str) for source in sources)
            or {(source["mode"], source["kind"]) for source in sources} != expected):
        fail("invalid_source_set", detail="require bus/gmb lines/stops only; red minibuses ambient-only")
    requested = manifest.get("route_scope")
    if requested is None:
        requested_keys = None
    elif not isinstance(requested, list) or not requested:
        fail("invalid_route_scope", detail="route_scope must be a non-empty list")
    else:
        requested_keys = set()
        for route in requested:
            if (not isinstance(route, dict) or route.get("mode") not in ("bus", "gmb")
                    or not {"route_id", "direction"} <= route.keys()):
                fail("invalid_route_scope")
            key = (route["mode"],
                   identifier(route["route_id"], {"field": "route_id"}),
                   identifier(route["direction"], {"field": "direction"}))
            if key in requested_keys:
                fail("invalid_route_scope", detail="duplicate route key", route=list(key))
            requested_keys.add(key)
    exclusion_failures = None
    if "route_exclusion_reasons" in manifest:
        reasons = manifest["route_exclusion_reasons"]
        if not isinstance(reasons, list):
            fail("invalid_route_exclusion_reasons")
        exclusion_failures = {}
        for entry in reasons:
            if (not isinstance(entry, dict) or entry.get("mode") not in ("bus", "gmb")
                    or not {"route_id", "direction", "failure"} <= entry.keys()
                    or not isinstance(entry["failure"], dict)
                    or not isinstance(entry["failure"].get("code"), str)
                    or not entry["failure"]["code"]):
                fail("invalid_route_exclusion_reasons")
            key = (entry["mode"],
                   identifier(entry["route_id"], {"field": "route_id"}),
                   identifier(entry["direction"], {"field": "direction"}))
            if key in exclusion_failures:
                fail("invalid_route_exclusion_reasons",
                     detail="duplicate route key", route=list(key))
            failure = entry["failure"]
            if any(failure.get(name, value) != value
                   for name, value in zip(("mode", "route_id", "direction"), key)):
                fail("invalid_route_exclusion_reasons",
                     detail="failure context does not match route key", route=list(key))
            exclusion_failures[key] = failure
    inputs, provenance = {}, []
    for source in sorted(sources, key=lambda source: (source["mode"], source["kind"])):
        features, metadata = source_features(
            source, manifest_path.parent, origin, route_scope=requested_keys)
        inputs[source["mode"], source["kind"]] = features
        provenance.append(metadata)
    routes = []
    district_routes = set()
    for mode in ("bus", "gmb"):
        for kind in ("lines", "stops"):
            district_routes.update(
                (mode, feature["route_id"], feature["direction"])
                for feature in inputs[mode, kind]
                if feature["geometry"].intersects(district)
            )
    if requested_keys is not None:
        missing_scope = requested_keys - district_routes
        if missing_scope:
            fail("route_scope_not_in_district",
                 routes=[list(key) for key in sorted(
                     missing_scope, key=lambda key: json.dumps(key, ensure_ascii=False))])
        selected_routes = requested_keys
    else:
        selected_routes = district_routes
    excluded_keys = district_routes - selected_routes
    if exclusion_failures is not None and set(exclusion_failures) != excluded_keys:
        fail("route_exclusion_report_mismatch",
             missing=[list(key) for key in sorted(
                 excluded_keys - set(exclusion_failures),
                 key=lambda key: json.dumps(key, ensure_ascii=False))],
             unexpected=[list(key) for key in sorted(
                 set(exclusion_failures) - excluded_keys,
                 key=lambda key: json.dumps(key, ensure_ascii=False))])
    for mode in ("bus", "gmb"):
        lines, stops = defaultdict(list), defaultdict(list)
        for kind, grouped in (("lines", lines), ("stops", stops)):
            for feature in inputs[mode, kind]:
                grouped[feature["key"]].append(feature)
        selected = {(route_id, direction)
                    for scoped_mode, route_id, direction in selected_routes
                    if scoped_mode == mode}
        for key in sorted(selected, key=lambda key: json.dumps(key, ensure_ascii=False)):
            context = {"mode": mode, "route_id": key[0], "direction": key[1]}
            if not lines[key]:
                fail("missing_route_geometry", **context)
            if len(lines[key]) != 1:
                fail("ambiguous_route_geometry", count=len(lines[key]), **context)
            if not stops[key]:
                fail("missing_stops", **context)
            ordered = sorted(stops[key], key=lambda stop: stop["stop_sequence"])
            sequences = [stop["stop_sequence"] for stop in ordered]
            if len(sequences) != len(set(sequences)):
                fail("ambiguous_stop_sequence", **context)
            # Missing positions in the official sequence cannot be silently bridged.
            if sequences != list(range(1, sequences[-1] + 1)):
                fail("missing_stop_sequence", sequences=sequences, **context)
            line = lines[key][0]["geometry"]
            measured = lines[key][0]["measured_traversal"]
            if measured and (ordered[0]["stop_id"], ordered[-1]["stop_id"]) != lines[key][0]["measured_terminals"]:
                fail("measured_terminal_mismatch", **context)
            positions = (
                ordered_stop_positions(line, ordered, context, measured=True)
                if measured else
                [stop_position(line, stop["geometry"], {
                    **context, "stop_id": stop["stop_id"],
                    "stop_sequence": stop["stop_sequence"],
                }, closed_seam=True) for stop in ordered]
                if line.is_ring else ordered_stop_positions(line, ordered, context)
            )
            chainages = [position for position, _ in positions]
            if measured:
                reversed_line = False
                if len(chainages) < 2 or len(set(round(p, 5) for p in chainages)) < 2:
                    fail("ambiguous_direction", **context)
            elif line.is_ring:
                line, positions, reversed_line = orient_cycle(line, ordered, positions, context)
            elif len(chainages) < 2 or len(set(round(p, 5) for p in chainages)) < 2:
                fail("ambiguous_direction", **context)
            else:
                reversed_line = chainages[0] > chainages[-1]
                if reversed_line:
                    line = LineString(list(line.coords)[::-1])
                    positions = [(line.length - p, distance) for p, distance in positions]
            if any(a[0] >= b[0] - 1e-5 for a, b in zip(positions, positions[1:])):
                fail("stop_order_geometry_mismatch", **context)
            sections, portals = district_sections(line, district, context)
            if not sections:
                fail("stops_without_district_route", **context)
            routes.append({
                **context, "source_feature_id": lines[key][0]["source_feature_id"],
                "geometry_reversed": reversed_line, "path": list(map(list, line.coords)),
                **({"geometry_traversal": "official-measured-polyline"} if measured else {}),
                "district_sections": sections, "portals": portals,
                "stops": [{
                    "stop_id": stop["stop_id"], "stop_sequence": stop["stop_sequence"],
                    "source_feature_id": stop["source_feature_id"],
                    "updated_at": stop["updated_at"],
                    "point": list(stop["geometry"].coords[0]),
                    "distance_m": position, "offset_m": distance,
                    "in_district": district.covers(stop["geometry"]),
                } for stop, (position, distance) in zip(ordered, positions)],
            })
    if not routes:
        fail("no_district_routes")
    package = {
        "schema_version": 1, "attribution": ATTRIBUTION,
        "red_minibuses": "ambient-only", "origin": origin, "bounds": bounds,
        "coordinate_system": "local metres; x east, y south; 111320m/degree",
        "route_scope": {
            "kind": "explicit" if requested_keys is not None else "all_district_routes",
            "exclusion_reason_basis": (
                "first_strict_validation_error_per_route"
                if exclusion_failures is not None else None
            ),
            "selected_routes": [
                {"mode": mode, "route_id": route_id, "direction": direction}
                for mode, route_id, direction in sorted(
                    requested_keys or district_routes,
                    key=lambda key: json.dumps(key, ensure_ascii=False))
            ],
            "district_route_count": len(district_routes),
            "included_route_count": len(routes),
            "excluded_routes": [
                {
                    "mode": mode, "route_id": route_id, "direction": direction,
                    **({"failure": {
                        name: value for name, value in exclusion_failures[(mode, route_id, direction)].items()
                        if name not in ("mode", "route_id", "direction")
                    }} if exclusion_failures is not None else {}),
                }
                for mode, route_id, direction in sorted(
                    excluded_keys, key=lambda key: json.dumps(key, ensure_ascii=False))
            ],
        },
        "manifest_sha256": manifest_hash, "district_sha256": district_hash,
        "sources": provenance, "routes": routes,
    }
    package["version"] = hashlib.sha256(
        json.dumps(package, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return package


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("district", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        package = build(args.manifest, args.district)
        protected = {args.manifest.resolve(), args.district.resolve()}
        protected.update((args.manifest.parent / source["path"]).resolve()
                         for source in package["sources"])
        protected.update((args.manifest.parent / source["measured"]["path"]).resolve()
                         for source in package["sources"] if "measured" in source)
        if args.output.resolve() in protected:
            fail("output_overwrites_input", path=str(args.output))
        args.output.write_text(
            json.dumps(package, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
    except DataGapError as error:
        print(json.dumps({"errors": error.gaps}), file=sys.stderr)
        return 1
    except OSError as error:
        print(json.dumps({"errors": [{"code": "output_error", "detail": str(error)}]}),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
