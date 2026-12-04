"""Reconstruct bounded OSM segment endpoints without creating junctions."""

import hashlib
import json
import math


def source_content_hash(source):
    content = json.dumps(source, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(content).hexdigest()


def project(node, origin):
    lat, lon = origin
    return [round((node["lon"] - lon) * 111320 * math.cos(math.radians(lat)), 2),
            round((lat - node["lat"]) * 111320, 2)]


def boundary_clip(first, second, bounds):
    left, top, right, bottom = bounds
    inside = lambda p: left <= p[0] <= right and top <= p[1] <= bottom
    first_inside, second_inside = inside(first), inside(second)
    if first_inside == second_inside:
        return None
    outside, inner = (second, first) if first_inside else (first, second)
    dx, dy = inner[0] - outside[0], inner[1] - outside[1]
    enter = 0.0
    for value, delta, low, high in ((outside[0], dx, left, right),
                                    (outside[1], dy, top, bottom)):
        if delta:
            enter = max(enter, min((low - value) / delta, (high - value) / delta))
    point = [round(outside[0] + enter * dx, 2),
             round(outside[1] + enter * dy, 2)]
    point = [max(left, min(right, point[0])), max(top, min(bottom, point[1]))]
    if point == inner:
        return None
    return point, 1 if first_inside else 0
