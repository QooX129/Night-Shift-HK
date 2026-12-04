import hashlib
import json
from pathlib import Path
import unittest

from transit_service import (
    ESTIMATED_BOARDING_DEMAND_PER_STOP,
    ESTIMATED_MIDNIGHT_HEADWAY_SECONDS,
    ESTIMATED_PASSENGER_CAPACITY_BY_MODE,
    ESTIMATED_STOP_DWELL_SECONDS,
    MAX_ACTIVE_VEHICLES,
    MAX_SERVICE_ROUTES,
    TransitService,
    TransitServiceError,
)


ROOT = Path(__file__).resolve().parents[1]


def route(route_id, path, stops, portals=None, sections=None, mode="bus"):
    return {
        "mode": mode,
        "route_id": route_id,
        "direction": 1,
        "path": path,
        "stops": stops,
        "portals": portals or [],
        "district_sections": sections or [{"start_m": 0, "end_m": 20}],
    }


def stop(stop_id, sequence, distance):
    return {"stop_id": stop_id, "stop_sequence": sequence, "distance_m": distance}


def package(routes):
    result = {
        "schema_version": 1,
        "route_scope": {
            "kind": "explicit",
            "selected_routes": [
                {"mode": item["mode"], "route_id": item["route_id"],
                 "direction": item["direction"]} for item in routes
            ],
        },
        "routes": routes,
    }
    result["version"] = hashlib.sha256(
        json.dumps(result, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return result


class TransitServiceTests(unittest.TestCase):
    def test_shared_cross_runtime_timeline_fixture(self):
        fixture_dir = ROOT / "tests" / "fixtures"
        data = json.loads((fixture_dir / "transit-service-package.json").read_bytes())
        timeline = json.loads((fixture_dir / "transit-service-timeline.json").read_bytes())
        service = TransitService(data, [tuple(key) for key in timeline["route_keys"]])

        def observe(snapshot):
            events = []
            for event in snapshot["events"]:
                if event["type"] == "stop_arrival":
                    events.append(f"stop:{event['stop_id']}@{event['tick']}")
                elif event["type"] == "passenger_exchange":
                    events.append(
                        f"exchange:{event['vehicle_id']}:{event['stop_id']}:"
                        f"+{event['estimated_boarded']}/-{event['estimated_alighted']}"
                        f"={event['estimated_onboard_passengers']}@{event['tick']}"
                    )
                elif event["type"] == "portal":
                    events.append(f"{event['portal']}:{event['distance_m']:g}@{event['tick']}")
                elif event["type"] == "trip_complete":
                    events.append(f"complete@{event['tick']}")
                else:
                    events.append(event["type"])
            return {
                "tick": snapshot["tick"],
                "paused": snapshot["paused"],
                "vehicles": [
                    [vehicle["id"], round(vehicle["distance_m"], 6), vehicle["status"],
                     vehicle["dwell_ticks_remaining"], vehicle["in_district"],
                     vehicle["estimated_onboard_passengers"],
                     vehicle["estimated_passenger_capacity"]]
                    for vehicle in snapshot["vehicles"]
                ],
                "events": events,
            }

        for step in timeline["steps"]:
            if step["action"] == "snapshot":
                snapshot = service.snapshot()
            elif step["action"] == "advance":
                snapshot = service.advance(step["ticks"])
            else:
                snapshot = getattr(service, step["action"])()
            self.assertEqual(observe(snapshot), step["expect"])
        self.assertEqual(snapshot["estimates"], timeline["estimates"])

    def test_estimated_passenger_exchange_is_bounded_and_replay_stable(self):
        fixture_dir = ROOT / "tests" / "fixtures"
        data = json.loads(
            (fixture_dir / "transit-service-capacity-package.json").read_bytes())
        key = ("gmb", 8, 1)
        service = TransitService(data, [key])
        initial = service.snapshot()
        vehicle_id = initial["vehicles"][0]["id"]
        self.assertEqual(initial["vehicles"][0]["estimated_onboard_passengers"], 0)
        self.assertEqual(
            initial["vehicles"][0]["estimated_passenger_capacity"],
            ESTIMATED_PASSENGER_CAPACITY_BY_MODE["gmb"],
        )
        self.assertEqual(initial["estimates"]["passenger_model"],
                         "deterministic_game_estimate_not_observed_demand")
        self.assertEqual(
            initial["estimates"]["boarding_demand_per_nonterminal_stop"],
            ESTIMATED_BOARDING_DEMAND_PER_STOP,
        )

        finished = service.advance(8_000)
        exchanges = [
            event for event in finished["events"]
            if event["type"] == "passenger_exchange"
        ]
        self.assertEqual(
            [(event["stop_sequence"], event["estimated_boarded"],
              event["estimated_alighted"], event["estimated_onboard_passengers"])
             for event in exchanges],
            [(1, 8, 0, 8), (2, 8, 3, 13), (3, 8, 5, 16),
             (4, 6, 6, 16), (5, 0, 16, 0)],
        )
        self.assertTrue(all(event["vehicle_id"] == vehicle_id for event in exchanges))
        self.assertTrue(all(
            0 <= event["estimated_onboard_passengers"]
            <= event["estimated_passenger_capacity"] == 16
            for event in exchanges
        ))
        self.assertEqual(finished["vehicles"], [])

        replay = TransitService(data, [key])
        self.assertEqual(replay.advance(8_000), finished)

    def test_midnight_dispatch_uses_estimated_headway_and_removes_completed_vehicle(self):
        source = route(1, [[0, 0], [20, 0]],
                       [stop("terminal", 1, 0), stop("end", 2, 20)])
        service = TransitService(package([source]), [("bus", 1, 1)])
        initial = service.snapshot()
        self.assertEqual(initial["tick"], 0)
        self.assertEqual(len(initial["vehicles"]), 1)
        self.assertEqual(initial["estimates"], {
            "basis": "game_estimate_not_published_schedule",
            "published_schedule": False,
            "start": "midnight_tick_zero",
            "headway_seconds": ESTIMATED_MIDNIGHT_HEADWAY_SECONDS,
            "dwell_seconds": ESTIMATED_STOP_DWELL_SECONDS,
            "cruise_speed_mps": 8.0,
            "boarding_demand_per_nonterminal_stop": ESTIMATED_BOARDING_DEMAND_PER_STOP,
            "passenger_capacity_by_mode": ESTIMATED_PASSENGER_CAPACITY_BY_MODE,
            "passenger_model": "deterministic_game_estimate_not_observed_demand",
            "alighting_rule": "ceil_one_third_at_intermediate_stops_all_at_final_stop",
            "capacity_basis": "game_estimate_not_verified_vehicle_capacity",
        })

        service.advance(3_000)
        self.assertEqual(service.snapshot()["vehicles"], [])
        service.advance(ESTIMATED_MIDNIGHT_HEADWAY_SECONDS * 60 - 3_000 - 1)
        self.assertEqual(service.snapshot()["vehicles"], [])
        next_departure = service.advance(1)
        self.assertEqual(len(next_departure["vehicles"]), 1)
        self.assertEqual(
            [event["type"] for event in next_departure["events"]].count("departure"), 2)

    def test_pause_freezes_stop_dwell_and_route_progress(self):
        source = route(
            1, [[0, 0], [20, 0]],
            [stop("middle", 1, 8), stop("end", 2, 20)],
            portals=[{"kind": "entry", "distance_m": 5},
                     {"kind": "exit", "distance_m": 12}],
            sections=[{"start_m": 5, "end_m": 12}],
        )
        service = TransitService(package([source]), [("bus", 1, 1)])
        at_stop = service.advance(60)
        vehicle = at_stop["vehicles"][0]
        self.assertEqual(vehicle["status"], "dwelling")
        self.assertEqual(vehicle["distance_m"], 8)
        self.assertTrue(vehicle["in_district"])
        self.assertIn("middle", [
            event.get("stop_id") for event in at_stop["events"]
            if event["type"] == "stop_arrival"
        ])

        paused = service.pause()
        frozen = service.advance(10_000)
        self.assertTrue(frozen["paused"])
        self.assertEqual(frozen["tick"], paused["tick"])
        self.assertEqual(frozen["vehicles"], paused["vehicles"])
        service.resume()
        after_dwell = service.advance(ESTIMATED_STOP_DWELL_SECONDS * 60)
        self.assertEqual(after_dwell["vehicles"][0]["distance_m"], 8)
        moving = service.advance(1)
        self.assertGreater(moving["vehicles"][0]["distance_m"], 8)

    def test_real_route_continues_outside_and_reenters_without_vehicle_replacement(self):
        package_path = ROOT / "data" / "route-package-validated-routes.json"
        data = json.loads(package_path.read_bytes())
        key = ("bus", 1000492, 1)
        source = next(item for item in data["routes"]
                      if (item["mode"], item["route_id"], item["direction"]) == key)
        service = TransitService(data, [key])
        vehicle_id = service.snapshot()["vehicles"][0]["id"]

        reentered = False
        for _ in range(1_200):
            snapshot = service.advance(60)
            portals = [
                event["portal"] for event in snapshot["events"]
                if event["type"] == "portal" and event["vehicle_id"] == vehicle_id
            ]
            if portals[:3] == ["entry", "exit", "entry"]:
                reentered = True
                vehicle = next(v for v in snapshot["vehicles"] if v["id"] == vehicle_id)
                self.assertTrue(vehicle["in_district"])
                self.assertGreater(vehicle["distance_m"], source["portals"][2]["distance_m"])
                break

        self.assertTrue(reentered, "the route's same vehicle must cross exit then re-entry")
        self.assertEqual(source["portals"][1]["kind"], "exit")
        self.assertEqual(source["portals"][2]["kind"], "entry")

    def test_vehicle_cap_skips_due_departures_without_backlog(self):
        routes = [
            route(index, [[0, 0], [100_000, 0]],
                  [stop(f"{index}-start", 1, 0), stop(f"{index}-end", 2, 100_000)],
                  sections=[{"start_m": 0, "end_m": 100_000}])
            for index in range(MAX_SERVICE_ROUTES)
        ]
        service = TransitService(
            package(routes),
            [(item["mode"], item["route_id"], item["direction"]) for item in routes],
        )
        service.advance(100_000)
        snapshot = service.advance(8_000)
        self.assertEqual(len(snapshot["vehicles"]), MAX_ACTIVE_VEHICLES)
        skipped = [event for event in snapshot["events"]
                   if event["type"] == "departure_skipped"]
        self.assertEqual(len(skipped), MAX_SERVICE_ROUTES)
        self.assertTrue(all(event["reason"] == "active_vehicle_cap" for event in skipped))
        next_departures = [item["tick"] for item in snapshot["next_departure_ticks"]]
        self.assertEqual(set(next_departures), {
            ESTIMATED_MIDNIGHT_HEADWAY_SECONDS * 60 * 3,
        })
        before = len([event for event in snapshot["events"]
                      if event["type"] == "departure"])
        following = service.advance(1)
        self.assertEqual(len(following["vehicles"]), MAX_ACTIVE_VEHICLES)
        self.assertEqual(len([event for event in following["events"]
                              if event["type"] == "departure"]), before)

    def test_service_requires_explicit_approved_bounded_route_keys(self):
        source = route(1, [[0, 0], [20, 0]],
                       [stop("origin", 1, 0), stop("end", 2, 20)])
        data = package([source])
        for keys in ([], [("bus", 9, 1)], [("bus", 1, 1), ("bus", 1, 1)],
                     [("bus", i, 1) for i in range(MAX_SERVICE_ROUTES + 1)]):
            with self.subTest(keys=keys), self.assertRaises(TransitServiceError):
                TransitService(data, keys)

    def test_accepts_builder_hashed_package(self):
        source = route(1, [[0, 0], [20, 0]],
                       [stop("origin", 1, 0), stop("end", 2, 20)])
        data = package([source])
        expected = hashlib.sha256(
            json.dumps(
                {key: value for key, value in data.items() if key != "version"},
                sort_keys=True, ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()

        self.assertEqual(data["version"], expected)
        service = TransitService(data, [("bus", 1, 1)])
        self.assertEqual(list(service.routes), [("bus", 1, 1)])

    def test_rejects_missing_or_mismatched_package_hash(self):
        source = route(1, [[0, 0], [20, 0]],
                       [stop("origin", 1, 0), stop("end", 2, 20)])
        missing_hash = package([source])
        del missing_hash["version"]
        with self.assertRaisesRegex(TransitServiceError, "missing its version hash"):
            TransitService(missing_hash, [("bus", 1, 1)])

        altered_route = package([route(
            1, [[0, 0], [20, 0]], [stop("origin", 1, 0), stop("end", 2, 20)])])
        altered_route["routes"][0]["path"][1][0] = 21
        with self.assertRaisesRegex(TransitServiceError, "version hash mismatch"):
            TransitService(altered_route, [("bus", 1, 1)])

        altered_scope = package([route(
            1, [[0, 0], [20, 0]], [stop("origin", 1, 0), stop("end", 2, 20)])])
        altered_scope["route_scope"]["selected_routes"][0]["route_id"] = 2
        with self.assertRaisesRegex(TransitServiceError, "version hash mismatch"):
            TransitService(altered_scope, [("bus", 1, 1)])


if __name__ == "__main__":
    unittest.main()
