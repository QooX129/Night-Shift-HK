"""Download one bounded OSM extract and build the game's attributed road graph."""

import argparse
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request
if __package__:
    from .prepare_road_widths import build as build_road_widths
    from .boundary_geometry import boundary_clip, source_content_hash
else:
    from prepare_road_widths import build as build_road_widths
    from boundary_geometry import boundary_clip, source_content_hash

ROOT = Path(__file__).resolve().parents[1]
BOUNDS = (22.304, 114.161, 22.324, 114.178)
LAT, LON = 22.314, 114.1695
SCALE_X = 111_320 * math.cos(math.radians(LAT))
SCALE_Y = 111_320
ROAD_TYPES = {
    "motorway", "trunk", "motorway_link", "trunk_link",
    "primary", "secondary", "tertiary", "unclassified", "residential",
    "living_street", "service", "primary_link", "secondary_link", "tertiary_link",
}
QUERY = """
[out:json][timeout:90];
(
 way["highway"~"^(motorway|trunk|motorway_link|trunk_link|primary|secondary|tertiary|unclassified|residential|living_street|service|primary_link|secondary_link|tertiary_link)$"](22.304,114.161,22.324,114.178);
 way["building"](22.304,114.161,22.324,114.178);
 way["leisure"="park"](22.304,114.161,22.324,114.178);
 nwr["tourism"~"^(attraction|hotel|hostel|museum|gallery|guest_house)$"](22.304,114.161,22.324,114.178);
 nwr["amenity"~"^(arts_centre|cinema|community_centre|hospital|clinic|library|marketplace|restaurant|school|theatre|university|place_of_worship)$"](22.304,114.161,22.324,114.178);
 nwr["shop"~"^(department_store|mall|supermarket)$"](22.304,114.161,22.324,114.178);
 nwr["leisure"~"^(park|sports_centre|stadium|garden)$"](22.304,114.161,22.324,114.178);
 nwr["railway"="station"](22.304,114.161,22.324,114.178);
 nwr["amenity"="taxi"](22.304,114.161,22.324,114.178);
 nwr["amenity"="parking"](22.304,114.161,22.324,114.178);
 node["entrance"](22.304,114.161,22.324,114.178);
 node["highway"~"^(entrance|crossing|traffic_signals|bus_stop)$"](22.304,114.161,22.324,114.178);
 node["public_transport"~"^(stop_position|platform)$"](22.304,114.161,22.324,114.178);
 relation["type"="site"](22.304,114.161,22.324,114.178);
 relation["type"="restriction"](22.304,114.161,22.324,114.178);
);
out body;
>>;
out skel qt;
"""


def xy(lat: float, lon: float) -> list[float]:
    return [round((lon - LON) * SCALE_X, 2), round((LAT - lat) * SCALE_Y, 2)]


def taxi_restricted(tags: dict) -> bool:
    for key in ("taxi", "motorcar", "motor_vehicle", "vehicle", "access"):
        if tags.get(key):
            return tags[key] not in {"yes", "designated", "permissive"}
    return False


def download(destination: Path) -> None:
    payload = urllib.parse.urlencode({"data": QUERY}).encode()
    failures = []
    for endpoint in (
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
    ):
        request = urllib.request.Request(
            endpoint, data=payload,
            headers={"User-Agent": "HongKongTaxiPrototype/0.1 (bounded offline map preparation)"},
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                raw = response.read()
            parsed = json.loads(raw)
            if parsed.get("remark") or not parsed.get("elements"):
                raise ValueError(f"Incomplete Overpass response: {parsed.get('remark')}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(raw)
            return
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            failures.append(f"{endpoint}: {error}")
            print(f"Map source failed: {failures[-1]}")
    raise RuntimeError("No map extract downloaded. " + "; ".join(failures))


def add_boundary_segments(elements, points, nodes, edges, bounds):
    boundary_nodes = {}
    templates = {edge["way"]: edge for edge in edges}
    edge_ids = {edge["id"] for edge in edges}
    for way in (e for e in elements if e["type"] == "way" and e["id"] in templates):
        ids = [str(n) for n in way.get("nodes", [])]
        tags = way.get("tags", {})
        if tags.get("highway") not in ROAD_TYPES or tags.get("area") == "yes":
            continue
        oneway = tags.get("oneway", "yes" if tags.get("junction") == "roundabout"
                          or tags["highway"] == "motorway" else "no")
        for index, (a, b) in enumerate(zip(ids, ids[1:])):
            clipped = boundary_clip(points[a], points[b], bounds)
            if clipped is None:
                continue
            point, outside_index = clipped
            inside = b if outside_index == 0 else a
            if inside not in nodes:
                continue
            synthetic = f"boundary-{way['id']}-{index}"
            if synthetic in points or synthetic in nodes:
                raise ValueError(f"Duplicate synthetic boundary node {synthetic}")
            first, second = (synthetic, b) if outside_index == 0 else (a, synthetic)
            pairs = ([(first, second)] if oneway in {"yes", "1", "true"} else
                     [(second, first)] if oneway == "-1" else
                     [(first, second), (second, first)])
            length = round(math.dist(point, nodes[inside]), 2)
            if length == 0:
                continue
            nodes[synthetic] = point
            boundary_nodes[synthetic] = {
                "way": way["id"], "segment_index": index,
                "source_nodes": [a, b], "outside_index": outside_index,
            }
            for start, end in pairs:
                edge = dict(templates[way["id"]], id=f"{way['id']}:{index}:{start}",
                            a=start, b=end, length=length)
                if edge["id"] in edge_ids:
                    raise ValueError(f"Duplicate clipped edge {edge['id']}")
                edge_ids.add(edge["id"])
                edges.append(edge)
    return boundary_nodes


def build(raw_path: Path, output: Path, *, clip_boundaries=False) -> None:
    if clip_boundaries and output.parent.resolve().is_relative_to((ROOT / "data").resolve()):
        raise ValueError("Boundary-clipped maps must be built outside the production data directory")
    raw_bytes = raw_path.read_bytes()
    source = json.loads(raw_bytes)
    elements = source["elements"]
    osm_nodes = {e["id"]: e for e in elements if e["type"] == "node"}
    points = {str(k): xy(v["lat"], v["lon"]) for k, v in osm_nodes.items()}
    south, west, north, east = BOUNDS
    top_left, bottom_right = xy(north, west), xy(south, east)
    edges = []
    backdrop = []
    used_nodes = set()
    way_ids = set()
    for way in (e for e in elements if e["type"] == "way"):
        tags = way.get("tags", {})
        ids = [str(n) for n in way.get("nodes", [])]
        if any(n not in points for n in ids):
            raise ValueError(f"Missing geometry for OSM way {way['id']}")
        if tags.get("building") == "roof":
            backdrop.append({"kind": "roof", "osm_way": way["id"], "points": [points[n] for n in ids]})
        elif "building" in tags or tags.get("leisure") == "park":
            shape = {
                "kind": "park" if tags.get("leisure") == "park" else "building",
                "points": [points[n] for n in ids],
            }
            if shape["kind"] == "park" and tags.get("layer", "0") not in {"0", ""}:
                shape["layer"] = tags["layer"]
                shape["osm_way"] = way["id"]
            backdrop.append(shape)
        if tags.get("highway") not in ROAD_TYPES:
            continue
        if tags.get("area") == "yes":
            continue
        restricted = taxi_restricted(tags)
        oneway = tags.get("oneway", "yes" if tags.get("junction") == "roundabout"
                          or tags["highway"] == "motorway" else "no")
        for index, (a, b) in enumerate(zip(ids, ids[1:])):
            pa, pb = points[a], points[b]
            if not all(top_left[0] <= p[0] <= bottom_right[0] and top_left[1] <= p[1] <= bottom_right[1] for p in (pa, pb)):
                continue
            length = math.dist(pa, pb)
            if length == 0:
                continue
            pairs = [(a, b)] if oneway in {"yes", "1", "true"} else [(b, a)] if oneway == "-1" else [(a, b), (b, a)]
            for start, end in pairs:
                edges.append({
                    "id": f"{way['id']}:{index}:{start}",
                    "a": start, "b": end, "way": way["id"],
                    "length": round(length, 2), "name": tags.get("name:en", tags.get("name", "Local road")),
                    "zh": tags.get("name:zh", tags.get("name", "支路")),
                    "kind": tags["highway"], "oneway": len(pairs) == 1,
                    "lanes": tags.get("lanes"), "surface": tags.get("surface", ""),
                    "layer": tags.get("layer", "0"),
                    "bridge": tags.get("bridge", "no"), "tunnel": tags.get("tunnel", "no"),
                    "restricted": restricted,
                    "covered": tags.get("covered", "no"),
                })
                used_nodes.update((start, end))
                way_ids.add(way["id"])
    restrictions, omitted, conditional_notes = [], [], []
    for relation in (e for e in elements if e["type"] == "relation"):
        tags = relation.get("tags", {})
        members = relation.get("members", [])
        if tags.get("type") != "restriction":
            continue
        if any(mode in tags.get("except", "").split(";") for mode in ("motorcar", "motor_vehicle", "taxi")):
            continue
        origins = [m["ref"] for m in members if m["role"] == "from" and m["type"] == "way"]
        targets = [m["ref"] for m in members if m["role"] == "to" and m["type"] == "way"]
        if not any(w in way_ids for w in origins + targets):
            continue
        vias = [str(m["ref"]) for m in members if m["role"] == "via" and m["type"] == "node"]
        via_ways = [m["ref"] for m in members if m["role"] == "via" and m["type"] == "way"]
        rule = tags.get("restriction:motorcar", tags.get("restriction", ""))
        conditional = tags.get("restriction:conditional", "")
        if not rule and conditional in {"no_left_turn @ length > 8", "no_right_turn @ length>8"}:
            conditional_notes.append({"id": relation["id"], "reason": "Length > 8m condition does not apply to the prototype taxi"})
            continue
        if len(origins) == len(targets) == 1 and (len(vias) == 1 or via_ways) and rule.startswith(("no_", "only_")):
            restrictions.append({
                "from": origins[0], "to": targets[0], "via": vias[0] if vias else None,
                "via_ways": via_ways, "rule": rule,
            })
        else:
            omitted.append({"id": relation["id"], "tags": tags, "members": members})
    nodes = {k: points[k] for k in sorted(used_nodes)}
    if len(edges) < 50:
        raise ValueError("Extract has too few drivable edges")
    # Keep the largest weak component to avoid offering isolated service-road jobs.
    neighbors: dict[str, set[str]] = {n: set() for n in nodes}
    for edge in edges:
        neighbors[edge["a"]].add(edge["b"])
        neighbors[edge["b"]].add(edge["a"])
    remaining = set(nodes)
    components = []
    while remaining:
        component = set()
        stack = [next(iter(remaining))]
        while stack:
            n = stack.pop()
            if n in component:
                continue
            component.add(n)
            stack.extend(neighbors[n] - component)
        remaining -= component
        components.append(component)
    largest = max(components, key=len)
    nodes = {k: v for k, v in nodes.items() if k in largest}
    edges = [e for e in edges if e["a"] in largest and e["b"] in largest]
    boundary_nodes = {}
    if clip_boundaries:
        boundary_nodes = add_boundary_segments(
            elements, points, nodes, edges, top_left + bottom_right)
    result = {
        "version": hashlib.sha256(
            raw_bytes + (b"|district-schema-9-boundary-1" if clip_boundaries
                         else b"|district-schema-9")
        ).hexdigest()[:12],
        "source": "OpenStreetMap contributors", "license": "ODbL-1.0",
        "downloaded": dt.datetime.now(dt.timezone.utc).isoformat(),
        "origin": [LAT, LON], "bounds": top_left + bottom_right,
        "nodes": nodes, "edges": edges, "backdrop": backdrop,
        "restrictions": restrictions, "unsupported_restrictions": omitted,
        "conditional_notes": conditional_notes,
        "source_timestamp": source.get("osm3s", {}).get("timestamp_osm_base"),
        "supplemental_source_timestamp": source.get("supplemental_osm3s", {}).get("timestamp_osm_base"),
    }
    if clip_boundaries:
        result["boundary_nodes"] = boundary_nodes
        result["source_sha256"] = hashlib.sha256(raw_bytes).hexdigest()
        result["source_content_sha256"] = source_content_hash(source)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Prepared {len(nodes)} nodes, {len(edges)} directed edges, {len(backdrop)} backdrop shapes")
    print(f"Restrictions: {len(restrictions)} supported; {len(omitted)} require audit")
    print(f"Dataset version: {result['version']}")
    build_road_widths(output, raw_path, output.with_name("road-widths.json"))
    if __package__:
        from .prepare_places import build as build_places
    else:
        from prepare_places import build as build_places
    build_places(raw_path, output, output.with_name("places.json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true", help="Fetch a new bounded extract")
    parser.add_argument("--clip-boundaries", action="store_true",
                        help="Build an isolated experimental boundary-clipped graph")
    parser.add_argument("--output-dir", type=Path, help="Empty isolated directory for a graph preview")
    parser.add_argument("--source", type=Path, help="Exact OSM source bytes for an isolated graph preview")
    parser.add_argument("--dtm-seed", type=Path, help="Matching existing elevation package for offline DTM reuse")
    parser.add_argument("--pilot-seed", type=Path,
                        help="Rebuild the official pilot using a hash-pinned source (requires network)")
    args = parser.parse_args()
    raw_file = args.source if args.source is not None else ROOT / "data" / "source.osm.json"
    if args.clip_boundaries:
        if args.download or args.output_dir is None or args.dtm_seed is None:
            parser.error("--clip-boundaries requires --output-dir and --dtm-seed, without --download")
    elif args.dtm_seed is not None or args.pilot_seed is not None:
        parser.error("--dtm-seed and --pilot-seed require --clip-boundaries")
    if args.output_dir is not None:
        if args.download:
            parser.error("--output-dir cannot be combined with --download")
        if args.output_dir.resolve().is_relative_to((ROOT / "data").resolve()):
            parser.error("Experimental output must be outside the production data directory")
        if args.output_dir.exists() and (
                not args.output_dir.is_dir() or any(args.output_dir.iterdir())):
            parser.error("Experimental output directory must be empty")
    elif args.source is not None:
        parser.error("--source requires an isolated --output-dir")
    if args.download:
        download(raw_file)
    if not raw_file.exists():
        parser.error("No source extract. Run with --download first.")
    output = args.output_dir / "district.json" if args.output_dir is not None else ROOT / "data" / "district.json"
    source_hash = hashlib.sha256(raw_file.read_bytes()).hexdigest() if args.output_dir is not None else None
    build(raw_file, output, clip_boundaries=args.clip_boundaries)
    if source_hash is not None and hashlib.sha256(raw_file.read_bytes()).hexdigest() != source_hash:
        raise ValueError("OSM source changed during graph preparation")
    if args.clip_boundaries:
        if __package__:
            from .prepare_elevation import build as build_elevation
            from .prepare_lanes import prepare as prepare_lane_facts
        else:
            from prepare_elevation import build as build_elevation
            from prepare_lanes import prepare as prepare_lane_facts
        document = json.loads(output.read_bytes())
        raw = raw_file.read_bytes()
        if hashlib.sha256(raw).hexdigest() != document["source_sha256"]:
            raise ValueError("OSM source changed during boundary preparation")
        lane_facts = prepare_lane_facts(json.loads(raw), document)
        print(f"Verified source provenance for {len(lane_facts['edges'])} directed edges")
        build_elevation(directory=args.output_dir, source_path=raw_file, dtm_seed=args.dtm_seed)
        if args.pilot_seed:
            if __package__:
                from .prepare_pilot import build as build_pilot
            else:
                from prepare_pilot import build as build_pilot
            build_pilot(directory=args.output_dir, expected_seed=args.pilot_seed)
        if hashlib.sha256(raw_file.read_bytes()).hexdigest() != document["source_sha256"]:
            raise ValueError("OSM source changed during elevation preparation")
        print("Experimental only: other map-dependent packages and all release gates remain unverified.")
    elif args.output_dir is not None:
        print("Experimental graph only: elevation and other dependent packages are not rebuilt.")
