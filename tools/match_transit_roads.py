"""Conservatively match validated transit paths to the offline directed road graph.

Usage: python -m tools.match_transit_roads ROUTE_PACKAGE DISTRICT OUTPUT

Results are graph-alignment evidence only, not a bus-access or traffic approval.
"""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import sys


MAX_MATCH_DISTANCE_M = 12.0
MAX_DIRECTION_DEVIATION_DEG = 30.0
AMBIGUITY_MARGIN_M = 2.0
MAX_SAMPLE_SPACING_M = 5.0
MIN_MATCH_RUN_M = 20.0
MAX_TRANSITION_DISTANCE_M = MAX_SAMPLE_SPACING_M + 2 * MAX_MATCH_DISTANCE_M
GRID_CELL_SIZE_M = 40.0
MAX_CONTEXT_PATHS = 64
EPSILON = 1e-7


class MatchDataError(ValueError):
    """Input data cannot support a safe road mapping."""


@dataclass(frozen=True)
class Candidate:
    edge: object
    distance_m: float
    fraction: float


@dataclass(frozen=True)
class Sample:
    distance_m: float
    point: tuple[float, float]
    tangent: tuple[float, float]
    break_before: bool = False


@dataclass(frozen=True)
class MatchState:
    candidate: Candidate
    distance_m: float
    history: tuple


def _verify_route_package(package):
    if not isinstance(package, dict) or type(package.get("schema_version")) is not int:
        raise MatchDataError("A schema-v1 route package is required")
    if package["schema_version"] != 1:
        raise MatchDataError("A schema-v1 route package is required")
    version = package.get("version")
    if not isinstance(version, str) or not version:
        raise MatchDataError("Route package is missing its version hash")
    content = {key: value for key, value in package.items() if key != "version"}
    expected = hashlib.sha256(
        json.dumps(content, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    if version != expected:
        raise MatchDataError("Route package version hash mismatch")


def _route_key(record):
    if not isinstance(record, dict):
        raise MatchDataError("Route scope entries must be objects")
    mode, route_id, direction = (
        record.get("mode"), record.get("route_id"), record.get("direction"))
    if (not isinstance(mode, str) or type(route_id) is not int
            or type(direction) is not int):
        raise MatchDataError("Route scope entries need a mode, route ID, and direction")
    return mode, route_id, direction


def _point_segment(point, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    denominator = dx * dx + dy * dy
    if denominator <= 0:
        return a, math.dist(point, a), 0.0
    fraction = max(0.0, min(1.0,
        ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / denominator))
    nearest = (a[0] + fraction * dx, a[1] + fraction * dy)
    return nearest, math.dist(point, nearest), fraction


def _clip_segment(a, b, bounds):
    left, top, right, bottom = bounds
    start, end = 0.0, 1.0
    for origin, delta, low, high in (
        (a[0], b[0] - a[0], left, right),
        (a[1], b[1] - a[1], top, bottom),
    ):
        if abs(delta) <= EPSILON:
            if origin < low or origin > high:
                return None
            continue
        first, last = (low - origin) / delta, (high - origin) / delta
        if first > last:
            first, last = last, first
        start, end = max(start, first), min(end, last)
        if start > end:
            return None
    return max(0.0, start), min(1.0, end)


def _route_samples(path, bounds):
    left, top, right, bottom = bounds
    expanded = (
        left - MAX_MATCH_DISTANCE_M, top - MAX_MATCH_DISTANCE_M,
        right + MAX_MATCH_DISTANCE_M, bottom + MAX_MATCH_DISTANCE_M,
    )
    chainage = 0.0
    pending_break = True
    outside_length = 0.0
    samples = []
    for first, second in zip(path, path[1:]):
        segment_length = math.dist(first, second)
        if not math.isfinite(segment_length):
            raise MatchDataError("Route path contains an invalid segment")
        if segment_length <= EPSILON:
            continue
        inside_graph = _clip_segment(first, second, bounds)
        if inside_graph is None:
            outside_length += segment_length
        else:
            start_in_graph, end_in_graph = inside_graph
            outside_length += segment_length * (
                start_in_graph + 1 - end_in_graph)
        clipped = _clip_segment(first, second, expanded)
        if clipped is None:
            chainage += segment_length
            pending_break = True
            continue
        start, end = clipped
        if start > EPSILON:
            pending_break = True
        clipped_length = segment_length * (end - start)
        count = max(1, math.ceil(clipped_length / MAX_SAMPLE_SPACING_M))
        tangent = (
            (second[0] - first[0]) / segment_length,
            (second[1] - first[1]) / segment_length,
        )
        for index in range(count):
            fraction = start + (index + 0.5) / count * (end - start)
            point = (
                first[0] + (second[0] - first[0]) * fraction,
                first[1] + (second[1] - first[1]) * fraction,
            )
            samples.append(Sample(
                chainage + segment_length * fraction,
                point,
                tangent,
                pending_break,
            ))
            pending_break = False
        if end < 1 - EPSILON:
            pending_break = True
        chainage += segment_length
    return samples, outside_length


def _path_pose(path, chainages, distance):
    if distance <= 0:
        index, fraction = 0, 0.0
    elif distance >= chainages[-1]:
        index, fraction = len(path) - 2, 1.0
    else:
        low, high = 0, len(chainages)
        while low < high:
            middle = (low + high) // 2
            if chainages[middle] <= distance:
                low = middle + 1
            else:
                high = middle
        index = low - 1
        span = chainages[index + 1] - chainages[index]
        fraction = (distance - chainages[index]) / span if span > 0 else 0.0
    first, second = path[index:index + 2]
    dx, dy = second[0] - first[0], second[1] - first[1]
    length = math.hypot(dx, dy)
    if length <= EPSILON:
        raise MatchDataError("Route path contains a zero-length tangent")
    return (
        (first[0] + fraction * dx, first[1] + fraction * dy),
        (dx / length, dy / length),
    )


class RoadIndex:
    def __init__(self, graph):
        self.graph = graph
        self.cells = defaultdict(list)
        self.geometry = {}
        self.cosine = math.cos(math.radians(MAX_DIRECTION_DEVIATION_DEG))
        for edge in graph.edges.values():
            first = tuple(graph.nodes[edge.a])
            second = tuple(graph.nodes[edge.b])
            length = math.dist(first, second)
            if not math.isfinite(length) or length <= EPSILON:
                continue
            self.geometry[edge.id] = (first, second, length)
            left = math.floor((min(first[0], second[0]) - MAX_MATCH_DISTANCE_M) / GRID_CELL_SIZE_M)
            right = math.floor((max(first[0], second[0]) + MAX_MATCH_DISTANCE_M) / GRID_CELL_SIZE_M)
            top = math.floor((min(first[1], second[1]) - MAX_MATCH_DISTANCE_M) / GRID_CELL_SIZE_M)
            bottom = math.floor((max(first[1], second[1]) + MAX_MATCH_DISTANCE_M) / GRID_CELL_SIZE_M)
            for x in range(left, right + 1):
                for y in range(top, bottom + 1):
                    self.cells[x, y].append(edge)
        left, top, right, bottom = graph.bounds
        self.search_bounds = (
            left - MAX_MATCH_DISTANCE_M, top - MAX_MATCH_DISTANCE_M,
            right + MAX_MATCH_DISTANCE_M, bottom + MAX_MATCH_DISTANCE_M,
        )

    def candidates(self, point, tangent):
        if not (self.search_bounds[0] <= point[0] <= self.search_bounds[2]
                and self.search_bounds[1] <= point[1] <= self.search_bounds[3]):
            return [], "outside_graph_extent"
        cell = (
            math.floor(point[0] / GRID_CELL_SIZE_M),
            math.floor(point[1] / GRID_CELL_SIZE_M),
        )
        nearby = {}
        for edge in self.cells.get(cell, ()):
            nearby[edge.id] = edge
        geometric = []
        aligned = []
        for edge in nearby.values():
            first, second, length = self.geometry[edge.id]
            _, distance, fraction = _point_segment(point, first, second)
            if distance > MAX_MATCH_DISTANCE_M:
                continue
            geometric.append((edge, distance, fraction))
            direction = (
                (second[0] - first[0]) / length,
                (second[1] - first[1]) / length,
            )
            if direction[0] * tangent[0] + direction[1] * tangent[1] >= self.cosine:
                aligned.append(Candidate(edge, distance, fraction))
        usable = [
            item for item in aligned
            if not item.edge.wrongway and not item.edge.restricted
        ]
        usable.sort(key=lambda item: (item.distance_m, item.edge.id))
        on_edge = []
        for item in usable:
            first, second, length = self.geometry[item.edge.id]
            direction = (
                (second[0] - first[0]) / length,
                (second[1] - first[1]) / length,
            )
            if (item.fraction <= EPSILON
                    and (point[0] - first[0]) * direction[0]
                    + (point[1] - first[1]) * direction[1] < -EPSILON):
                continue
            if (item.fraction >= 1 - EPSILON
                    and (point[0] - second[0]) * direction[0]
                    + (point[1] - second[1]) * direction[1] > EPSILON):
                continue
            on_edge.append(item)
        if on_edge:
            return on_edge, None
        if usable:
            return [], "beyond_directed_edge_endpoint"
        if not geometric:
            return [], "no_road_within_distance"
        if not aligned:
            return [], "direction_mismatch"
        if any(item.edge.restricted for item in aligned):
            return [], "restricted_access_unresolved"
        if all(item.edge.wrongway for item in aligned):
            return [], "wrong_way_only"
        return [], "no_legal_directional_edge"


def _transition(graph, index, previous, candidate, distance_m):
    previous_edge = previous.candidate.edge
    edge = candidate.edge
    delta = distance_m - previous.distance_m
    if delta < -EPSILON or delta > MAX_SAMPLE_SPACING_M + EPSILON:
        return None
    previous_geometry = index.geometry[previous_edge.id]
    current_geometry = index.geometry[edge.id]
    if edge.id == previous_edge.id:
        along = (candidate.fraction - previous.candidate.fraction) * current_geometry[2]
        if along < -EPSILON or abs(along - delta) > MAX_TRANSITION_DISTANCE_M:
            return None
        return previous.history
    if previous_edge.b != edge.a:
        return None
    if ((1 - previous.candidate.fraction) * previous_geometry[2]
            + candidate.fraction * current_geometry[2] > MAX_TRANSITION_DISTANCE_M):
        return None
    if not graph.legal(previous_edge, edge, previous.history):
        return None
    return graph.route_history(graph.history(previous.history, edge.way))


def _route_chainages(path):
    chainages = [0.0]
    for first, second in zip(path, path[1:]):
        chainages.append(chainages[-1] + math.dist(first, second))
    if len(path) < 2 or chainages[-1] <= EPSILON:
        raise MatchDataError("Route path is empty or has zero length")
    return chainages


def _stop_anchors(source, path, chainages, samples, index):
    stops = source.get("stops", [])
    if not isinstance(stops, list) or not stops or not samples:
        return {}
    sample_distances = [sample.distance_m for sample in samples]
    previous_sequence = previous_distance = None
    anchors = {}
    conflicts = set()
    for stop in stops:
        if not isinstance(stop, dict):
            return {}
        sequence = stop.get("stop_sequence")
        distance = stop.get("distance_m")
        if (type(sequence) is not int or not isinstance(distance, (int, float))
                or not math.isfinite(distance) or not 0 <= distance <= chainages[-1]
                or (previous_sequence is not None
                    and (sequence <= previous_sequence or distance < previous_distance))):
            return {}
        previous_sequence, previous_distance = sequence, distance
        try:
            _, tangent = _path_pose(path, chainages, distance)
            candidates, failure = index.candidates(stop["point"], tangent)
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        if (failure or not candidates or
                (len(candidates) > 1
                 and candidates[1].distance_m - candidates[0].distance_m
                 < AMBIGUITY_MARGIN_M)):
            continue
        edge_id = candidates[0].edge.id
        position = bisect_left(sample_distances, distance)
        nearby_indices = {
            candidate_index for candidate_index in (position - 1, position)
            if 0 <= candidate_index < len(samples)
        }
        nearest = min(abs(sample_distances[candidate_index] - distance)
                      for candidate_index in nearby_indices)
        if nearest > MAX_SAMPLE_SPACING_M / 2 + EPSILON:
            continue
        for sample_index in nearby_indices:
            sample = samples[sample_index]
            if abs(sample.distance_m - distance) > nearest + EPSILON:
                continue
            sample_candidates, sample_failure = index.candidates(
                sample.point, sample.tangent)
            if (not sample_failure
                    and any(item.edge.id == edge_id for item in sample_candidates)):
                existing = anchors.get(sample_index)
                if existing is not None and existing != edge_id:
                    conflicts.add(sample_index)
                else:
                    anchors[sample_index] = edge_id
    return {key: value for key, value in anchors.items() if key not in conflicts}


def _line_matches(path, graph, index, stops=()):
    counts = Counter()
    runs = []
    accepted_samples = []
    samples, outside_length = _route_samples(path, index.graph.bounds)
    chainages = _route_chainages(path)
    anchors = _stop_anchors({"stops": stops}, path, chainages, samples, index)
    layers = []

    def finish_run(states):
        if not states:
            return
        span = states[-1].distance_m - states[0].distance_m
        if span + EPSILON >= MIN_MATCH_RUN_M:
            edge_ids = []
            for state in states:
                edge_id = state.candidate.edge.id
                if not edge_ids or edge_ids[-1] != edge_id:
                    edge_ids.append(edge_id)
            runs.append({
                "start_m": round(states[0].distance_m, 3),
                "end_m": round(states[-1].distance_m, 3),
                "length_m": round(span, 3),
                "edge_ids": edge_ids,
                "sample_count": len(states),
                "max_offset_m": round(max(s.candidate.distance_m for s in states), 3),
            })
            accepted_samples.extend(states)
        else:
            counts["connected_run_below_minimum_length"] += 1

    def finish_segment():
        nonlocal layers
        if not layers:
            return

        signatures = []
        predecessors = []
        overflow = []
        for layer_index, layer in enumerate(layers):
            layer_signatures = {}
            layer_predecessors = {}
            layer_overflow = {}
            for key, node in layer["nodes"].items():
                edge_id = node["candidate"].edge.id
                paths = {}
                is_overflow = False
                if layer_index == 0:
                    signature = (edge_id,)
                    paths[signature] = None
                else:
                    for predecessor in sorted(node["predecessors"]):
                        for prior_signature in signatures[layer_index - 1][predecessor]:
                            signature = (
                                prior_signature if prior_signature[-1] == edge_id
                                else (*prior_signature, edge_id)
                            )
                            if signature not in paths:
                                if len(paths) >= MAX_CONTEXT_PATHS:
                                    is_overflow = True
                                    continue
                                paths[signature] = (predecessor, prior_signature)
                        is_overflow = (
                            is_overflow or overflow[layer_index - 1][predecessor])
                layer_signatures[key] = set(paths)
                layer_predecessors[key] = paths
                layer_overflow[key] = is_overflow
            signatures.append(layer_signatures)
            predecessors.append(layer_predecessors)
            overflow.append(layer_overflow)

        terminal_paths = {
            signature
            for key, paths in signatures[-1].items()
            for signature in paths
        }
        path_limited = (
            any(overflow[-1].values())
            or len(terminal_paths) > MAX_CONTEXT_PATHS
        )
        unique_path = None
        if len(terminal_paths) == 1 and not path_limited:
            signature = next(iter(terminal_paths))
            key = min(
                key for key, paths in signatures[-1].items() if signature in paths)
            selected = [None] * len(layers)
            for layer_index in range(len(layers) - 1, -1, -1):
                selected[layer_index] = key
                link = predecessors[layer_index][key][signature]
                if link is not None:
                    key, signature = link
            unique_path = selected
        elif path_limited:
            counts["route_context_path_limit"] += 1

        viable = set(layers[-1]["nodes"])
        viable_by_layer = [None] * len(layers)
        for layer_index in range(len(layers) - 1, -1, -1):
            viable_by_layer[layer_index] = viable
            if layer_index:
                viable = {
                    predecessor
                    for key in viable
                    for predecessor in layers[layer_index]["nodes"][key]["predecessors"]
                }
        current = []
        for layer_index, (layer, layer_viable) in enumerate(
                zip(layers, viable_by_layer)):
            resolved_key = (
                unique_path[layer_index] if unique_path is not None
                else next(iter(layer_viable)) if len(layer_viable) == 1
                else None
            )
            if resolved_key is not None:
                node = layer["nodes"][resolved_key]
                if layer["ambiguous"]:
                    reason = (
                        "ambiguity_resolved_by_stop_order"
                        if layer["stop_anchor"] else "ambiguity_resolved_by_route_context")
                    counts[reason] += 1
                current.append(MatchState(
                    node["candidate"], layer["sample"].distance_m, node["history"]))
                continue
            if layer["ambiguous"]:
                counts["ambiguous_directional_match"] += 1
            elif len(layer_viable) > 1:
                counts["ambiguous_route_history"] += 1
            finish_run(current)
            current = []
        finish_run(current)
        layers = []

    for sample_index, sample in enumerate(samples):
        candidates, failure = index.candidates(sample.point, sample.tangent)
        if sample.break_before:
            finish_segment()
        if failure:
            counts[failure] += 1
            finish_segment()
            continue
        ambiguous = (
            len(candidates) > 1
            and candidates[1].distance_m - candidates[0].distance_m
            < AMBIGUITY_MARGIN_M
        )
        choices = (
            [candidate for candidate in candidates
             if candidate.distance_m - candidates[0].distance_m < AMBIGUITY_MARGIN_M]
            if ambiguous else candidates[:1]
        )
        stop_anchor = anchors.get(sample_index)
        anchored = (
            stop_anchor is not None
            and any(candidate.edge.id == stop_anchor for candidate in choices)
            and len(choices) > 1
        )
        if anchored:
            choices = [candidate for candidate in choices
                       if candidate.edge.id == stop_anchor]

        if not layers:
            nodes = {}
            for candidate in choices:
                history = graph.route_history(graph.history((), candidate.edge.way))
                key = (candidate.edge.id, history)
                nodes[key] = {
                    "candidate": candidate,
                    "history": history,
                    "predecessors": set(),
                }
            layers.append({
                "sample": sample,
                "nodes": nodes,
                "ambiguous": ambiguous,
                "stop_anchor": anchored,
            })
            continue

        previous_layer = layers[-1]
        nodes = {}
        for previous_key, previous_node in previous_layer["nodes"].items():
            previous = MatchState(
                previous_node["candidate"],
                previous_layer["sample"].distance_m,
                previous_node["history"],
            )
            for candidate in choices:
                history = _transition(
                    graph, index, previous, candidate, sample.distance_m)
                if history is None:
                    continue
                key = (candidate.edge.id, history)
                if key not in nodes:
                    nodes[key] = {
                        "candidate": candidate,
                        "history": history,
                        "predecessors": set(),
                    }
                nodes[key]["predecessors"].add(previous_key)
        if not nodes:
            counts["disconnected_or_illegal_transition"] += 1
            finish_segment()
            nodes = {}
            for candidate in choices:
                history = graph.route_history(graph.history((), candidate.edge.way))
                key = (candidate.edge.id, history)
                nodes[key] = {
                    "candidate": candidate,
                    "history": history,
                    "predecessors": set(),
                }
            layers.append({
                "sample": sample,
                "nodes": nodes,
                "ambiguous": ambiguous,
                "stop_anchor": anchored,
            })
        else:
            layers.append({
                "sample": sample,
                "nodes": nodes,
                "ambiguous": ambiguous,
                "stop_anchor": anchored,
            })
    finish_segment()
    return runs, accepted_samples, counts, outside_length


def _point_in_runs(point, distance_m, tangent, index, samples):
    candidates, failure = index.candidates(point, tangent)
    if failure:
        return None, failure
    nearby = [
        state for state in samples
        if abs(state.distance_m - distance_m) <= MAX_SAMPLE_SPACING_M
    ]
    matched_candidates = [
        candidate for candidate in candidates
        if any(state.candidate.edge.id == candidate.edge.id for state in nearby)
    ]
    if len(matched_candidates) == 1:
        return matched_candidates[0], None
    if len(matched_candidates) > 1:
        return None, "ambiguous_connected_match"
    if (len(candidates) > 1 and candidates[1].distance_m - candidates[0].distance_m
            < AMBIGUITY_MARGIN_M):
        return None, "ambiguous_directional_match"
    return None, "not_in_proven_connected_run"


def _in_bounds_run_length(path, chainages, bounds, runs):
    total = 0.0
    for run in runs:
        for index, (first, second) in enumerate(zip(path, path[1:])):
            clipped = _clip_segment(first, second, bounds)
            if clipped is None:
                continue
            segment_start, segment_end = chainages[index:index + 2]
            length = segment_end - segment_start
            inside_start = segment_start + length * clipped[0]
            inside_end = segment_start + length * clipped[1]
            total += max(
                0.0,
                min(run["end_m"], inside_end) - max(run["start_m"], inside_start),
            )
    return total


def _boundary_run_extensions(source, path, chainages, runs, samples, graph, index):
    extensions = []
    for portal in source.get("portals", []):
        kind = portal.get("kind")
        distance = portal.get("distance_m")
        if (kind not in ("entry", "exit")
                or not isinstance(distance, (int, float))
                or isinstance(distance, bool)
                or not math.isfinite(distance)):
            continue

        adjacent_runs = []
        for run_index, run in enumerate(runs):
            gap = (
                run["start_m"] - distance if kind == "entry"
                else distance - run["end_m"]
            )
            if EPSILON < gap <= MAX_SAMPLE_SPACING_M + EPSILON:
                adjacent_runs.append((run_index, run, gap))
        if not adjacent_runs:
            continue

        result = {
            "kind": kind,
            "distance_m": round(distance, 3),
            "status": "unresolved",
        }
        if len(adjacent_runs) != 1:
            result.update(
                reason="multiple_adjacent_runs",
                candidate_run_indices=[item[0] for item in adjacent_runs],
            )
            extensions.append(result)
            continue

        run_index, run, _ = adjacent_runs[0]
        result["run_index"] = run_index
        boundary, tangent = _path_pose(path, chainages, distance)
        candidates, failure = index.candidates(boundary, tangent)
        if failure or not candidates:
            result["reason"] = failure or "no_legal_directional_edge"
            extensions.append(result)
            continue
        if (len(candidates) > 1
                and candidates[1].distance_m - candidates[0].distance_m
                < AMBIGUITY_MARGIN_M):
            result["reason"] = "ambiguous_boundary_projection"
            extensions.append(result)
            continue

        endpoint_distance = (
            run["start_m"] if kind == "entry" else run["end_m"])
        endpoint_states = [
            state for state in samples
            if abs(state.distance_m - endpoint_distance) <= 0.001
        ]
        if len(endpoint_states) != 1:
            result["reason"] = "missing_or_ambiguous_run_endpoint_state"
            extensions.append(result)
            continue

        endpoint = endpoint_states[0]
        boundary_candidate = candidates[0]
        result["edge_id"] = boundary_candidate.edge.id
        if boundary_candidate.edge.id != endpoint.candidate.edge.id:
            result["reason"] = (
                "conditional_turn_context_unresolved"
                if graph.document.get("conditional_notes")
                else "boundary_edge_differs_from_run_endpoint"
            )
            extensions.append(result)
            continue

        gap = (
            endpoint.distance_m - distance if kind == "entry"
            else distance - endpoint.distance_m
        )
        if gap <= EPSILON or gap > MAX_SAMPLE_SPACING_M + EPSILON:
            result["reason"] = "run_endpoint_not_in_extension_direction"
            extensions.append(result)
            continue
        steps = math.ceil(gap / MAX_SAMPLE_SPACING_M)
        if kind == "entry":
            # The extension stays on one edge, so the adjacent run's history
            # is valid at the boundary without inventing pre-boundary turns.
            current = MatchState(
                boundary_candidate, distance, endpoint.history)
            stations = [
                distance + gap * step / steps
                for step in range(1, steps + 1)
            ]
        else:
            current = endpoint
            stations = [
                endpoint.distance_m + gap * step / steps
                for step in range(1, steps + 1)
            ]

        connected = True
        reason = None
        for station in stations:
            point, tangent = _path_pose(path, chainages, station)
            projected, failure = index.candidates(point, tangent)
            if failure or not projected:
                connected, reason = False, failure or "no_legal_directional_edge"
                break
            if (len(projected) > 1
                    and projected[1].distance_m - projected[0].distance_m
                    < AMBIGUITY_MARGIN_M):
                connected, reason = False, "ambiguous_intermediate_projection"
                break
            candidate = projected[0]
            if candidate.edge.id != endpoint.candidate.edge.id:
                connected, reason = False, (
                    "conditional_turn_context_unresolved"
                    if graph.document.get("conditional_notes")
                    else "boundary_extension_changes_edge"
                )
                break
            history = _transition(graph, index, current, candidate, station)
            if history is None:
                connected, reason = False, "illegal_or_nonmonotone_transition"
                break
            current = MatchState(candidate, station, history)

        if connected:
            result.update(
                status="connected",
                offset_m=round(boundary_candidate.distance_m, 3),
                fraction=round(boundary_candidate.fraction, 6),
                sample_count=len(stations),
            )
        else:
            result["reason"] = reason
        extensions.append(result)
    return extensions


def _route_record(source, graph, index):
    path = source.get("path")
    if not isinstance(path, list) or len(path) < 2:
        raise MatchDataError("A validated route is missing its path")
    chainages = _route_chainages(path)
    runs, samples, reasons, outside_length = _line_matches(
        path, graph, index, source.get("stops", []))
    matched_stops, unresolved_stops = [], []
    for stop in source.get("stops", []):
        station = stop.get("distance_m")
        try:
            point, tangent = _path_pose(path, chainages, station)
            candidate, reason = _point_in_runs(
                stop["point"], station, tangent, index, samples)
        except (KeyError, TypeError, ValueError, IndexError):
            candidate, reason = None, "invalid_stop_location"
        item = {
            "stop_id": stop.get("stop_id"),
            "stop_sequence": stop.get("stop_sequence"),
            "distance_m": round(station, 3) if isinstance(station, (int, float)) else None,
        }
        if candidate:
            item.update(
                status="matched_to_graph",
                edge_id=candidate.edge.id,
                offset_m=round(candidate.distance_m, 3),
                fraction=round(candidate.fraction, 6),
            )
            matched_stops.append(item)
        else:
            item.update(status="unresolved", reason=reason)
            unresolved_stops.append(item)

    matched_portals, unresolved_portals = [], []
    for portal in source.get("portals", []):
        station = portal.get("distance_m")
        try:
            point, tangent = _path_pose(path, chainages, station)
            candidate, reason = _point_in_runs(
                point, station, tangent, index, samples)
        except (TypeError, ValueError, IndexError):
            candidate, reason = None, "invalid_portal_location"
        item = {
            "kind": portal.get("kind"),
            "distance_m": round(station, 3) if isinstance(station, (int, float)) else None,
        }
        if candidate:
            item.update(
                status="matched_to_graph",
                edge_id=candidate.edge.id,
                offset_m=round(candidate.distance_m, 3),
                fraction=round(candidate.fraction, 6),
            )
            matched_portals.append(item)
        else:
            item.update(status="unresolved", reason=reason)
            unresolved_portals.append(item)

    boundary_extensions = _boundary_run_extensions(
        source, path, chainages, runs, samples, graph, index)
    route_key = [source.get("mode"), source.get("route_id"), source.get("direction")]
    total_length = chainages[-1]
    matched_length = sum(run["length_m"] for run in runs)
    matched_in_bounds = _in_bounds_run_length(
        path, chainages, graph.bounds, runs)
    return {
        "key": route_key,
        "status": "partial_directional_match" if runs else "unmatched",
        "route_length_m": round(total_length, 3),
        "outside_graph_length_m": round(outside_length, 3),
        "in_graph_envelope_length_m": round(total_length - outside_length, 3),
        "graph_covered_length_m": round(matched_length, 3),
        "graph_covered_in_graph_envelope_m": round(matched_in_bounds, 3),
        "matched_runs": runs,
        "line_sample_reasons": dict(sorted(reasons.items())),
        "matched_stops": matched_stops,
        "unresolved_stops": unresolved_stops,
        "matched_portals": matched_portals,
        "unresolved_portals": unresolved_portals,
        "exact_boundary_extensions": boundary_extensions,
        "_accepted_samples": samples,
    }


def match_package(package, graph, *, district_version):
    """Match route fragments to connected, directionally legal game-road edges."""
    _verify_route_package(package)
    scope = package.get("route_scope")
    if not isinstance(scope, dict) or scope.get("kind") != "explicit":
        raise MatchDataError("An explicitly scoped validated route package is required")
    if package.get("origin") != graph.document.get("origin"):
        raise MatchDataError("Route and road graph coordinate origins do not match")
    routes = package.get("routes")
    if not isinstance(routes, list):
        raise MatchDataError("Route package routes must be a list")
    selected = scope.get("selected_routes")
    if not isinstance(selected, list):
        raise MatchDataError("Explicit route scope must list its selected routes")
    selected_keys = [_route_key(route) for route in selected]
    route_keys = [_route_key(route) for route in routes]
    if (len(set(selected_keys)) != len(selected_keys)
            or len(set(route_keys)) != len(route_keys)
            or set(selected_keys) != set(route_keys)):
        raise MatchDataError("Explicit route scope does not match route records")
    index = RoadIndex(graph)
    records = [_route_record(route, graph, index) for route in routes]
    summary = {
        "route_count": len(records),
        "routes_with_directional_matches": sum(bool(item["matched_runs"]) for item in records),
        "matched_run_count": sum(len(item["matched_runs"]) for item in records),
        "matched_path_length_m": round(sum(item["graph_covered_length_m"] for item in records), 3),
        "in_graph_envelope_path_length_m": round(
            sum(item["in_graph_envelope_length_m"] for item in records), 3),
        "matched_in_graph_envelope_path_length_m": round(
            sum(item["graph_covered_in_graph_envelope_m"] for item in records), 3),
        "outside_graph_path_length_m": round(
            sum(item["outside_graph_length_m"] for item in records), 3),
        "matched_stops": sum(len(item["matched_stops"]) for item in records),
        "unresolved_stops": sum(len(item["unresolved_stops"]) for item in records),
        "matched_portals": sum(len(item["matched_portals"]) for item in records),
        "unresolved_portals": sum(len(item["unresolved_portals"]) for item in records),
        "stop_unresolved_reasons": dict(sorted(Counter(
            stop["reason"] for item in records for stop in item["unresolved_stops"]
        ).items())),
        "portal_unresolved_reasons": dict(sorted(Counter(
            portal["reason"] for item in records for portal in item["unresolved_portals"]
        ).items())),
        "exact_boundary_extensions": sum(
            item["status"] == "connected"
            for record in records
            for item in record["exact_boundary_extensions"]
        ),
        "unresolved_exact_boundary_extensions": sum(
            item["status"] != "connected"
            for record in records
            for item in record["exact_boundary_extensions"]
        ),
        "line_sample_reasons": dict(sorted(Counter(
            reason for item in records
            for reason, count in item["line_sample_reasons"].items()
            for _ in range(count)
        ).items())),
    }
    for item in records:
        item.pop("_accepted_samples")
    return {
        "schema_version": 1,
        "kind": "offline_transit_road_graph_match_audit",
        "status": "internal_only_not_bus_legality_or_live_traffic",
        "route_package_version": package["version"],
        "district_map_version": district_version,
        "origin": package["origin"],
        "policy": {
            "max_match_distance_m": MAX_MATCH_DISTANCE_M,
            "max_direction_deviation_degrees": MAX_DIRECTION_DEVIATION_DEG,
            "ambiguity_margin_m": AMBIGUITY_MARGIN_M,
            "sample_spacing_m": MAX_SAMPLE_SPACING_M,
            "minimum_reported_run_m": MIN_MATCH_RUN_M,
            "maximum_transition_endpoint_distance_m": MAX_TRANSITION_DISTANCE_M,
            "wrongway_edges": "excluded",
            "restricted_edges": "unresolved; road graph restriction flags are not bus-specific",
            "turns": "RoadMap.legal and its encoded restriction history",
            "edge_endpoints": "candidate projections beyond directed edge endpoints are excluded",
            "route_context": "retain only candidates on a unique legal path through the contiguous candidate segment",
            "stop_order": "only uniquely projected, monotonically ordered validated stops constrain candidate paths",
            "exact_boundary_extensions": (
                "project the exact route boundary and every <=5 m intermediate point; "
                "extend only a unique adjacent run on the same directed edge"
            ),
            "max_route_context_paths": MAX_CONTEXT_PATHS,
            "bus_access": "not certified by the game road graph",
            "outside_graph": "left unresolved; no external road paths are inferred",
        },
        "graph_limitations": {
            "unsupported_turn_restrictions": len(
                graph.document.get("unsupported_restrictions", [])),
            "conditional_restriction_notes": len(
                graph.document.get("conditional_notes", [])),
        },
        "summary": summary,
        "routes": records,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route_package", type=Path)
    parser.add_argument("district", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        package = json.loads(args.route_package.read_bytes())
        district = json.loads(args.district.read_bytes())
        from roads import RoadMap

        graph = RoadMap(args.district)
        report = match_package(package, graph, district_version=district["version"])
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(report["summary"], ensure_ascii=False, sort_keys=True))
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
