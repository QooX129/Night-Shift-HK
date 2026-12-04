"""Prepare attributed crossing data and hash-validated pedestrian geometry offline."""

import argparse
import datetime as dt
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from building_models import apply_building_models
from pedestrians import Sidewalks
from roads import RoadMap
from tools.prepare_map import BOUNDS, xy
from walking_network import CROSSINGS_FILE, WalkingNetwork


def crossings_from_xml(paths):
    records = {}
    south, west, north, east = BOUNDS
    for path in paths:
        for node in ET.parse(path).getroot().findall("node"):
            lat, lon = float(node.attrib["lat"]), float(node.attrib["lon"])
            if not (south <= lat <= north and west <= lon <= east):
                continue
            tags = {tag.attrib["k"]: tag.attrib["v"] for tag in node.findall("tag")}
            if (tags.get("highway") != "crossing" or tags.get("access") in {"no", "private"}
                    or tags.get("foot") in {"no", "private"}):
                continue
            if tags.get("layer", "0") != "0" or tags.get("bridge", "no") != "no":
                continue
            kind = tags.get("crossing")
            signalized = kind == "traffic_signals" or tags.get("crossing:signals") in {"yes", "dedicated"}
            marked = kind in {"zebra", "marked", "uncontrolled"} or tags.get("crossing:markings") == "zebra"
            if tags.get("crossing:markings") == "no":
                marked = False
            if not signalized and not marked:
                continue
            records[node.attrib["id"]] = {
                "id": node.attrib["id"], "point": xy(lat, lon), "signalized": signalized,
            }
    return sorted(records.values(), key=lambda record: int(record["id"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, nargs="+", help="Bounded OSM API XML extracts")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--crossings", type=Path, default=CROSSINGS_FILE)
    args = parser.parse_args()
    if args.source:
        records = crossings_from_xml(args.source)
        if not records:
            parser.error("No usable mapped crossings found in the supplied extracts")
        source = {
            "source": "OpenStreetMap contributors", "license": "ODbL-1.0",
            "source_url": "https://api.openstreetmap.org/api/0.6/map",
            "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "bounds": list(BOUNDS), "crossings": records,
        }
        args.crossings.write_text(json.dumps(source, separators=(",", ":")), encoding="utf-8")
    else:
        records = json.loads(args.crossings.read_text(encoding="utf-8"))["crossings"]
    roads = RoadMap(args.data_dir / "district.json")
    apply_building_models(roads.document, args.data_dir)
    sidewalks = Sidewalks(roads)
    network = WalkingNetwork.build(roads, sidewalks, records)
    network.save(roads, records, args.data_dir / "pedestrian-network.json")
    print(f"Prepared {len(network.links)} walking links and {len(network.crossings)} safe mapped crossings")


if __name__ == "__main__":
    main()
