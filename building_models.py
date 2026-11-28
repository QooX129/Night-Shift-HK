"""Install offline reference geometry into the visual backdrop, never the road graph."""

import hashlib
import json
import math
from pathlib import Path


def apply_building_models(document: dict, directory: Path) -> None:
    path = directory / "building-models.json"
    if not path.exists():
        raise ValueError("Missing building-model package; run python -m tools.prepare_building_models")
    if path.stat().st_size > 2_000_000:
        raise ValueError("Building-model package exceeds the 2 MB budget")
    raw = path.read_bytes()
    package = json.loads(raw)
    district = json.loads((directory / "district.json").read_bytes())
    if package.get("schema") != 1 or package.get("map_version") != district["version"]:
        raise ValueError("Unsupported or stale building-model package; rebuild tools.prepare_building_models")
    for filename, key in (("district.json", "district_sha256"),
                          ("elevation.json", "elevation_sha256"),
                          ("road-widths.json", "widths_sha256")):
        data = (directory / filename).read_bytes()
        expected = package.get(key)
        if expected != hashlib.sha256(data).hexdigest():
            lf = data.replace(b"\r\n", b"\n")
            hashes = (hashlib.sha256(lf).hexdigest(),
                      hashlib.sha256(lf.replace(b"\n", b"\r\n")).hexdigest())
            if expected in hashes:
                continue
            raise ValueError(f"Building-model package is stale for {filename}; rebuild tools.prepare_building_models")
    features = package.get("features")
    if not isinstance(features, list) or not 1 <= len(features) <= 64:
        raise ValueError("Invalid building-model feature count")

    def finite(value):
        return type(value) in (int, float) and math.isfinite(value)

    replaced, model_ids = set(), set()
    triangles = 0
    for feature in features:
        building = feature["building"]
        if building.get("visual_type", "building") not in ("building", "platform", "podium"):
            raise ValueError("Invalid building-model visual type")
        model = building["model"]
        positions, indices = model["positions"], model["indices"]
        points = feature["points"]
        if (feature["kind"] != "building" or not isinstance(points, list) or len(points) < 3
                or any(not isinstance(p, list) or len(p) != 2
                       or not all(finite(v) and abs(v) <= 20_000 for v in p) for p in points)
                or not isinstance(positions, list) or not 9 <= len(positions) <= 180_000
                or len(positions) % 3 or any(not finite(v) or abs(v) > 20_000 for v in positions)
                or not isinstance(indices, list) or not indices or len(indices) % 3
                or any(type(i) is not int or not 0 <= i < len(positions) // 3 for i in indices)):
            raise ValueError("Invalid building-model geometry")
        left, right = min(p[0] for p in points), max(p[0] for p in points)
        top, bottom = min(p[1] for p in points), max(p[1] for p in points)
        if max(right - left, bottom - top) > 512:
            raise ValueError("Building-model streaming footprint exceeds 512 m")
        if any(not left - .02 <= x <= right + .02 or not top - .02 <= y <= bottom + .02
               for x, y in zip(positions[0::3], positions[2::3])):
            raise ValueError("Building-model geometry exceeds its streaming footprint")
        if (not all(finite(building.get(k)) for k in ("base", "height", "min_height"))
                or not 0 <= building["min_height"] < building["height"]
                or abs(building["base"] - min(positions[1::3])) > .02
                or abs(building["base"] + building["height"] - max(positions[1::3])) > .02):
            raise ValueError("Invalid building-model height metadata")
        model_id = building["model_id"]
        if not isinstance(model_id, str) or not model_id or model_id in model_ids:
            raise ValueError("Invalid or duplicate building-model ID")
        model_ids.add(model_id)
        for index in feature["replaces"]:
            if (type(index) is not int or not 0 <= index < len(document["backdrop"])
                    or document["backdrop"][index]["kind"] != "building" or index in replaced):
                raise ValueError("Invalid or duplicate building-model replacement")
            replaced.add(index)
        triangles += len(indices) // 3
    if triangles != package.get("triangles") or triangles > 20_000:
        raise ValueError("Building-model triangle budget/count is invalid")

    reference = {
        "sha256": hashlib.sha256(raw).hexdigest(), "source": package["source"],
        "terms": package["terms"], "bounds": package["bounds"], "alignment": package["alignment"],
        "features": len(features), "triangles": triangles, "replacements": len(replaced),
    }
    backdrop = [{**shape, "model_replaced": True} if index in replaced else shape
                for index, shape in enumerate(document["backdrop"])]
    buildings = list(document["elevation"]["buildings"])
    for feature in features:
        buildings.append({**feature["building"], "index": len(backdrop)})
        backdrop.append({"kind": "building", "points": feature["points"], "model_reference": True})
    document["backdrop"] = backdrop
    document["elevation"]["buildings"] = buildings
    document["building_models"] = reference
