"""Fetch and audit public TD road evidence for GMB 2004762/2, section 1.

The offline report is not a bus-access or live-traffic approval.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from urllib.parse import urlencode
from urllib.request import urlopen

from pyproj import Transformer
from shapely.geometry import LineString, Point

from tools.match_transit_roads import _verify_route_package


TD_BASE = (
    "https://portal.csdi.gov.hk/server/rest/services/common/"
    "td_rcd_1638949160594_2844/FeatureServer"
)
TO_GRID = Transformer.from_crs(4326, 2326, always_xy=True)
TD_DATASET = "https://data.gov.hk/en-data/dataset/hk-td-tis_15-road-network-v2"
TD_RESOURCE = f"{TD_DATASET}/resource/38eec12e-6b66-489a-9a1b-736598ab16fd"
TD_TERMS = "https://portal.csdi.gov.hk/csdi-webpage/doc/TNC?lang=en"
PLB_RULE = (
    "https://www.td.gov.hk/en/transport_in_hong_kong/public_transport/"
    "minibuses/new_regulations/index.html"
)
OSM_RELATIONS = (1446625, 19844736)
ROUTE_KEY = ("gmb", 2004762, 2)
SECTION_INDEX = 1
STOP_MATCH_LIMIT_M = 12.0
CENTERLINE_MATCH_LIMIT_M = 1.0
TURN_CONDITION = re.compile(
    r"^no_(?:left|right|straight|u_turn)_turn\s*@\s*length\s*>\s*"
    r"(\d+(?:\.\d+)?)\s*$",
    re.IGNORECASE,
)


class EvidenceError(ValueError):
    pass


def _hash(value):
    raw = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _route(package):
    _verify_route_package(package)
    matches = [
        route for route in package["routes"]
        if (route.get("mode"), route.get("route_id"), route.get("direction"))
        == ROUTE_KEY
    ]
    if len(matches) != 1:
        raise EvidenceError("Expected exactly one packaged GMB 2004762/2 route")
    sections = matches[0].get("district_sections")
    if not isinstance(sections, list) or len(sections) <= SECTION_INDEX:
        raise EvidenceError("Target route section is missing")
    return matches[0], sections[SECTION_INDEX]


def _local_to_grid(point, origin):
    lon = origin[1] + point[0] / (111320 * math.cos(math.radians(origin[0])))
    lat = origin[0] - point[1] / 111320
    return TO_GRID.transform(lon, lat)


def _sample_path(route, section, origin, spacing=0.95):
    path = route.get("path")
    if not isinstance(path, list) or len(path) < 2:
        raise EvidenceError("Route path is missing or invalid")
    line = LineString(path)
    start, end = section.get("start_m"), section.get("end_m")
    if (not isinstance(start, (int, float)) or isinstance(start, bool)
            or not isinstance(end, (int, float)) or isinstance(end, bool)
            or not math.isfinite(start) or not math.isfinite(end)
            or start < 0 or start >= end or end > line.length + 1e-6):
        raise EvidenceError("Route section bounds are invalid")
    count = max(2, math.ceil((end - start) / spacing) + 1)
    distances = [
        start + (end - start) * index / (count - 1)
        for index in range(count)
    ]
    points = [
        _local_to_grid(line.interpolate(distance).coords[0], origin)
        for distance in distances
    ]
    return line, distances, points


def _feature_lines(feature):
    return [
        LineString(path) for path in (feature.get("geometry") or {}).get("paths", [])
        if len(path) >= 2
    ]


def _candidate(point, tangent, feature):
    attrs = feature.get("attributes", {})
    direction = attrs.get("TRAVEL_DIRECTION")
    if direction not in (1, 2, 3):
        return None
    p = Point(point)
    best = None
    for line in _feature_lines(feature):
        position = line.project(p)
        before = line.interpolate(max(0.0, position - 0.5))
        after = line.interpolate(min(line.length, position + 0.5))
        dx, dy = after.x - before.x, after.y - before.y
        length = math.hypot(dx, dy)
        if length == 0:
            continue
        alignment = (dx * tangent[0] + dy * tangent[1]) / length
        if (direction == 2 and alignment > -0.866
                or direction == 3 and alignment < 0.866):
            continue
        candidate = (p.distance(line), attrs.get("OBJECTID"), feature, line, alignment)
        if best is None or candidate[0] < best[0]:
            best = candidate
    return best


def _validate_snapshot(snapshot):
    if (not isinstance(snapshot, dict)
            or snapshot.get("kind") != "td_transit_road_evidence_snapshot"
            or snapshot.get("schema_version") != 1):
        raise EvidenceError("Unsupported TD evidence snapshot")
    layers = snapshot.get("layers", {})
    if not isinstance(layers, dict):
        raise EvidenceError("TD evidence layers are invalid")
    needed = {
        "centerlines", "section_turns", "conditional_turns",
        "conditional_turn_edges", "vehicle_restrictions", "bus_only_lanes",
        "prohibition_signs", "permit_access_signs",
    }
    if not needed.issubset(layers):
        raise EvidenceError("TD evidence snapshot is missing required layers")
    for name in needed:
        layer = layers[name]
        if (not isinstance(layer, dict)
                or not isinstance(layer.get("features"), list)
                or layer.get("features_sha256") != _hash(layer["features"])):
            raise EvidenceError(f"TD layer {name} feature hash does not match")
    turn_ids = {
        item.get("attributes", {}).get("TURN_ID")
        for item in layers["conditional_turns"]["features"]
    }
    if turn_ids != {140202, 3894}:
        raise EvidenceError("TD conditional-turn evidence is incomplete")
    edge_ids = {
        item.get("attributes", {}).get("OBJECTID")
        for item in layers["conditional_turn_edges"]["features"]
    }
    if not {31564, 16838, 13485, 23658}.issubset(edge_ids):
        raise EvidenceError("TD conditional-turn centerlines are incomplete")
    relation_ids = []
    for relation in snapshot.get("osm_relations", []):
        if relation.get("elements_sha256") != _hash(relation.get("elements")):
            raise EvidenceError("OSM relation feature hash does not match")
        relation_ids.append(relation.get("relation_id"))
    if set(relation_ids) != set(OSM_RELATIONS) or len(relation_ids) != 2:
        raise EvidenceError("OSM relation snapshot scope does not match")
    versioned = dict(snapshot)
    version = versioned.pop("version", None)
    if version != _hash(versioned):
        raise EvidenceError("TD evidence snapshot hash does not match")
    source = snapshot.get("source", {})
    try:
        datetime.strptime(source["road_network_last_updated"], "%Y-%m-%d")
        datetime.fromisoformat(source["retrieved_at"])
    except (KeyError, TypeError, ValueError) as error:
        raise EvidenceError("TD road-source dates are invalid") from error
    rule = snapshot.get("plb_length_rule", {})
    if (rule.get("source_url") != PLB_RULE
            or rule.get("max_length_m") != 7.5):
        raise EvidenceError("Official public-light-bus length rule is invalid")
    return layers, snapshot["osm_relations"], source, rule


def _gmb_conditions(district, relations, maximum):
    notes = district.get("conditional_notes", [])
    if {item.get("id") for item in notes if isinstance(item, dict)} != set(OSM_RELATIONS):
        return {"resolved_for_gmb": False, "reason": "district condition notes differ"}
    by_id = {item["relation_id"]: item["elements"] for item in relations}
    conditions = []
    for relation_id in OSM_RELATIONS:
        elements = by_id.get(relation_id, [])
        relation = next(
            (item for item in elements
             if item.get("type") == "relation" and item.get("id") == relation_id),
            {},
        )
        tags = relation.get("tags", {})
        match = TURN_CONDITION.fullmatch(tags.get("restriction:conditional", ""))
        if tags.get("type") != "restriction" or not match:
            return {
                "resolved_for_gmb": False,
                "reason": f"relation {relation_id} has an unsupported condition",
                "conditions": conditions,
            }
        threshold = float(match.group(1))
        conditions.append({
            "osm_relation_id": relation_id,
            "osm_relation_version": relation.get("version"),
            "osm_relation_timestamp": relation.get("timestamp"),
            "condition": tags["restriction:conditional"],
            "threshold_m": threshold,
            "applies_to_gmb": maximum > threshold,
        })
    resolved = all(not item["applies_to_gmb"] for item in conditions)
    return {
        "resolved_for_gmb": resolved,
        "reason": (
            "all known length conditions exceed the legal PLB maximum"
            if resolved else "the legal PLB maximum reaches a restriction threshold"
        ),
        "conditions": conditions,
    }


def _turn_evidence(layers, relations):
    edge_attrs = {
        item["attributes"]["OBJECTID"]: item["attributes"]
        for item in layers["conditional_turn_edges"]["features"]
    }
    turns = layers["conditional_turns"]["features"]
    result = []
    for entry in relations:
        relation_id = entry["relation_id"]
        elements = {(e.get("type"), e.get("id")): e for e in entry["elements"]}
        relation = elements.get(("relation", relation_id), {})
        via = [
            elements.get(("node", member.get("ref")))
            for member in relation.get("members", [])
            if member.get("role") == "via" and member.get("type") == "node"
        ]
        if len(via) != 1 or not via[0]:
            continue
        lonlat = via[0]["lon"], via[0]["lat"]
        point = Point(TO_GRID.transform(*lonlat))
        nearest = min(
            (
                (point.distance(line), feature)
                for feature in turns for line in _feature_lines(feature)
            ),
            key=lambda item: item[0],
            default=(math.inf, None),
        )
        attrs = nearest[1].get("attributes", {}) if nearest[1] else {}
        names = {
            member["role"]: elements.get(("way", member.get("ref")), {})
            .get("tags", {}).get("name:en")
            for member in relation.get("members", [])
            if member.get("role") in ("from", "to")
        }
        td_names = [
            edge_attrs.get(attrs.get(f"EDGE{index}FID"), {}).get("STREET_ENAME")
            for index in (1, 2)
        ]
        names_match = all(
            isinstance(names.get(role), str) and isinstance(td_name, str)
            and names[role].casefold() == td_name.casefold()
            for role, td_name in zip(("from", "to"), td_names)
        )
        result.append({
            "osm_relation_id": relation_id,
            "nearest_td_turn_id": attrs.get("TURN_ID"),
            "distance_m": round(nearest[0], 3),
            "osm_from_to_names": names,
            "td_from_to_names": td_names,
            "edge_names_match": names_match,
            "td_turn_attributes": {
                key: attrs.get(key) for key in (
                    "EDGE1FID", "EDGE2FID", "NO_TURN", "INC_VEH_TYPE",
                    "EXC_VEH_TYPE", "OTHER_REST_TYPE", "REMARKS",
                )
            },
            "identity_status": (
                "nearby_but_edge_names_do_not_match" if not names_match else
                "approximate_location_only_not_proven"
                if nearest[0] > 2.0 else "candidate_not_edge_identity_proof"
            ),
        })
    return result


def _nearest_graph_edges(district, point):
    results = []
    for edge in district["edges"]:
        a = district["nodes"][edge["a"]]
        b = district["nodes"][edge["b"]]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length_squared = dx * dx + dy * dy
        if not length_squared:
            continue
        fraction = ((point.x - a[0]) * dx + (point.y - a[1]) * dy) / length_squared
        bounded = max(0.0, min(1.0, fraction))
        distance = math.hypot(point.x - a[0] - bounded * dx,
                              point.y - a[1] - bounded * dy)
        results.append((distance, edge["id"], fraction))
    if not results:
        raise EvidenceError("Game road graph has no nonzero edges")
    results.sort()
    nearest = results[0][0]
    return [{
        "edge_id": edge_id,
        "distance_m": round(distance, 3),
        "unclamped_fraction": round(fraction, 6),
        "projection_on_segment": 0 <= fraction <= 1,
    } for distance, edge_id, fraction in results if distance - nearest <= 0.001]


def audit(package, district, snapshot, snapshot_bytes=None):
    route, section = _route(package)
    if (not isinstance(district, dict)
            or package.get("origin") != district.get("origin")):
        raise EvidenceError("Route package and district origins must match")
    layers, relations, source, rule = _validate_snapshot(snapshot)
    if (source.get("dataset_url") != TD_DATASET
            or source.get("terms_url") != TD_TERMS):
        raise EvidenceError("TD source provenance is missing")
    _, _, points = _sample_path(route, section, package["origin"])
    centerlines = layers["centerlines"]["features"]
    required_ids = {31177, 31178, 31179, 31180}
    if not required_ids.issubset({
        item.get("attributes", {}).get("OBJECTID") for item in centerlines
    }):
        raise EvidenceError("The four section centerlines are incomplete")

    matches = []
    for index, point in enumerate(points):
        before, after = points[max(0, index - 1)], points[min(len(points) - 1, index + 1)]
        tangent = after[0] - before[0], after[1] - before[1]
        choices = sorted(
            (candidate for feature in centerlines
             if (candidate := _candidate(point, tangent, feature)) is not None),
            key=lambda candidate: candidate[0],
        )
        if not choices or choices[0][0] > CENTERLINE_MATCH_LIMIT_M:
            raise EvidenceError(f"TD directed centerline misses sample {index}")
        if (len(choices) > 1 and choices[1][0] - choices[0][0] < 0.01
                and choices[1][1] != choices[0][1]):
            raise EvidenceError(f"TD centerline match is ambiguous at sample {index}")
        matches.append(choices[0])

    sequence = []
    for index, match in enumerate(matches):
        attrs = match[2]["attributes"]
        if not sequence or sequence[-1]["object_id"] != attrs["OBJECTID"]:
            sequence.append({
                "first_sample": index,
                "object_id": attrs["OBJECTID"],
                "route_id": attrs["ROUTE_ID"],
                "travel_direction": attrs["TRAVEL_DIRECTION"],
                "street_name": attrs.get("STREET_ENAME"),
                "feature_last_updated_epoch_ms": attrs.get("LAST_UPD_DATE_V"),
            })
    if len({item["object_id"] for item in sequence}) != len(sequence):
        raise EvidenceError("TD centerline sequence reverses or re-enters a feature")
    transitions = []
    for previous, following in zip(sequence, sequence[1:]):
        left = next(item[3] for item in matches
                    if item[2]["attributes"]["OBJECTID"] == previous["object_id"])
        right = next(item[3] for item in matches
                     if item[2]["attributes"]["OBJECTID"] == following["object_id"])
        gap = math.dist(left.coords[-1], right.coords[0])
        if gap > 0.01:
            raise EvidenceError("TD centerline route sequence is not connected")
        transitions.append({
            "from_object_id": previous["object_id"],
            "to_object_id": following["object_id"],
            "endpoint_gap_m": round(gap, 6),
        })

    selected_lines = [item[3] for item in matches]
    start_point, end_point = Point(points[0]), Point(points[-1])
    endpoint_offsets = [
        min(start_point.distance(line) for line in selected_lines),
        min(end_point.distance(line) for line in selected_lines),
    ]
    relevant_stops = [
        stop for stop in route["stops"]
        if section["start_m"] - 0.001 <= stop["distance_m"] <= section["end_m"] + 0.001
    ]
    if len(relevant_stops) != 1:
        raise EvidenceError("Expected one relevant stop for the selected section")
    stop = relevant_stops[0]
    stop_point = Point(_local_to_grid(stop["point"], package["origin"]))
    stop_distance = min(stop_point.distance(line) for line in selected_lines)
    local_line = LineString(route["path"])
    game_graph_geometry = {
        "district_content_sha256": _hash(district),
        "source": district.get("source"),
        "license": district.get("license"),
        "source_timestamp": district.get("source_timestamp"),
        "supplemental_source_timestamp": district.get("supplemental_source_timestamp"),
        "entry": _nearest_graph_edges(district, local_line.interpolate(section["start_m"])),
        "endpoint": _nearest_graph_edges(district, local_line.interpolate(section["end_m"])),
        "stop": _nearest_graph_edges(district, Point(stop["point"])),
        "interpretation": (
            "Nearest finite graph edges are geometric diagnostics only, not "
            "directional route coverage, vehicle access or boarding proof."
        ),
    }

    turn_records = layers["section_turns"]["features"]
    transition_pairs = {
        (a["object_id"], b["object_id"])
        for a, b in zip(sequence, sequence[1:])
    }
    applicable_turn_rows = [
        feature for feature in turn_records
        if (feature.get("attributes", {}).get("EDGE1FID"),
            feature.get("attributes", {}).get("EDGE2FID")) in transition_pairs
    ]
    access = {}
    route_ids = {item["route_id"] for item in sequence}
    endpoint = end_point
    access["vehicle_restrictions_in_section_query"] = [
        {
            "object_id": a.get("OBJECTID"), "road_route_id": a.get("ROAD_ROUTE_ID"),
            "max_length": a.get("MAX_LENGTH"),
            "road_route_is_in_matched_section": a.get("ROAD_ROUTE_ID") in route_ids,
        }
        for f in layers["vehicle_restrictions"]["features"]
        if (a := f.get("attributes", {}))
    ]
    access["bus_only_lanes_in_section_query"] = [
        {
            "object_id": a.get("OBJECTID"), "road_route_id": a.get("ROAD_ROUTE_ID"),
            "road_route_is_in_matched_section": a.get("ROAD_ROUTE_ID") in route_ids,
        }
        for f in layers["bus_only_lanes"]["features"]
        if (a := f.get("attributes", {}))
    ]
    access["prohibition_signs_in_section_query"] = []
    for feature in layers["prohibition_signs"]["features"]:
        attrs, geometry = feature.get("attributes", {}), feature.get("geometry", {})
        if not isinstance(geometry.get("x"), (int, float)):
            continue
        access["prohibition_signs_in_section_query"].append({
            "prohibition_id": attrs.get("PROHIBITION_ID"),
            "road_route_id": attrs.get("ROAD_ROUTE_ID"),
            "included_vehicle_type": attrs.get("INC_VEH_TYPE"),
            "excluded_vehicle_type": attrs.get("EXC_VEH_TYPE"),
            "remarks": attrs.get("REMARKS"),
            "distance_to_section_endpoint_m": round(
                endpoint.distance(Point(geometry["x"], geometry["y"])), 3,
            ),
            "road_route_is_in_matched_section": attrs.get("ROAD_ROUTE_ID") in route_ids,
        })
    access["permit_access_signs_in_section_query"] = [
        {
            "object_id": a.get("OBJECTID"),
            "road_route_id": a.get("ROAD_ROUTE_ID"),
        }
        for f in layers["permit_access_signs"]["features"]
        if (a := f.get("attributes", {}))
    ]
    adjacent_prohibition = any(
        item["included_vehicle_type"] == "PLB"
        and not item["road_route_is_in_matched_section"]
        and item["distance_to_section_endpoint_m"] <= 12
        for item in access["prohibition_signs_in_section_query"]
    )
    access.update({
        "nearby_adjacent_plb_prohibition_requires_review": adjacent_prohibition,
        "section_turn_records_matching_centerline_transitions": len(applicable_turn_rows),
        "interpretation": (
            "Absent records do not prove permission; query results do not certify "
            "vehicle access or stop/curb access."
        ),
    })

    condition_report = _gmb_conditions(
        district, relations, rule["max_length_m"],
    )
    stop_matched = stop_distance <= STOP_MATCH_LIMIT_M
    source_bytes = snapshot_bytes or json.dumps(
        snapshot, sort_keys=True, ensure_ascii=False,
    ).encode("utf-8")
    return {
        "schema_version": 1,
        "kind": "offline_td_transit_road_evidence_audit",
        "status": "internal_evidence_only_not_bus_access_or_live_traffic_approval",
        "route_package_version": package["version"],
        "district_map_version": district["version"],
        "source_snapshot_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "source_provenance": {
            key: source[key] for key in (
                "dataset_url", "dataset_resource_url", "road_network_last_updated",
                "retrieved_at", "terms_url", "coordinate_reference",
            )
        },
        "section": {
            "key": list(ROUTE_KEY), "section_index": SECTION_INDEX,
            "start_m": round(section["start_m"], 3),
            "end_m": round(section["end_m"], 3),
            "length_m": round(section["end_m"] - section["start_m"], 3),
        },
        "official_centerline_alignment": {
            "status": "directed_connected_sampled_alignment",
            "sample_count": len(points),
            "maximum_sample_spacing_m": round(
                (section["end_m"] - section["start_m"]) / (len(points) - 1), 3,
            ),
            "maximum_offset_m": round(max(item[0] for item in matches), 3),
            "start_offset_m": round(matches[0][0], 3),
            "end_offset_m": round(matches[-1][0], 3),
            "endpoint_offsets_m": [round(value, 3) for value in endpoint_offsets],
            "sequence": sequence,
            "connected_transitions": transitions,
            "continuous_coverage_proven": False,
            "interpretation": (
                "Dense sampled alignment to connected TD centerlines; not a legal "
                "access decision or replacement for the game-road graph."
            ),
        },
        "relevant_stop": {
            "stop_id": stop["stop_id"], "stop_sequence": stop["stop_sequence"],
            "official_source_updated_at": stop.get("updated_at"),
            "td_centerline_distance_m": round(stop_distance, 3),
            "existing_match_bound_m": STOP_MATCH_LIMIT_M,
            "within_match_bound": stop_matched,
            "boarding_access_proven": False,
        },
        "game_graph_boundary_geometry": game_graph_geometry,
        "gmb_length_condition_evaluation": {
            "source_url": rule["source_url"],
            "effective_from": rule["effective_from"],
            "vehicle_class": "public light bus",
            "maximum_overall_length_m": rule["max_length_m"],
            "conditional_restrictions": condition_report,
            "length_conditions_inapplicable_to_gmb": condition_report["resolved_for_gmb"],
            "length_conditions_inapplicable_to_standard_buses": False,
            "td_turn_records": _turn_evidence(layers, relations),
        },
        "other_road_access_evidence": access,
        "live_eligibility": {
            "usable_for_live_buses": False,
            "blockers": [
                *([] if stop_matched else ["relevant_stop_outside_12m_centerline_bound"]),
                *(
                    ["nearby_plb_prohibition_on_adjacent_road_requires_review"]
                    if adjacent_prohibition else []
                ),
                "vehicle_specific_road_access_not_certified",
                "boarding_and_curb_access_not_proven",
                "official_centerline_alignment_is_sampled_not_continuous_proof",
            ],
        },
    }


def _fetch_json(url):
    with urlopen(url, timeout=60) as response:
        body = response.read()
    parsed = json.loads(body)
    if "error" in parsed:
        raise EvidenceError(f"Public source query failed: {parsed['error']}")
    return body, parsed


def _td_query(layer_id, where="1=1", envelope=None):
    params = {
        "where": where, "outFields": "*", "returnGeometry": "true",
        "outSR": "2326", "f": "json",
    }
    if envelope:
        params.update({
            "geometry": ",".join(str(value) for value in envelope),
            "geometryType": "esriGeometryEnvelope", "inSR": "2326",
            "spatialRel": "esriSpatialRelIntersects",
        })
    url = f"{TD_BASE}/{layer_id}/query?{urlencode(params)}"
    body, data = _fetch_json(url)
    features = data.get("features", [])
    return {
        "layer_id": layer_id, "query_url": url,
        "response_sha256": hashlib.sha256(body).hexdigest(),
        "features_sha256": _hash(features),
        "spatial_reference": data.get("spatialReference"),
        "features": features,
    }


def _road_update_date():
    with urlopen(TD_RESOURCE, timeout=60) as response:
        body = response.read()
    page = body.decode("utf-8", "replace")
    found = re.search(
        r"Last updated on\s*</div>\s*</td>\s*<td[^>]*>\s*(\d{2}/\d{2}/\d{4})",
        page, re.IGNORECASE,
    )
    if not found:
        raise EvidenceError("Cannot read the TD road-network update date")
    return datetime.strptime(found.group(1), "%d/%m/%Y").date().isoformat()


def fetch_snapshot(package, output):
    route, section = _route(package)
    _, _, points = _sample_path(route, section, package["origin"])
    envelope = (
        min(point[0] for point in points) - 30,
        min(point[1] for point in points) - 30,
        max(point[0] for point in points) + 30,
        max(point[1] for point in points) + 30,
    )
    layers = {
        "centerlines": _td_query(10, envelope=envelope),
        "section_turns": _td_query(11, envelope=envelope),
        "vehicle_restrictions": _td_query(0, envelope=envelope),
        "bus_only_lanes": _td_query(9, envelope=envelope),
        "prohibition_signs": _td_query(5, envelope=envelope),
        "permit_access_signs": _td_query(6, envelope=envelope),
        "conditional_turns": _td_query(11, "TURN_ID IN (140202, 3894)"),
    }
    edge_ids = sorted({
        feature["attributes"].get(f"EDGE{index}FID")
        for feature in layers["conditional_turns"]["features"]
        for index in range(1, 9)
        if feature.get("attributes", {}).get(f"EDGE{index}FID") is not None
    })
    layers["conditional_turn_edges"] = _td_query(
        10, "OBJECTID IN (" + ",".join(map(str, edge_ids)) + ")",
    )
    relations = []
    for relation_id in OSM_RELATIONS:
        url = f"https://api.openstreetmap.org/api/0.6/relation/{relation_id}/full.json"
        body, data = _fetch_json(url)
        relations.append({
            "relation_id": relation_id, "source_url": url,
            "response_sha256": hashlib.sha256(body).hexdigest(),
            "elements_sha256": _hash(data["elements"]),
            "elements": data["elements"],
        })
    snapshot = {
        "schema_version": 1,
        "kind": "td_transit_road_evidence_snapshot",
        "source": {
            "provider": "Hong Kong SAR Government Transport Department",
            "dataset_url": TD_DATASET, "dataset_resource_url": TD_RESOURCE,
            "feature_server_url": TD_BASE,
            "road_network_last_updated": _road_update_date(),
            "road_network_update_frequency": "monthly",
            "terms_url": TD_TERMS,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "coordinate_reference": "EPSG:2326 (Hong Kong 1980 Grid)",
            "queries_use_route_section_envelope_buffer_m": 30,
        },
        "plb_length_rule": {
            "source_url": PLB_RULE, "effective_from": "2020-07-05",
            "vehicle_class": "light bus / public light bus",
            "max_length_m": 7.5,
            "primary_text": (
                "TD states the maximum overall length of a light bus is "
                "7.5 metres, effective 5 July 2020."
            ),
        },
        "layers": layers,
        "osm_relations": relations,
        "attribution": (
            "© Hong Kong SAR Government, Transport Department, DATA.GOV.HK and "
            "CSDI; OpenStreetMap contributors (ODbL 1.0)"
        ),
    }
    snapshot["version"] = _hash(snapshot)
    Path(output).write_text(
        json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return snapshot


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    fetch = subparsers.add_parser("fetch")
    fetch.add_argument("route_package", type=Path)
    fetch.add_argument("output", type=Path)
    run = subparsers.add_parser("audit")
    run.add_argument("route_package", type=Path)
    run.add_argument("district", type=Path)
    run.add_argument("snapshot", type=Path)
    run.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "fetch":
            package = json.loads(args.route_package.read_bytes())
            if args.output.resolve() == args.route_package.resolve():
                raise EvidenceError("Output cannot overwrite the route package")
            snapshot = fetch_snapshot(package, args.output)
            print(json.dumps({
                "snapshot": str(args.output), "version": snapshot["version"],
                "layers": {key: len(value["features"])
                           for key, value in snapshot["layers"].items()},
            }, sort_keys=True))
            return 0
        protected = {
            args.route_package.resolve(), args.district.resolve(),
            args.snapshot.resolve(),
        }
        if args.output.resolve() in protected:
            raise EvidenceError("Output cannot overwrite an input")
        package_bytes = args.route_package.read_bytes()
        snapshot_bytes = args.snapshot.read_bytes()
        report = audit(
            json.loads(package_bytes), json.loads(args.district.read_bytes()),
            json.loads(snapshot_bytes), snapshot_bytes,
        )
        report["version"] = _hash(report)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps({
            "section_alignment": report["official_centerline_alignment"]["status"],
            "centerline_samples": report["official_centerline_alignment"]["sample_count"],
            "max_offset_m": report["official_centerline_alignment"]["maximum_offset_m"],
            "stop_distance_m": report["relevant_stop"]["td_centerline_distance_m"],
            "gmb_length_conditions_inapplicable": (
                report["gmb_length_condition_evaluation"]
                ["length_conditions_inapplicable_to_gmb"]
            ),
            "live_eligible": report["live_eligibility"]["usable_for_live_buses"],
        }, sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
