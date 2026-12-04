"""Preserve offline OSM lane facts for district edges; this does not build paths."""

import argparse
import hashlib
import json
import math
from pathlib import Path

if __package__:
    from .boundary_geometry import boundary_clip, project, source_content_hash
else:
    from boundary_geometry import boundary_clip, project, source_content_hash


ROOT = Path(__file__).resolve().parents[1]


class DataGap(ValueError):
    """Source data is missing, ambiguous, or inconsistent."""


def _lane_tags(tags):
    return {key: value for key, value in sorted(tags.items())
            if "lane" in key.split(":") or "lanes" in key.split(":")
            or key.split(":")[0] in {"oneway", "turn"}
            or key in {"highway", "junction", "width", "lane_markings"}}


def prepare(source, district):
    """Associate unchanged source tags and way-relative direction with district edges."""
    for map_key, source_key in (("source_timestamp", "osm3s"),
                                ("supplemental_source_timestamp", "supplemental_osm3s")):
        if district.get(map_key) and district[map_key] != source.get(source_key, {}).get("timestamp_osm_base"):
            raise DataGap(f"district {map_key} does not match the source extract")
    ways = {}
    for element in source.get("elements", []):
        if element.get("type") == "way":
            way_id = element["id"]
            previous = ways.get(way_id)
            if previous:
                if (previous.get("nodes") != element.get("nodes")
                        or (previous.get("tags") and element.get("tags")
                            and previous["tags"] != element["tags"])):
                    raise DataGap(f"OSM way {way_id}: conflicting duplicate source ways")
                if not element.get("tags"):
                    continue
            ways[way_id] = element
    source_nodes = {str(item["id"]): item for item in source.get("elements", [])
                    if item.get("type") == "node"}
    boundary_nodes = district.get("boundary_nodes", {})
    if not isinstance(boundary_nodes, dict):
        raise DataGap("district boundary provenance is invalid")
    if "boundary_nodes" in district and district.get("source_content_sha256") != source_content_hash(source):
        raise DataGap("district boundary source content hash does not match")
    verified = {}
    for node_id, info in boundary_nodes.items():
        try:
            way_id, index = info["way"], info["segment_index"]
            if type(way_id) is not int or type(index) is not int or index < 0:
                raise ValueError
            way_nodes = [str(n) for n in ways[way_id]["nodes"]]
            pair = way_nodes[index:index + 2]
            if len(pair) != 2 or info["source_nodes"] != pair:
                raise ValueError
            if node_id != f"boundary-{way_id}-{index}":
                raise ValueError
            points = [project(source_nodes[n], district["origin"]) for n in pair]
            clipped = boundary_clip(*points, district["bounds"])
            if (type(info["outside_index"]) is not int
                    or clipped is None or info["outside_index"] != clipped[1]
                    or district["nodes"][node_id] != clipped[0]
                    or district["nodes"][pair[1 - clipped[1]]] != points[1 - clipped[1]]):
                raise ValueError
            verified[node_id] = (way_id, index, pair[clipped[1]])
        except (KeyError, TypeError, IndexError, ValueError) as error:
            raise DataGap(f"boundary node {node_id}: invalid source provenance") from error
    result_ways, edges, used_boundary = {}, {}, set()
    for edge in district.get("edges", []):
        way_id, edge_id = edge["way"], edge["id"]
        if edge_id in edges:
            raise DataGap(f"edge {edge_id}: duplicate district edge")
        way = ways.get(way_id)
        if way is None:
            raise DataGap(f"edge {edge_id}: missing source OSM way {way_id}")
        if not way.get("tags", {}).get("highway"):
            raise DataGap(f"edge {edge_id}: missing highway tags for source OSM way {way_id}")
        for field, tag in (("kind", "highway"), ("lanes", "lanes")):
            if field in edge and edge[field] != way["tags"].get(tag):
                raise DataGap(f"edge {edge_id}: district {field} differs from source way {way_id}")
        nodes = [str(node) for node in way.get("nodes", [])]
        parts = edge_id.split(":")
        try:
            if len(parts) != 3 or parts[0] != str(way_id) or parts[2] != str(edge["a"]):
                raise ValueError
            index = int(parts[1])
            if index < 0 or index + 1 >= len(nodes):
                raise ValueError
            pair = []
            for node_id in (str(edge["a"]), str(edge["b"])):
                if node_id in verified:
                    boundary_way, boundary_index, source_node = verified[node_id]
                    if (boundary_way, boundary_index) != (way_id, index):
                        raise ValueError
                    used_boundary.add(node_id)
                    node_id = source_node
                pair.append(node_id)
            pair = tuple(pair)
            if pair == (nodes[index], nodes[index + 1]):
                direction = "forward"
            elif pair == (nodes[index + 1], nodes[index]):
                direction = "backward"
            else:
                raise ValueError
        except (ValueError, KeyError) as error:
            raise DataGap(f"edge {edge_id}: cannot match its segment to source way {way_id}") from error
        result_ways[str(way_id)] = {"nodes": nodes, "tags": _lane_tags(way.get("tags", {}))}
        edges[edge_id] = {"way": way_id, "direction": direction}
    if not edges:
        raise DataGap("district has no directed edges")
    if used_boundary != set(verified):
        raise DataGap("district has unused boundary provenance")
    restrictions = []
    for relation in source.get("elements", []):
        if (relation.get("type") == "relation"
                and relation.get("tags", {}).get("type") == "restriction"
                and any(member.get("type") == "way" and str(member.get("ref")) in result_ways
                        for member in relation.get("members", []))):
            restrictions.append({"id": relation["id"], "tags": relation["tags"],
                                 "members": relation["members"]})
    return {
        "map_version": district.get("version"),
        "source_timestamp": source.get("osm3s", {}).get("timestamp_osm_base"),
        "supplemental_source_timestamp": source.get("supplemental_osm3s", {}).get("timestamp_osm_base"),
        "source": "OpenStreetMap contributors",
        "license": "ODbL-1.0",
        "ways": dict(sorted(result_ways.items())),
        "edges": dict(sorted(edges.items())),
        "restrictions": sorted(restrictions, key=lambda relation: relation["id"]),
    }


def _count(tags, key, way_id):
    value = tags.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or int(value) < 1:
        raise DataGap(f"OSM way {way_id}: unsupported {key}={value!r}")
    return int(value)


def directed_lanes(package, edge_id):
    """Validate mapped directional lane count and turn indications, without inventing layout."""
    try:
        edge = package["edges"][edge_id]
        way_id = edge["way"]
        tags = package["ways"][str(way_id)]["tags"]
    except KeyError as error:
        raise DataGap(f"edge {edge_id}: missing prepared source facts") from error
    direction = edge["direction"]
    if direction not in {"forward", "backward"}:
        raise DataGap(f"edge {edge_id}: invalid way-relative direction {direction!r}")
    if any(key.endswith(":conditional") and key.startswith(("oneway:", "lanes:", "turn:lanes"))
           for key in tags):
        raise DataGap(f"OSM way {way_id}: conditional lane or direction tags require explicit handling")
    oneway = tags.get("oneway")
    if oneway is None:
        oneway = "yes" if tags.get("junction") == "roundabout" or tags.get("highway") == "motorway" else "no"
    if oneway not in {"yes", "1", "true", "-1", "no", "0", "false"}:
        raise DataGap(f"OSM way {way_id}: unsupported oneway={oneway!r}")
    one_direction = ("backward" if oneway == "-1" else "forward"
                     if oneway in {"yes", "1", "true"} else None)
    if one_direction is not None and one_direction != direction:
        raise DataGap(f"edge {edge_id}: direction conflicts with source oneway={oneway!r}")
    if "lanes:reversible" in tags or "lanes:both_ways" in tags:
        raise DataGap(f"OSM way {way_id}: shared or reversible lanes require explicit handling")
    total = _count(tags, "lanes", way_id)
    forward = _count(tags, "lanes:forward", way_id)
    backward = _count(tags, "lanes:backward", way_id)
    if one_direction and ((forward if direction == "backward" else backward) is not None):
        raise DataGap(f"OSM way {way_id}: opposing directional lanes conflict with oneway")
    if total is not None and forward is not None and backward is not None and forward + backward != total:
        raise DataGap(f"OSM way {way_id}: directional lane counts do not match lanes={total}")
    count = forward if direction == "forward" else backward
    if one_direction and total is not None:
        if count is not None and count != total:
            raise DataGap(f"OSM way {way_id}: directional lane count does not match lanes={total}")
        count = total
    if count is None:
        raise DataGap(f"edge {edge_id}: missing mapped lanes:{direction} count")
    key = f"turn:lanes:{direction}"
    if key not in tags and one_direction:
        key = "turn:lanes"
    if not one_direction and "turn:lanes" in tags:
        raise DataGap(f"OSM way {way_id}: unqualified turn:lanes on a two-way road is ambiguous")
    turns = None
    if key in tags:
        raw = tags[key]
        if not isinstance(raw, str):
            raise DataGap(f"OSM way {way_id}: invalid {key}")
        turns = [lane.split(";") if lane else [] for lane in raw.split("|")]
        if len(turns) != count or any(not item for lane in turns for item in lane):
            raise DataGap(f"OSM way {way_id}: {key} does not match {count} lanes or has empty alternatives")
        allowed = {"left", "slight_left", "sharp_left", "through", "right", "slight_right",
                   "sharp_right", "reverse", "merge_to_left", "merge_to_right", "none"}
        if any(item not in allowed for lane in turns for item in lane):
            raise DataGap(f"OSM way {way_id}: {key} has unsupported turn indication")
        if any("none" in lane and len(lane) != 1 for lane in turns):
            raise DataGap(f"OSM way {way_id}: {key} combines none with turn indications")
    return {"count": count, "turns": turns, "count_source": f"lanes:{direction}" if (
        (forward if direction == "forward" else backward) is not None) else "lanes",
        "turn_source": key if turns is not None else None}


def validate_corridor_width(corridor_width_m, vehicle_envelope_width_m, clearance_m=0):
    """Check supplied transverse envelope only, not a swept turn or verified geometry."""
    for name, value, allow_zero in (
        ("corridor width", corridor_width_m, False),
        ("vehicle envelope width", vehicle_envelope_width_m, False),
        ("clearance", clearance_m, True),
    ):
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < 0 or (not allow_zero and value == 0)):
            raise DataGap(f"missing or invalid {name} in metres: {value!r}")
    required = vehicle_envelope_width_m + 2 * clearance_m
    if corridor_width_m < required:
        raise DataGap(f"corridor width {corridor_width_m}m is less than required {required}m")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "data/source.osm.json")
    parser.add_argument("--district", type=Path, default=ROOT / "data/district.json")
    args = parser.parse_args()
    try:
        raw = args.source.read_bytes()
        package = prepare(json.loads(raw), json.loads(args.district.read_bytes()))
        package["source_sha256"] = hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Lane preparation data gap: {error}\n")
    print(json.dumps(package, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
