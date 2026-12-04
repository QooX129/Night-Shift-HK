"""Audit complete district-section coverage in a directed road-match report.

This identifies offline graph-match candidates only; it does not certify bus
access or authorize live traffic.
"""

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import sys

from tools.match_transit_roads import (
    MAX_SAMPLE_SPACING_M, MatchDataError, _route_chainages, _route_key,
    _verify_route_package,
)


_EPSILON_M = 0.001


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MatchDataError(f"{label} must be finite")
    if not math.isfinite(value):
        raise MatchDataError(f"{label} must be finite")
    return value


def _unique_records(records, key, label):
    if not isinstance(records, list):
        raise MatchDataError(f"{label} must be a list")
    indexed = {}
    for record in records:
        if not isinstance(record, dict):
            raise MatchDataError(f"{label} entries must be objects")
        identity = key(record)
        if identity in indexed:
            raise MatchDataError(f"{label} contain duplicate identities")
        indexed[identity] = record
    return indexed


def _stop_key(stop):
    return stop.get("stop_sequence"), stop.get("stop_id")


def _audit_key(record):
    value = record.get("key")
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise MatchDataError("Route-matching audit keys must have three values")
    return tuple(_route_key({
        "mode": value[0], "route_id": value[1], "direction": value[2],
    }))


def _portal_matches(records, kind, distance):
    return [
        item for item in records
        if item.get("kind") == kind
        and isinstance(item.get("distance_m"), (int, float))
        and abs(item["distance_m"] - distance) <= _EPSILON_M
    ]


def _assess_section(route, matched, section_index, section, global_bus_blockers):
    route_length = _route_chainages(route.get("path"))[-1]
    start = _number(section.get("start_m"), "Section start")
    end = _number(section.get("end_m"), "Section end")
    if start < 0 or start >= end or end > route_length + _EPSILON_M:
        raise MatchDataError("District section bounds are invalid")

    graph_blockers = []
    runs = matched.get("matched_runs")
    if not isinstance(runs, list):
        raise MatchDataError("Matched runs must be a list")
    boundary_extensions = matched.get("exact_boundary_extensions", [])
    if not isinstance(boundary_extensions, list):
        raise MatchDataError("Exact boundary extensions must be a list")
    for extension in boundary_extensions:
        if not isinstance(extension, dict):
            raise MatchDataError("Exact boundary extension entries must be objects")
        kind = extension.get("kind")
        status = extension.get("status")
        _number(extension.get("distance_m"), "Boundary extension chainage")
        if kind not in ("entry", "exit") or status not in ("connected", "unresolved"):
            raise MatchDataError("Exact boundary extension data is invalid")
        if status == "connected" and (
                type(extension.get("run_index")) is not int
                or extension["run_index"] < 0
                or not isinstance(extension.get("edge_id"), str)):
            raise MatchDataError("Connected boundary extension data is invalid")

    raw_covering_runs = []
    validated_runs = []
    for run_index, run in enumerate(runs):
        if not isinstance(run, dict):
            raise MatchDataError("Matched run entries must be objects")
        run_start = _number(run.get("start_m"), "Matched run start")
        run_end = _number(run.get("end_m"), "Matched run end")
        edge_ids = run.get("edge_ids")
        if (run_start < 0 or run_start >= run_end or not isinstance(edge_ids, list)
                or not edge_ids or any(not isinstance(edge_id, str) for edge_id in edge_ids)):
            raise MatchDataError("Matched run data is invalid")
        validated_runs.append((run_index, run, run_start, run_end, edge_ids))
        if run_start <= start + _EPSILON_M and run_end >= end - _EPSILON_M:
            raw_covering_runs.append((run_index, run))

    verified_extensions = []
    for kind, boundary in (("entry", start), ("exit", end)):
        matches = _portal_matches(boundary_extensions, kind, boundary)
        if len(matches) > 1:
            graph_blockers.append(f"ambiguous_exact_boundary_extension:{kind}")
            continue
        if len(matches) != 1 or matches[0].get("status") != "connected":
            continue
        extension = matches[0]
        run_index = extension["run_index"]
        run_data = next(
            (item for item in validated_runs if item[0] == run_index), None)
        if run_data is None:
            graph_blockers.append(f"invalid_exact_boundary_extension:{kind}")
            continue
        _, _, run_start, run_end, edge_ids = run_data
        gap = run_start - boundary if kind == "entry" else boundary - run_end
        expected_edge = edge_ids[0] if kind == "entry" else edge_ids[-1]
        if (extension["edge_id"] != expected_edge
                or gap <= _EPSILON_M
                or gap > MAX_SAMPLE_SPACING_M + _EPSILON_M):
            graph_blockers.append(f"invalid_exact_boundary_extension:{kind}")
            continue
        verified_extensions.append({
            "kind": kind,
            "distance_m": round(boundary, 3),
            "edge_id": extension["edge_id"],
            "run_index": run_index,
        })

    covering_runs = []
    for run_index, run, run_start, run_end, edge_ids in validated_runs:
        effective_start, effective_end = run_start, run_end
        used_extensions = []
        for kind, boundary in (("entry", start), ("exit", end)):
            if (kind == "entry" and boundary >= run_start - _EPSILON_M
                    or kind == "exit" and boundary <= run_end + _EPSILON_M):
                continue
            extension = next(
                (item for item in verified_extensions
                 if item["kind"] == kind
                 and item["run_index"] == run_index
                 and abs(item["distance_m"] - boundary) <= _EPSILON_M),
                None,
            )
            if extension is None:
                continue
            if kind == "entry":
                effective_start = boundary
            else:
                effective_end = boundary
            used_extensions.append({
                "kind": kind,
                "distance_m": round(boundary, 3),
                "edge_id": extension["edge_id"],
                "run_index": run_index,
            })
        if effective_start <= start + _EPSILON_M and effective_end >= end - _EPSILON_M:
            covering_runs.append(
                (run_index, run, effective_start, effective_end, used_extensions))
    selected_run = None
    if len(covering_runs) == 1:
        selected_run = covering_runs[0]
    elif not covering_runs:
        graph_blockers.append("no_connected_run_proves_exact_section_range")
    else:
        graph_blockers.append("multiple_sampled_runs_bracket_section")

    stops = route.get("stops")
    if not isinstance(stops, list):
        raise MatchDataError("Route stops must be a list")
    relevant_stops = []
    for stop in stops:
        if not isinstance(stop, dict):
            raise MatchDataError("Route stop entries must be objects")
        distance = _number(stop.get("distance_m"), "Stop chainage")
        if start - _EPSILON_M <= distance <= end + _EPSILON_M:
            relevant_stops.append(stop)
    if not relevant_stops:
        graph_blockers.append("no_relevant_stops_in_section")

    matched_stops = matched.get("matched_stops")
    unresolved_stops = matched.get("unresolved_stops")
    if not isinstance(matched_stops, list) or not isinstance(unresolved_stops, list):
        raise MatchDataError("Matched and unresolved stops must be lists")
    stop_records = matched_stops + unresolved_stops
    if any(not isinstance(item, dict) for item in stop_records):
        raise MatchDataError("Matched and unresolved stop entries must be objects")
    required_stop_matches = []
    for stop in relevant_stops:
        key = _stop_key(stop)
        records = [item for item in stop_records if _stop_key(item) == key]
        result = {
            "stop_id": stop.get("stop_id"),
            "stop_sequence": stop.get("stop_sequence"),
            "distance_m": round(stop["distance_m"], 3),
            "matched": False,
        }
        if len(records) != 1 or records[0].get("status") != "matched_to_graph":
            graph_blockers.append(f"unmatched_stop:{stop.get('stop_sequence')}")
        else:
            record = records[0]
            result.update(edge_id=record.get("edge_id"), matched=True)
            if (abs(_number(record.get("distance_m"), "Matched stop chainage")
                    - stop["distance_m"]) > _EPSILON_M):
                graph_blockers.append(f"stop_chainage_mismatch:{stop.get('stop_sequence')}")
                result["matched"] = False
            if selected_run is not None:
                run_index, run, effective_start, effective_end, _ = selected_run
                if (not effective_start - _EPSILON_M <= stop["distance_m"]
                        <= effective_end + _EPSILON_M
                        or record.get("edge_id") not in run["edge_ids"]):
                    graph_blockers.append(f"stop_outside_section_run:{stop.get('stop_sequence')}")
                    result["matched"] = False
        required_stop_matches.append(result)

    portals = route.get("portals")
    if (not isinstance(portals, list)
            or any(not isinstance(item, dict) for item in portals)):
        raise MatchDataError("Route portals must be a list")
    matched_portals = matched.get("matched_portals")
    unresolved_portals = matched.get("unresolved_portals")
    if not isinstance(matched_portals, list) or not isinstance(unresolved_portals, list):
        raise MatchDataError("Matched and unresolved portals must be lists")
    portal_records = matched_portals + unresolved_portals
    if any(not isinstance(item, dict) for item in portal_records):
        raise MatchDataError("Matched and unresolved portal entries must be objects")
    required_portals = []
    for kind, distance, is_route_endpoint in (
        ("entry", start, start <= _EPSILON_M),
        ("exit", end, abs(end - route_length) <= _EPSILON_M),
    ):
        item = {"kind": kind, "distance_m": round(distance, 3), "matched": False}
        if is_route_endpoint:
            item["required"] = False
            item["reason"] = "route_endpoint_has_no_boundary_portal"
            required_portals.append(item)
            continue
        item["required"] = True
        package_portals = _portal_matches(portals, kind, distance)
        if len(package_portals) != 1:
            graph_blockers.append(f"missing_or_ambiguous_package_portal:{kind}")
            required_portals.append(item)
            continue
        matches = _portal_matches(portal_records, kind, distance)
        if len(matches) != 1 or matches[0].get("status") != "matched_to_graph":
            graph_blockers.append(f"unmatched_portal:{kind}")
        else:
            record = matches[0]
            item.update(edge_id=record.get("edge_id"), matched=True)
            if selected_run is not None:
                _, run, effective_start, effective_end, _ = selected_run
                if (not effective_start - _EPSILON_M <= distance
                        <= effective_end + _EPSILON_M
                        or record.get("edge_id") not in run["edge_ids"]):
                    graph_blockers.append(f"portal_outside_section_run:{kind}")
                    item["matched"] = False
        required_portals.append(item)

    reasons = matched.get("line_sample_reasons")
    if not isinstance(reasons, dict):
        raise MatchDataError("Line sample reasons must be an object")
    restricted_count = reasons.get("restricted_access_unresolved", 0)
    if type(restricted_count) is not int or restricted_count < 0:
        raise MatchDataError("Restricted-access reason count is invalid")
    if restricted_count:
        graph_blockers.append("route_has_unlocated_restricted_access_gap")

    graph_blockers = sorted(set(graph_blockers))
    live_blockers = list(global_bus_blockers)
    if graph_blockers:
        live_blockers.append("section_graph_match_incomplete")
    used_extensions = selected_run[4] if selected_run else []
    graph_evidence_complete = not graph_blockers
    return {
        "section_index": section_index,
        "start_m": round(start, 3),
        "end_m": round(end, 3),
        "sampled_run_brackets_section": len(raw_covering_runs) == 1,
        "complete_sampled_evidence": graph_evidence_complete and not used_extensions,
        "complete_graph_evidence": graph_evidence_complete,
        "matched_run_index": selected_run[0] if selected_run else None,
        "matched_run_edge_ids": selected_run[1]["edge_ids"] if selected_run else [],
        "exact_boundary_extensions": verified_extensions,
        "extensions_used_to_cover_section": used_extensions,
        "required_stop_matches": required_stop_matches,
        "required_portals": required_portals,
        "graph_match_blockers": graph_blockers,
        "usable_for_live_buses": not live_blockers and not graph_blockers,
        "live_bus_blockers": live_blockers,
    }


def build_eligibility(package, match_audit, district, *, match_audit_sha256=None):
    """Return a hashed per-section completeness audit; never approve live buses."""
    _verify_route_package(package)
    if not isinstance(district, dict) or not isinstance(district.get("version"), str):
        raise MatchDataError("A versioned district map is required")
    scope = package.get("route_scope")
    if not isinstance(scope, dict) or scope.get("kind") != "explicit":
        raise MatchDataError("An explicitly scoped route package is required")
    if (not isinstance(match_audit, dict)
            or match_audit.get("kind") != "offline_transit_road_graph_match_audit"
            or match_audit.get("status") != "internal_only_not_bus_legality_or_live_traffic"):
        raise MatchDataError("An offline route-matching audit is required")
    if match_audit.get("route_package_version") != package["version"]:
        raise MatchDataError("Route-matching audit package hash does not match")
    if match_audit.get("district_map_version") != district["version"]:
        raise MatchDataError("Route-matching audit district version does not match")
    if (package.get("origin") != match_audit.get("origin")
            or package.get("origin") != district.get("origin")):
        raise MatchDataError("Route package, audit, and district origins must match")

    routes = package.get("routes")
    selected = scope.get("selected_routes")
    audit_routes = match_audit.get("routes")
    if not isinstance(routes, list) or not isinstance(selected, list):
        raise MatchDataError("Route package scope and routes must be lists")
    route_keys = [_route_key(route) for route in routes]
    selected_keys = [_route_key(route) for route in selected]
    if (len(set(route_keys)) != len(route_keys)
            or len(set(selected_keys)) != len(selected_keys)
            or set(route_keys) != set(selected_keys)):
        raise MatchDataError("Explicit route scope does not match route records")
    audit_index = _unique_records(
        audit_routes, _audit_key,
        "Route-matching audit routes",
    )
    if set(audit_index) != set(route_keys):
        raise MatchDataError("Route-matching audit routes do not match the package")

    limitations = match_audit.get("graph_limitations")
    if not isinstance(limitations, dict):
        raise MatchDataError("Route-matching graph limitations are missing")
    conditional_notes = limitations.get("conditional_restriction_notes", 0)
    unsupported = limitations.get("unsupported_turn_restrictions", 0)
    if (type(conditional_notes) is not int or conditional_notes < 0
            or type(unsupported) is not int or unsupported < 0):
        raise MatchDataError("Graph limitation counts are invalid")
    global_bus_blockers = ["bus_specific_access_not_certified"]
    if conditional_notes:
        global_bus_blockers.append("conditional_turn_restrictions_unresolved")
    if unsupported:
        global_bus_blockers.append("unsupported_turn_restrictions_present")

    sections = []
    for route, key in zip(routes, route_keys):
        matched = audit_index[key]
        route_sections = route.get("district_sections")
        if not isinstance(route_sections, list):
            raise MatchDataError("District sections must be a list")
        for index, section in enumerate(route_sections):
            sections.append({
                "key": list(key),
                **_assess_section(
                    route, matched, index, section, global_bus_blockers,
                ),
            })
    reasons = Counter(
        blocker
        for section in sections
        for blocker in section["graph_match_blockers"]
    )
    report = {
        "schema_version": 1,
        "kind": "offline_transit_section_eligibility_audit",
        "status": "offline_graph_match_only_not_bus_access_or_live_traffic_approval",
        "coverage_method": {
            "run_endpoints": "route chainages of matched sample midpoints",
            "relevant_stops": (
                "stop chainage within section bounds inclusive with 0.001 m tolerance; "
                "route-wide in_district flag is not used"
            ),
            "exact_section_boundary_projections": (
                "unique directed-edge projections are sampled at the exact boundary "
                "and every <=5 m point to the adjacent matched run; only same-edge "
                "extensions with valid route history are accepted"
            ),
            "endpoint_extrapolation": False,
            "interpretation": (
                "No connected graph proof does not establish that a section is physically unusable."
            ),
        },
        "route_package_version": package["version"],
        "district_map_version": district["version"],
        "match_audit_sha256": match_audit_sha256,
        "summary": {
            "route_count": len(routes),
            "district_section_count": len(sections),
            "sections_with_complete_sampled_evidence": sum(
                section["complete_sampled_evidence"] for section in sections),
            "sections_without_complete_sampled_evidence": sum(
                not section["complete_sampled_evidence"] for section in sections),
            "sections_with_complete_graph_evidence": sum(
                section["complete_graph_evidence"] for section in sections),
            "sections_with_exact_boundary_extensions": sum(
                bool(section["exact_boundary_extensions"]) for section in sections),
            "exact_boundary_extension_count": sum(
                len(section["exact_boundary_extensions"]) for section in sections),
            "sections_bracketed_by_one_sampled_run": sum(
                section["sampled_run_brackets_section"] for section in sections),
            "usable_for_live_buses": sum(
                section["usable_for_live_buses"] for section in sections),
            "graph_match_blocker_counts": dict(sorted(reasons.items())),
            "live_bus_blockers": global_bus_blockers,
        },
        "routes": sections,
    }
    report["version"] = hashlib.sha256(
        json.dumps(report, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route_package", type=Path)
    parser.add_argument("match_audit", type=Path)
    parser.add_argument("district", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        package_bytes = args.route_package.read_bytes()
        audit_bytes = args.match_audit.read_bytes()
        district_bytes = args.district.read_bytes()
        package = json.loads(package_bytes)
        match_audit = json.loads(audit_bytes)
        district = json.loads(district_bytes)
        protected = {args.route_package.resolve(), args.match_audit.resolve(),
                     args.district.resolve()}
        if args.output.resolve() in protected:
            raise MatchDataError("Output cannot overwrite an input")
        report = build_eligibility(
            package, match_audit, district,
            match_audit_sha256=hashlib.sha256(audit_bytes).hexdigest(),
        )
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
