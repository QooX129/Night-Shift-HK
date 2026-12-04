import copy
import json
import unittest
from pathlib import Path

from tools.junction_conflicts import decide_junction, quadratic_sweep_radius

ROOT = Path(__file__).resolve().parents[1]


MOVEMENTS = {
    "east_west": {
        "path": [[-10, 0], [10, 0]],
        "provenance": "explicit test movement path",
        "deck_proven": True, "sweep_proven": True,
        "sweep_radius_m": 2.5,
    },
    "north_south": {
        "path": [[0, -10], [0, 10]],
        "provenance": "explicit test movement path",
        "deck_proven": True, "sweep_proven": True,
        "sweep_radius_m": 2.5,
    },
    "parallel": {
        "path": [[-10, 8], [10, 8]],
        "provenance": "explicit test movement path",
        "deck_proven": True, "sweep_proven": True,
        "sweep_radius_m": 2.5,
    },
}


class JunctionConflictTests(unittest.TestCase):
    def decide(self, requests, active_reservations=None, movements=MOVEMENTS):
        return decide_junction(
            [{"occupancy_proven": True, "body": {"length": 4, "width": 2}, **request}
             for request in requests], movements, conflict_distance_m=1,
            active_reservations=[{"body": {"length": 4, "width": 2}, **reservation}
                                 for reservation in active_reservations or []])

    def test_shared_python_javascript_contract_fixture(self):
        fixture = json.loads(
            (ROOT / "tests/fixtures/junction-reservations.json").read_text())
        for case in fixture["cases"]:
            with self.subTest(case=case["name"]):
                result = decide_junction(
                    case["requests"], fixture["movements"],
                    fixture["conflict_distance_m"],
                    case.get("active_reservations"),
                )
                self.assertEqual(result["movement_conflicts"],
                                 fixture["expected_movement_conflicts"])
                self.assertEqual(result["decisions"], case["expected_decisions"])
                self.assertFalse(result["live_integration"])
                self.assertEqual(result["signal_phases"], "not_modeled_or_inferred")

    def test_conflicts_yield_in_stable_tick_then_actor_order(self):
        movements = {key: MOVEMENTS[key] for key in ("east_west", "north_south")}
        requests = [
            {"actor_id": "zeta", "movement_id": "east_west", "tick": 4,
             "duration_ticks": 3, "receiving_space_available": True},
            {"actor_id": "alpha", "movement_id": "north_south", "tick": 4,
             "duration_ticks": 3, "receiving_space_available": True},
        ]
        result = self.decide(requests, movements=movements)
        shuffled = self.decide(list(reversed(requests)), movements=movements)
        self.assertEqual(result, shuffled)
        self.assertEqual(result["movement_conflicts"], [
            ["east_west", "east_west"], ["north_south", "north_south"],
            ["east_west", "north_south"],
        ])
        self.assertEqual(
            [(item["actor_id"], item["status"], item.get("blocked_by"))
             for item in result["decisions"]],
            [("alpha", "reserved", None), ("zeta", "yield", "alpha")],
        )
        self.assertFalse(result["live_integration"])
        self.assertEqual(result["signal_phases"], "not_modeled_or_inferred")

    def test_earlier_tick_wins_even_when_actor_id_sorts_later(self):
        movements = {key: MOVEMENTS[key] for key in ("east_west", "north_south")}
        result = self.decide([
            {"actor_id": "alpha", "movement_id": "north_south", "tick": 5,
             "duration_ticks": 2, "receiving_space_available": True},
            {"actor_id": "zeta", "movement_id": "east_west", "tick": 4,
             "duration_ticks": 2, "receiving_space_available": True},
        ], movements=movements)
        self.assertEqual(
            [(item["actor_id"], item["status"], item.get("blocked_by"))
             for item in result["decisions"]],
            [("zeta", "reserved", None), ("alpha", "yield", "zeta")],
        )

    def test_nonconflicting_movements_can_reserve_together(self):
        movements = {key: MOVEMENTS[key] for key in ("east_west", "parallel")}
        result = self.decide([
            {"actor_id": "a", "movement_id": "east_west", "tick": 2,
             "duration_ticks": 4, "receiving_space_available": True},
            {"actor_id": "b", "movement_id": "parallel", "tick": 2,
             "duration_ticks": 4, "receiving_space_available": True},
        ], movements=movements)
        self.assertEqual(result["movement_conflicts"], [
            ["east_west", "east_west"], ["parallel", "parallel"],
        ])
        self.assertEqual([item["status"] for item in result["decisions"]],
                         ["reserved", "reserved"])

    def test_same_movement_requests_cannot_reserve_overlapping_time(self):
        movements = {"east_west": MOVEMENTS["east_west"]}
        result = self.decide([
            {"actor_id": "a", "movement_id": "east_west", "tick": 2,
             "duration_ticks": 3, "receiving_space_available": True},
            {"actor_id": "b", "movement_id": "east_west", "tick": 2,
             "duration_ticks": 3, "receiving_space_available": True},
        ], movements=movements)
        self.assertEqual(result["movement_conflicts"], [["east_west", "east_west"]])
        self.assertEqual(
            [(item["actor_id"], item["status"], item.get("blocked_by"))
             for item in result["decisions"]],
            [("a", "reserved", None), ("b", "yield", "a")],
        )

    def test_unavailable_receiving_space_yields_without_reservation(self):
        result = self.decide([{
            "actor_id": "a", "movement_id": "east_west", "tick": 1,
            "duration_ticks": 2, "receiving_space_available": False,
        }])
        self.assertEqual(result["decisions"][0]["status"], "yield")
        self.assertEqual(result["decisions"][0]["reason"],
                         "receiving_space_unavailable")

    def test_active_reservations_do_not_expire_without_clearance(self):
        active = [{
            "actor_id": "incumbent", "movement_id": "north_south",
            "start_tick": 1, "release_tick": 5,
        }]
        result = self.decide([
            {"actor_id": "during", "movement_id": "east_west", "tick": 4,
             "duration_ticks": 2, "receiving_space_available": True},
            {"actor_id": "after", "movement_id": "east_west", "tick": 5,
             "duration_ticks": 2, "receiving_space_available": True},
        ], active)
        self.assertEqual(
            [(item["actor_id"], item["status"], item.get("blocked_by"))
             for item in result["decisions"]],
            [("during", "yield", "incumbent"), ("after", "yield", "incumbent")],
        )

    def test_release_requires_fresh_full_body_proof_and_retries_keep_reservation(self):
        movements = {key: MOVEMENTS[key] for key in ("east_west", "north_south")}
        request = {"actor_id": "next", "movement_id": "north_south", "tick": 20,
                   "duration_ticks": 2, "receiving_space_available": True}
        active = [{"actor_id": "incumbent", "movement_id": "east_west", "start_tick": 1, "release_tick": 4,
                   "body": {"length": 4, "width": 2}}]
        evidence = {"tick": 20, "x": 16, "y": 0, "length": 4, "width": 2,
                    "deck_proven": True, "sweep_proven": True}
        for change in (None, {"tick": 19}, {"x": 12}, {"deck_proven": False}, {"sweep_proven": False}):
            held = copy.deepcopy(active)
            if change is not None:
                held[0]["occupancy"] = {**evidence, **change}
            result = self.decide([request], held, movements)
            self.assertEqual(result["decisions"][0]["status"], "yield")
            self.assertEqual(result["reservations"], held)
        held = copy.deepcopy(active)
        held[0]["occupancy"] = evidence
        released = self.decide([request], held, movements)
        self.assertEqual(released["decisions"][0]["status"], "reserved")
        self.assertEqual([r["actor_id"] for r in released["reservations"]], ["next"])
        retry = self.decide([request], released["reservations"], movements)
        self.assertEqual(retry["decisions"][0]["status"], "already_reserved")
        self.assertEqual(retry["reservations"], released["reservations"])
        unknown = decide_junction([request], movements, 1, held)
        self.assertEqual(unknown["decisions"][0]["reason"], "occupancy_evidence_unavailable")
        self.assertEqual(unknown["reservations"], held)
        unknown_movement = copy.deepcopy(movements)
        unknown_movement["east_west"].pop("deck_proven")
        denied = self.decide([request], held, unknown_movement)
        self.assertEqual(denied["decisions"][0]["reason"], "movement_evidence_unavailable")
        self.assertEqual(denied["reservations"], held)
        future = [{"actor_id": "future", "movement_id": "east_west", "start_tick": 40, "release_tick": 42}]
        self.assertEqual(self.decide([request], future, movements)["decisions"][0]["status"], "yield")
        conflicting = [*active, {"actor_id": "other", "movement_id": "north_south",
                                 "start_tick": 40, "release_tick": 42}]
        with self.assertRaisesRegex(ValueError, "Conflicting active reservations"):
            self.decide([request], conflicting, movements)

    def test_swept_body_conflicts_and_reserved_dimensions_fail_closed(self):
        movements = {
            "lower": {**MOVEMENTS["east_west"], "path": [[-10, 0], [10, 0]]},
            "upper": {**MOVEMENTS["east_west"], "path": [[-10, 1.5], [10, 1.5]]},
        }
        requests = [{"actor_id": key, "movement_id": key, "tick": 1, "duration_ticks": 1,
                     "receiving_space_available": True} for key in movements]
        result = self.decide(requests, movements=movements)
        self.assertIn(["lower", "upper"], result["movement_conflicts"])
        self.assertEqual([decision["status"] for decision in result["decisions"]], ["reserved", "yield"])
        movements["upper"]["path"] = [[-10, 8], [10, 8]]
        result = self.decide(requests, movements=movements)
        self.assertEqual([decision["status"] for decision in result["decisions"]], ["reserved", "reserved"])
        del movements["upper"]["sweep_radius_m"]
        result = self.decide(requests, movements=movements)
        self.assertTrue(all(decision["reason"] == "movement_evidence_unavailable" for decision in result["decisions"]))
        movements["upper"]["sweep_radius_m"] = 2.5
        too_large = {**requests[0], "body": {"length": 6, "width": 2}}
        self.assertEqual(self.decide([too_large], movements=movements)["decisions"][0]["reason"],
                         "actor_sweep_evidence_unavailable")
        no_body = {**requests[0], "occupancy_proven": True}
        self.assertEqual(decide_junction([no_body], movements, 1)["decisions"][0]["reason"],
                         "actor_sweep_evidence_unavailable")
        incumbent = {"actor_id": "lower", "movement_id": "lower", "start_tick": 1, "release_tick": 2,
                     "body": {"length": 4, "width": 2},
                     "occupancy": {"tick": 20, "x": 16, "y": 0, "length": 1, "width": 1,
                                   "deck_proven": True, "sweep_proven": True}}
        retry = {**requests[0], "tick": 20, "body": {"length": 4.1, "width": 2}}
        mismatch = self.decide([retry], [incumbent], movements)
        self.assertEqual(mismatch["decisions"][0]["reason"], "actor_body_mismatch")
        self.assertEqual(mismatch["reservations"], [incumbent])
        legacy = {key: value for key, value in incumbent.items() if key != "body"}
        unknown = decide_junction([{**requests[1], "tick": 20, "occupancy_proven": True,
                                    "body": {"length": 4, "width": 2}}], movements, 1, [legacy])
        self.assertEqual(unknown["decisions"][0]["reason"], "movement_evidence_unavailable")
        self.assertEqual(unknown["reservations"], [legacy])
        movements["upper"]["path"] = [[0, 0], [1e-200, 0]]
        with self.assertRaisesRegex(ValueError, "unresolvable segment"):
            self.decide(requests, movements=movements)
        movements["upper"]["path"] = [[0, 0], [1e100, 0]]
        with self.assertRaisesRegex(ValueError, "in bounds"):
            self.decide(requests, movements=movements)

    def test_quadratic_sweep_bound_accounts_for_curve_deviation(self):
        body = {"length": 4, "width": 2}
        radius = quadratic_sweep_radius([0, 0], [5, 4], [10, 0], body)
        self.assertAlmostEqual(radius, 2 + 5**.5 + 1e-8)
        for index in range(101):
            progress = index / 100
            deviation = 8 * progress * (1 - progress)
            self.assertLessEqual(deviation + 5**.5, radius)
        movements = {
            "curve": {**MOVEMENTS["east_west"], "path": [[0, 0], [10, 0]], "sweep_radius_m": radius},
            "parallel": {**MOVEMENTS["east_west"], "path": [[0, 6], [10, 6]]},
        }
        requests = [{"actor_id": key, "movement_id": key, "tick": 1, "duration_ticks": 1,
                     "receiving_space_available": True} for key in movements]
        result = self.decide(requests, movements=movements)
        self.assertIn(["curve", "parallel"], result["movement_conflicts"])
        self.assertEqual([item["status"] for item in result["decisions"]], ["reserved", "yield"])

    def test_active_same_movement_reservation_blocks_another_actor(self):
        movements = {"east_west": MOVEMENTS["east_west"]}
        result = self.decide([{
            "actor_id": "new", "movement_id": "east_west", "tick": 3,
            "duration_ticks": 2, "receiving_space_available": True,
        }], [{
            "actor_id": "incumbent", "movement_id": "east_west",
            "start_tick": 2, "release_tick": 5,
        }], movements)
        self.assertEqual(result["decisions"][0]["status"], "yield")
        self.assertEqual(result["decisions"][0]["reason"],
                         "conflicting_reservation")
        self.assertEqual(result["decisions"][0]["blocked_by"], "incumbent")

    def test_actor_with_overlapping_reservation_is_reconciled_without_duplicate(self):
        active = [{
            "actor_id": "same_actor", "movement_id": "east_west",
            "start_tick": 2, "release_tick": 7,
        }]
        same_movement = self.decide([{
            "actor_id": "same_actor", "movement_id": "east_west", "tick": 3,
            "duration_ticks": 2, "receiving_space_available": True,
        }], active)
        self.assertEqual(same_movement["decisions"][0]["status"], "already_reserved")
        self.assertEqual(same_movement["decisions"][0]["reservation_release_tick"], 7)

        other_movement = self.decide([{
            "actor_id": "same_actor", "movement_id": "north_south", "tick": 3,
            "duration_ticks": 2, "receiving_space_available": True,
        }], active)
        self.assertEqual(other_movement["decisions"][0]["status"], "yield")
        self.assertEqual(other_movement["decisions"][0]["reason"],
                         "actor_has_overlapping_reservation")

    def test_paths_require_explicit_provenance(self):
        movements = {
            "unknown": {"path": [[0, 0], [1, 0]]},
        }
        with self.assertRaisesRegex(ValueError, "requires path provenance"):
            decide_junction([], movements, conflict_distance_m=1)


if __name__ == "__main__":
    unittest.main()
