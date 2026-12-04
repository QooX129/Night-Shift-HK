"""Prepare inferred directed lane paths and junction connections from retained map data.

The package contains ``lanes`` (edge-oriented centerline segments, tags and
provenance), topological ``connections`` (turn kind and inferred or supplied
geometry), exact ``signals.locations`` from source nodes, and per-envelope
``corridor_clearance`` / ``vehicle_clearance`` estimates. Turn curves are
explicitly labelled inferences unless supplied with provenance. Vehicle
dimensions are never invented: the optional shared-archetype audit uses
explicitly estimated render dimensions, not collider-validated dimensions.
No audit result certifies safety or replaces surveyed geometry. Clearance is
``fits`` only when the conservative lower bound is nonnegative;
``does_not_fit`` means a sampled pose violates clearance; a negative bound
without a sampled violation is ``not_proven_to_fit``.
"""

import argparse
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.prepare_lanes import DataGap, directed_lanes, prepare
from transport_simulation import TRAFFIC_ARCHETYPE_DIMENSIONS

SAMPLE_STEP_M = 0.25
CLEARANCE_SAMPLE_STEP_M = 0.5


def _shared_archetype_envelopes():
    return {
        name: {
            "length_m": dimensions["length"],
            "width_m": dimensions["width"],
            "clearance_m": 0,
            "provenance": (
                "estimated:shared prototype render dimensions; "
                "zero additional clearance; not collider-validated"
            ),
        }
        for name, dimensions in sorted(TRAFFIC_ARCHETYPE_DIMENSIONS.items())
    }


def _finite(value, label, positive=False, allow_negative=False):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or (value < 0 and not allow_negative)
            or (positive and value == 0)):
        raise DataGap(f"missing or invalid {label}: {value!r}")
    return float(value)


def _width_number(value):
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def _unit(a, b):
    length = math.dist(a, b)
    if length <= 0:
        raise DataGap("zero-length district edge")
    return (b[0] - a[0]) / length, (b[1] - a[1]) / length


def _left(unit):
    return unit[1], -unit[0]


def _lane_data(package, edge_id):
    facts = directed_lanes(package, edge_id)
    return facts["count"], facts["turns"], facts["count_source"], facts["turn_source"]


def _one_way(tags):
    value = tags.get("oneway")
    if value is None:
        return tags.get("junction") == "roundabout" or tags.get("highway") == "motorway"
    if value in {"yes", "1", "true", "-1"}:
        return True
    if value in {"no", "0", "false"}:
        return False
    return False


def _edge_width(edge, tags, widths):
    way, a, b = str(edge["way"]), str(edge["a"]), str(edge["b"])
    values = widths.get("values", {})
    for key in (f"{way}:{a}:{b}", f"{way}:{b}:{a}"):
        record = values.get(key)
        if isinstance(record, dict):
            number = _width_number(record.get("width"))
            if number is not None:
                return number, record.get("source", "road-widths input")
    number = _width_number(tags.get("width"))
    if number is not None:
        return number, "mapped:width"
    return None, None


def _turn_kind(incoming, outgoing):
    first, second = _unit(incoming[0], incoming[1]), _unit(outgoing[0], outgoing[1])
    dot = max(-1.0, min(1.0, first[0] * second[0] + first[1] * second[1]))
    cross = first[0] * second[1] - first[1] * second[0]
    angle = math.degrees(math.atan2(-cross, dot))
    if abs(angle) < 35:
        return "through"
    if abs(angle) > 145:
        return "reverse"
    return "left" if angle > 0 else "right"


def _allowed_turn(indications, kind):
    if indications is None:
        return kind != "reverse"
    aliases = {
        "left": {"left", "slight_left", "sharp_left"},
        "through": {"through"},
        "right": {"right", "slight_right", "sharp_right"},
        "reverse": {"reverse"},
    }
    return any(indication in aliases[kind] for indication in indications)


def _resample(path, sample_step=SAMPLE_STEP_M):
    result = []
    for a, b in zip(path, path[1:]):
        length = math.dist(a, b)
        steps = max(1, math.ceil(length / sample_step))
        result.extend([
            [a[0] + (b[0] - a[0]) * step / steps,
             a[1] + (b[1] - a[1]) * step / steps]
            for step in range(steps)
        ])
    result.append(path[-1])
    return result


def _infer_turn_geometry(incoming, outgoing):
    """Estimate a smooth connector from lane tangents, without survey geometry."""
    incoming_length = math.dist(incoming["geometry"][0], incoming["geometry"][-1])
    outgoing_length = math.dist(outgoing["geometry"][0], outgoing["geometry"][-1])
    trim = min(3.0, incoming_length / 4, outgoing_length / 4)
    if trim < 0.25:
        return None, "adjacent lane segments are too short to infer a connector"

    in_direction = _unit(*incoming["geometry"])
    out_direction = _unit(*outgoing["geometry"])
    start = [incoming["geometry"][-1][0] - in_direction[0] * trim,
             incoming["geometry"][-1][1] - in_direction[1] * trim]
    end = [outgoing["geometry"][0][0] + out_direction[0] * trim,
           outgoing["geometry"][0][1] + out_direction[1] * trim]
    if math.dist(start, end) < 0.25:
        return None, "turn connector endpoints are coincident"

    handle = trim * 0.75
    control_1 = [start[0] + in_direction[0] * handle,
                 start[1] + in_direction[1] * handle]
    control_2 = [end[0] - out_direction[0] * handle,
                 end[1] - out_direction[1] * handle]
    points = []
    for step in range(17):
        t = step / 16
        inverse = 1 - t
        points.append([
            inverse ** 3 * start[0] + 3 * inverse ** 2 * t * control_1[0]
            + 3 * inverse * t ** 2 * control_2[0] + t ** 3 * end[0],
            inverse ** 3 * start[1] + 3 * inverse ** 2 * t * control_1[1]
            + 3 * inverse * t ** 2 * control_2[1] + t ** 3 * end[1],
        ])
    if any(math.dist(a, b) == 0 for a, b in zip(points, points[1:])):
        return None, "inferred connector contains a zero-length segment"
    return points, None


def _point_segment_distance(point, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length_squared = dx * dx + dy * dy
    if length_squared == 0:
        return math.dist(point, a)
    fraction = max(0.0, min(1.0, ((point[0] - a[0]) * dx
                                  + (point[1] - a[1]) * dy) / length_squared))
    return math.dist(point, (a[0] + fraction * dx, a[1] + fraction * dy))


def _corridor_path_margin(path, corridors):
    """Conservatively check the path polyline against connected road corridors."""
    if not corridors:
        return None
    points = _resample(path)
    sample_step = max(math.dist(a, b) for a, b in zip(points, points[1:]))
    minimum = math.inf
    for point in points:
        margin = max((corridor_width / 2 - _point_segment_distance(point, a, b)
                      for a, b, corridor_width in corridors), default=-math.inf)
        minimum = min(minimum, margin)
    return minimum - sample_step / 2


def _swept_margin(path, envelope, corridors):
    """Bound translation, rotation, and body-grid gaps in the sampled vehicle sweep."""
    length, width, clearance = (envelope["length_m"], envelope["width_m"],
                               envelope["clearance_m"])
    if not corridors:
        return None, None, None
    body_sample_margin = CLEARANCE_SAMPLE_STEP_M * math.sqrt(2) / 2
    minimum_lower_bound = math.inf
    minimum_sampled_margin = math.inf
    points = _resample(path, CLEARANCE_SAMPLE_STEP_M)
    segments = [(a, b, _unit(a, b)) for a, b in zip(points, points[1:])]
    maximum_rotation_bound = 0.0
    corner_turns = [0.0] * len(points)
    for index in range(1, len(points) - 1):
        incoming, outgoing = segments[index - 1][2], segments[index][2]
        angle = abs(math.atan2(incoming[0] * outgoing[1] - incoming[1] * outgoing[0],
                               incoming[0] * outgoing[0] + incoming[1] * outgoing[1]))
        corner_turns[index] = angle

    longitudinal = max(1, math.ceil(length / CLEARANCE_SAMPLE_STEP_M))
    lateral = max(1, math.ceil(width / CLEARANCE_SAMPLE_STEP_M))
    rotation_radius = math.hypot(length / 2, width / 2)
    for index, center in enumerate(points):
        adjacent = ([segments[index - 1]] if index else [])
        if index < len(segments):
            adjacent.append(segments[index])
        translation_bound = max(math.dist(a, b) for a, b, _ in adjacent) / 2
        rotation_bound = rotation_radius * corner_turns[index] / 2
        maximum_rotation_bound = max(maximum_rotation_bound, rotation_bound)
        for _, _, heading in adjacent:
            side = _left(heading)
            pose_margin = math.inf
            for i in range(longitudinal + 1):
                along = (i / longitudinal - 0.5) * length
                for j in range(lateral + 1):
                    across = (j / lateral - 0.5) * width
                    point = (center[0] + heading[0] * along + side[0] * across,
                             center[1] + heading[1] * along + side[1] * across)
                    margin = max((corridor_width / 2 - clearance
                                  - _point_segment_distance(point, a, b)
                                  for a, b, corridor_width in corridors),
                                 default=-math.inf)
                    pose_margin = min(pose_margin, margin)
            minimum_sampled_margin = min(minimum_sampled_margin, pose_margin)
            minimum_lower_bound = min(
                minimum_lower_bound,
                pose_margin - body_sample_margin - translation_bound - rotation_bound)
    return minimum_lower_bound, minimum_sampled_margin, maximum_rotation_bound


def _clearance_summary(lanes, connections, envelopes):
    summary = {}
    for name in sorted(envelopes):
        lane_counts = {"fits": 0, "does_not_fit": 0}
        for lane in lanes:
            status = "fits" if lane["corridor_clearance"][name] else "does_not_fit"
            lane_counts[status] += 1
        turn_counts = {}
        for connection in connections:
            status = connection["vehicle_clearance"][name]["status"]
            turn_counts[status] = turn_counts.get(status, 0) + 1
        summary[name] = {
            "lane_corridors": lane_counts,
            "turn_connections": dict(sorted(turn_counts.items())),
        }
    return {
        "evidence": "estimate; not-survey-verified; not-safety-certified",
        "method": (
            "shared prototype render dimensions; 0.5m sampled rectangular sweeps "
            "with translation and rotation bounds"
        ),
        "vehicles": summary,
    }


def _restriction_blocks(restrictions, from_way, to_way, via):
    for relation in restrictions:
        tags = relation.get("tags", {})
        members = relation.get("members", [])
        from_ways = {str(m.get("ref")) for m in members
                     if m.get("type") == "way" and m.get("role") == "from"}
        to_ways = {str(m.get("ref")) for m in members
                   if m.get("type") == "way" and m.get("role") == "to"}
        via_nodes = {str(m.get("ref")) for m in members
                     if m.get("type") == "node" and m.get("role") == "via"}
        if str(from_way) not in from_ways or str(via) not in via_nodes:
            continue
        restriction = tags.get("restriction")
        conditional = any(key.startswith("restriction:") and key.endswith(":conditional")
                          for key in tags)
        if conditional:
            conditional_value = tags.get("restriction:conditional")
            if not isinstance(restriction, str) and isinstance(conditional_value, str):
                restriction = conditional_value.split("@", 1)[0].strip()
            if not isinstance(restriction, str) or not (
                    restriction.startswith("no_") or restriction.startswith("only_")):
                return True, True
            if (restriction.startswith("no_") and str(to_way) in to_ways) or (
                    restriction.startswith("only_") and str(to_way) not in to_ways):
                return True, True
        elif isinstance(restriction, str) and restriction.startswith("no_"):
            if str(to_way) in to_ways:
                return True, False
        elif isinstance(restriction, str) and restriction.startswith("only_"):
            if str(to_way) not in to_ways:
                return True, False
    return False, False


def prepare_lane_paths(package, district, widths, vehicle_envelopes=None, source=None,
                       turn_geometries=None):
    """Return paths, possible connections, exact signal locations and clearance evidence."""
    if not all(isinstance(value, dict) for value in (package, district, widths)):
        raise DataGap("lane package, district, and road widths must be objects")
    if vehicle_envelopes is not None and not isinstance(vehicle_envelopes, dict):
        raise DataGap("vehicle envelopes must be an object keyed by vehicle type")
    envelopes = {}
    for name, value in (vehicle_envelopes or {}).items():
        if not isinstance(name, str) or not name or not isinstance(value, dict):
            raise DataGap("invalid supplied vehicle envelope")
        provenance = value.get("provenance", "caller-supplied")
        if not isinstance(provenance, str) or not provenance.strip():
            raise DataGap(f"invalid {name} envelope provenance")
        envelopes[name] = {
            "length_m": _finite(value.get("length_m"), f"{name} length", positive=True),
            "width_m": _finite(value.get("width_m"), f"{name} width", positive=True),
            "clearance_m": _finite(value.get("clearance_m"), f"{name} clearance"),
            "provenance": provenance,
        }
    if turn_geometries is not None and not isinstance(turn_geometries, list):
        raise DataGap("approved turn geometries must be a list")
    approved_turns = {}
    for item in turn_geometries or []:
        if (not isinstance(item, dict) or not item.get("from_lane")
                or not item.get("to_lane") or not item.get("via")
                or not isinstance(item.get("provenance"), str) or not item["provenance"].strip()):
            raise DataGap("approved turn geometry requires lane ids, via node, and provenance")
        geometry = item.get("geometry")
        if not isinstance(geometry, list) or len(geometry) < 2:
            raise DataGap("approved turn geometry requires at least two points")
        points = []
        for point in geometry:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise DataGap("approved turn geometry has an invalid point")
            points.append([_finite(point[0], "turn x", allow_negative=True),
                           _finite(point[1], "turn y", allow_negative=True)])
        if any(math.dist(a, b) == 0 for a, b in zip(points, points[1:])):
            raise DataGap("approved turn geometry contains a zero-length segment")
        key = (item["from_lane"], item["to_lane"], str(item["via"]))
        if key in approved_turns:
            raise DataGap("duplicate approved turn geometry")
        approved_turns[key] = {
            "geometry": points, "provenance": item["provenance"],
        }

    nodes = district.get("nodes", {})
    if not isinstance(nodes, dict):
        raise DataGap("district nodes are missing or invalid")
    diagnostics, road_edges, lane_records = [], {}, {}
    for edge in district.get("edges", []):
        edge_id = edge.get("id")
        try:
            direction = package["edges"][edge_id]["direction"]
            way_id = package["edges"][edge_id]["way"]
            tags = package["ways"][str(way_id)]["tags"]
            count, turns, count_source, turn_source = _lane_data(package, edge_id)
            a, b = nodes[str(edge["a"])], nodes[str(edge["b"])]
            if len(a) != 2 or len(b) != 2:
                raise DataGap(f"edge {edge_id}: invalid node coordinates")
            corridor_width, width_source = _edge_width(edge, tags, widths)
            if corridor_width is None:
                raise DataGap(f"edge {edge_id}: missing mapped or prepared corridor width")
            _unit(a, b)
            road_edges[edge_id] = {
                "edge": edge, "way": way_id, "direction": direction,
                "tags": tags, "a": a, "b": b, "width": corridor_width,
                "width_source": width_source,
            }
            lane_records[edge_id] = (count, turns, count_source, turn_source)
        except (KeyError, TypeError, DataGap) as error:
            diagnostics.append({"code": "lane_or_geometry_data_gap",
                                "edge": edge_id, "detail": str(error)})

    counts_by_segment = {}
    edges_by_node = {}
    for edge_id, record in road_edges.items():
        edge = record["edge"]
        segment_key = (str(record["way"]), frozenset((str(edge["a"]), str(edge["b"]))))
        counts_by_segment.setdefault(segment_key, []).append(
            (edge_id, lane_records[edge_id][0]))
        for node in (str(edge["a"]), str(edge["b"])):
            edges_by_node.setdefault(node, set()).add(edge_id)

    lanes = []
    for edge_id, record in road_edges.items():
        edge = record["edge"]
        count, turns, count_source, turn_source = lane_records[edge_id]
        one_way = _one_way(record["tags"])
        if not one_way and record["tags"].get("lanes"):
            total = int(record["tags"]["lanes"])
        elif one_way:
            total = count
        else:
            segment_key = (str(record["way"]),
                           frozenset((str(edge["a"]), str(edge["b"]))))
            opposite_counts = [other_count for other_id, other_count
                               in counts_by_segment[segment_key] if other_id != edge_id]
            total = count + (opposite_counts[0] if opposite_counts else count)
            if not opposite_counts:
                diagnostics.append({"code": "opposing_lane_count_inferred",
                                    "edge": edge_id, "assumption": "equal direction counts"})
        if not one_way and record["tags"].get("lanes") and not (
                record["tags"].get("lanes:forward") and record["tags"].get("lanes:backward")):
            diagnostics.append({"code": "opposing_lane_count_inferred",
                                "edge": edge_id,
                                "assumption": "total lanes minus mapped direction count"})
        if total < count:
            diagnostics.append({"code": "invalid_total_lane_count", "edge": edge_id})
            continue
        lane_width = record["width"] / total
        direction_vector = _unit(record["a"], record["b"])
        normal = _left(direction_vector)
        for lane_index in range(count):
            if one_way:
                offset = record["width"] / 2 - (lane_index + 0.5) * lane_width
            else:
                offset = record["width"] / 2 - (lane_index + 0.5) * lane_width
            lane_geometry = [
                [record["a"][0] + normal[0] * offset,
                 record["a"][1] + normal[1] * offset],
                [record["b"][0] + normal[0] * offset,
                 record["b"][1] + normal[1] * offset],
            ]
            lane_id = f"{edge_id}#lane:{lane_index}"
            if turns is not None and not any(
                    _allowed_turn(turns[lane_index], kind)
                    for kind in ("left", "through", "right", "reverse")):
                diagnostics.append({"code": "turn_indications_unresolved", "lane": lane_id,
                                    "detail": "no mapped junction turn indication"})
            corridor_fits = {
                name: record["width"] >= envelope["width_m"] + 2 * envelope["clearance_m"]
                for name, envelope in envelopes.items()
            }
            lanes.append({
                "id": lane_id, "edge": edge_id, "way": record["way"],
                "from_node": str(edge["a"]), "to_node": str(edge["b"]),
                "way_direction": record["direction"],
                "index": lane_index, "geometry": lane_geometry,
                "turns": turns[lane_index] if turns is not None else None,
                "corridor_width_m": record["width"],
                "corridor_width_source": record["width_source"],
                "corridor_clearance": corridor_fits,
                "provenance": {
                    "lane_count": f"mapped:{count_source}",
                    "direction": "mapped:source-way-node-order",
                    "lane_center": "inferred:offset-from-road-centerline",
                    "turn_indications": f"mapped:{turn_source}" if turn_source
                    else "inferred:no-mapped-turn-lane-data",
                    "geometry": "derived-map-geometry; not-survey-verified",
                },
            })

    by_arrival = {}
    for lane in lanes:
        by_arrival.setdefault(lane["from_node"], []).append(lane)
    connections, used_turns = [], set()
    missing_approved_geometry = 0
    for incoming in lanes:
        junction = incoming["to_node"]
        for outgoing in by_arrival.get(junction, []):
            if incoming["edge"] == outgoing["edge"]:
                continue
            in_record, out_record = road_edges[incoming["edge"]], road_edges[outgoing["edge"]]
            kind = _turn_kind([in_record["a"], in_record["b"]],
                              [out_record["a"], out_record["b"]])
            blocked, conditional = _restriction_blocks(
                package.get("restrictions", []), incoming["way"], outgoing["way"], junction)
            if blocked:
                if conditional:
                    diagnostics.append({"code": "conditional_turn_restriction_unresolved",
                                        "from_edge": incoming["edge"],
                                        "to_edge": outgoing["edge"], "via": junction})
                continue
            if not _allowed_turn(incoming["turns"], kind):
                continue
            same_level = (in_record["edge"].get("layer", "0")
                          == out_record["edge"].get("layer", "0"))
            approved = approved_turns.get((incoming["id"], outgoing["id"], junction))
            if not same_level:
                diagnostics.append({"code": "turn_geometry_layer_mismatch",
                                    "from_lane": incoming["id"],
                                    "to_lane": outgoing["id"], "via": junction})
                approved = None
            if approved:
                if (_point_segment_distance(approved["geometry"][0], *incoming["geometry"]) > 0.75
                        or _point_segment_distance(approved["geometry"][-1],
                                                   *outgoing["geometry"]) > 0.75):
                    diagnostics.append({"code": "approved_turn_geometry_not_connected",
                                        "from_lane": incoming["id"],
                                        "to_lane": outgoing["id"], "via": junction})
                    approved = None
                else:
                    used_turns.add((incoming["id"], outgoing["id"], junction))
            inferred_reason = None
            if approved:
                path = approved["geometry"]
                geometry_provenance = approved["provenance"]
            elif not same_level:
                path = None
                inferred_reason = "connected edges have different or unverified road layers"
                geometry_provenance = "not-inferred:layer-mismatch"
            elif kind == "reverse":
                path = None
                inferred_reason = "reverse-turn geometry is ambiguous without mapped paths"
                geometry_provenance = "not-inferred:ambiguous-reverse-turn"
            else:
                path, inferred_reason = _infer_turn_geometry(incoming, outgoing)
                geometry_provenance = (
                    "inferred:cubic-bezier-from-directed-lane-centrelines"
                    if path else "not-inferred:insufficient-lane-geometry")
            if inferred_reason:
                diagnostics.append({
                    "code": "turn_geometry_inference_ambiguous",
                    "from_lane": incoming["id"], "to_lane": outgoing["id"],
                    "via": junction, "detail": inferred_reason,
                })
            support = {
                edge_id for edge_id in edges_by_node.get(junction, ())
                if road_edges[edge_id]["edge"].get("layer", "0")
                == in_record["edge"].get("layer", "0")
            }
            support.update((incoming["edge"], outgoing["edge"]))
            corridors = []
            for edge_id in support:
                record = road_edges[edge_id]
                corridors.append((record["a"], record["b"], record["width"]))
            candidate_geometry_provenance = geometry_provenance
            geometry_validation = {
                "status": "not_assessed_missing_turn_geometry",
                "minimum_margin_m": None,
                "evidence": "not-assessed",
            }
            if path:
                corridor_margin = _corridor_path_margin(path, corridors)
                geometry_validation = {
                    "status": ("within_connected_road_corridor" if corridor_margin >= 0
                               else "outside_connected_road_corridor"),
                    "minimum_margin_m": round(corridor_margin, 3),
                    "evidence": "sampled-conservative-bound; not-survey-verified",
                }
                if corridor_margin < 0:
                    diagnostics.append({
                        "code": "turn_geometry_outside_connected_corridor",
                        "from_lane": incoming["id"], "to_lane": outgoing["id"],
                        "via": junction, "minimum_margin_m": round(corridor_margin, 3),
                    })
                    path = None
                    geometry_provenance = "not-usable:outside-connected-road-corridor"
            swept = {}
            for name, envelope in envelopes.items():
                margin, sampled_margin, rotation_bound = (
                    _swept_margin(path, envelope, corridors)
                    if path else (None, None, None))
                swept[name] = {
                    "status": ("does_not_fit" if sampled_margin is not None and sampled_margin < 0
                               else "fits" if margin is not None and margin >= 0
                               else "not_proven_to_fit" if margin is not None
                               else "not_assessed_missing_turn_geometry"),
                    "conservative_margin_lower_bound_m": (
                        round(margin, 3) if margin is not None else None),
                    "minimum_sampled_margin_m": (
                        round(sampled_margin, 3) if sampled_margin is not None else None),
                    "rotational_sweep_bound_m": (round(rotation_bound, 3)
                                                 if rotation_bound is not None else None),
                    "method": ("sampled_rectangular_sweep_with_0.5m_translation_and_rotation_bounds"
                               if path else "not_assessed"),
                    "evidence": "estimate; not-survey-verified" if path else "not-assessed",
                    "envelope_provenance": envelope["provenance"],
                    "corridor_width_sources": sorted({
                        road_edges[edge_id]["width_source"] for edge_id in support
                    }),
                }
            if not path and envelopes:
                missing_approved_geometry += 1
            connections.append({
                "from_lane": incoming["id"], "to_lane": outgoing["id"],
                "via": junction, "turn": kind, "geometry": path,
                "geometry_validation": geometry_validation,
                "vehicle_clearance": swept,
                "provenance": {
                    "turn_permission": "mapped:turn-lane-indication"
                    if incoming["turns"] is not None else "inferred:node-connectivity",
                    "receiving_lane": "inferred:connected-lane",
                    "restriction": "mapped:source-restrictions-checked",
                    "geometry": geometry_provenance,
                    **({"geometry_candidate": candidate_geometry_provenance}
                       if geometry_validation["status"] == "outside_connected_road_corridor"
                       else {}),
                },
            })
    if missing_approved_geometry:
        diagnostics.append({"code": "turn_geometry_unavailable_for_clearance",
                            "connection_count": missing_approved_geometry})
    for key in approved_turns.keys() - used_turns:
        diagnostics.append({"code": "unused_approved_turn_geometry",
                            "from_lane": key[0], "to_lane": key[1], "via": key[2]})

    elements = source.get("elements", []) if isinstance(source, dict) else None
    signal_nodes = [
        {"node": str(item["id"]), "point": nodes[str(item["id"])],
         "provenance": "mapped:OSM-highway-traffic_signals"}
        for item in (elements or [])
        if item.get("type") == "node" and item.get("tags", {}).get("highway") == "traffic_signals"
        and str(item.get("id")) in nodes
    ]
    signal_status = ("mapped_locations_available" if signal_nodes else
                     "no_mapped_signals_in_source_extract" if elements is not None else
                     "signal_source_not_provided")
    if not envelopes:
        diagnostics.append({"code": "vehicle_envelopes_not_provided",
                            "detail": "swept clearance was not assessed"})
    result = {
        "schema_version": 1,
        "geometry_status": "derived-map-geometry; not-survey-verified",
        "coordinate_system": "district local metres; x east, y south",
        "lanes": sorted(lanes, key=lambda lane: lane["id"]),
        "connections": sorted(connections, key=lambda connection:
                              (connection["from_lane"], connection["to_lane"])),
        "signals": {"status": signal_status, "locations": signal_nodes,
                    "phases": "not-prepared"},
        "vehicle_envelopes": envelopes,
        "diagnostics": diagnostics,
    }
    if envelopes:
        result["vehicle_clearance_audit"] = _clearance_summary(lanes, connections, envelopes)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "data/source.osm.json")
    parser.add_argument("--district", type=Path, default=ROOT / "data/district.json")
    parser.add_argument("--widths", type=Path, default=ROOT / "data/road-widths.json")
    parser.add_argument("--vehicle-envelopes", type=Path)
    parser.add_argument("--turn-geometries", type=Path)
    parser.add_argument(
        "--shared-archetypes", action="store_true",
        help="audit with explicitly estimated shared render dimensions (not collider-validated)",
    )
    args = parser.parse_args(argv)
    try:
        source = json.loads(args.source.read_bytes())
        district = json.loads(args.district.read_bytes())
        widths = json.loads(args.widths.read_bytes())
        if args.shared_archetypes and args.vehicle_envelopes:
            raise DataGap("choose either --shared-archetypes or --vehicle-envelopes")
        envelopes = (json.loads(args.vehicle_envelopes.read_bytes())
                     if args.vehicle_envelopes else None)
        if args.shared_archetypes:
            envelopes = _shared_archetype_envelopes()
        turn_geometries = (json.loads(args.turn_geometries.read_bytes())
                           if args.turn_geometries else None)
        package = prepare(source, district)
        result = prepare_lane_paths(package, district, widths, envelopes, source,
                                    turn_geometries)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Lane path preparation data gap: {error}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
