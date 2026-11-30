"""Attach the offline mapped-facility facade package to visual buildings."""

import hashlib
import json
import math
import re
from pathlib import Path


KINDS = {
    "circle-k", "seven-eleven", "convenience", "mall", "restaurant", "marketplace",
    "street-vendor", "fuel", "parking", "multi-storey", "hospital", "clinic",
    "worship", "temple", "fire", "police",
}
FACILITY_ID = re.compile(r"osm-(?:node|way|relation)-[0-9]+")


def walls_overlap(first: list, second: list) -> bool:
    a, b = first
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if not length:
        return False
    # Coordinates are rounded to centimetres; allow that error when testing collinearity.
    if any(abs(dx * (p[1] - a[1]) - dy * (p[0] - a[0])) / length > .02
           for p in second):
        return False
    projected = [(dx * (p[0] - a[0]) + dy * (p[1] - a[1])) / length for p in second]
    return min(length, max(projected)) - max(0, min(projected)) > 1e-8


def apply_facilities(document: dict, directory: Path) -> None:
    path = directory / "facilities.json"
    if not path.exists():
        raise ValueError("Missing facility package; run python -m tools.prepare_facilities")
    if path.stat().st_size > 2_000_000:
        raise ValueError("Facility package exceeds the 2 MB budget")
    package = json.loads(path.read_bytes())
    district_bytes = (directory / "district.json").read_bytes()
    models_bytes = (directory / "building-models.json").read_bytes()
    source_bytes = (directory / "facility-source.osm.json").read_bytes()

    def matches_hash(data: bytes, expected: str | None) -> bool:
        if expected == hashlib.sha256(data).hexdigest():
            return True
        lf = data.replace(b"\r\n", b"\n")
        return expected in (
            hashlib.sha256(lf).hexdigest(),
            hashlib.sha256(lf.replace(b"\n", b"\r\n")).hexdigest(),
        )

    if (
        package.get("schema") != 1
        or package.get("map_version") != json.loads(district_bytes)["version"]
        or not matches_hash(district_bytes, package.get("district_sha256"))
        or not matches_hash(models_bytes, package.get("building_models_sha256"))
        or not matches_hash(source_bytes, package.get("source_sha256"))
    ):
        raise ValueError("Facility package is stale; rebuild tools.prepare_facilities")

    attachments = package.get("attachments")
    if not isinstance(attachments, list):
        raise ValueError("Invalid facility attachment list")
    backdrop = document["backdrop"]
    for shape in backdrop:
        if shape.get("kind") == "building":
            shape["facilities"] = []

    facility_ids = set()
    building_indices = set()
    count = 0
    for attachment in attachments:
        index = attachment.get("building")
        items = attachment.get("facilities")
        if (
            type(index) is not int or not 0 <= index < len(backdrop)
            or index in building_indices or not isinstance(items, list) or not items
        ):
            raise ValueError("Invalid or duplicate facility building attachment")
        shape = backdrop[index]
        if (
            shape.get("kind") != "building"
            or shape.get("model_replaced")
            or shape.get("model_reference")
        ):
            raise ValueError("Facilities may attach only to existing, non-replaced buildings")
        building_indices.add(index)
        for item in items:
            facility_id, kind, wall = item.get("id"), item.get("kind"), item.get("wall")
            if (
                not isinstance(facility_id, str) or not FACILITY_ID.fullmatch(facility_id)
                or facility_id in facility_ids or kind not in KINDS
                or not isinstance(wall, list) or len(wall) != 2
                or any(not isinstance(point, list) or len(point) != 2
                       or any(type(value) not in (int, float) or not math.isfinite(value)
                              for value in point) for point in wall)
                or not .5 <= math.dist(wall[0], wall[1]) <= 8
            ):
                raise ValueError("Invalid or duplicate facility facade")
            if any(walls_overlap(wall, existing["wall"]) for existing in shape["facilities"]):
                raise ValueError("Overlapping facility facades")
            facility_ids.add(facility_id)
            shape["facilities"].append({"id": facility_id, "kind": kind, "wall": wall})
            count += 1
    document["facility_visuals"] = {
        "source": package["source"],
        "license": package["license"],
        "source_timestamp": package["source_timestamp"],
        "facilities": count,
        "coverage": package["coverage"],
    }
