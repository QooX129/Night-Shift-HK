import copy
import json
import math
from pathlib import Path
import unittest

from motorcycle_lifecycle import new_motorcycle_lifecycle, step_motorcycle_lifecycle


FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "motorcycle-lifecycle.json").read_text())


class MotorcycleLifecycleTests(unittest.TestCase):
    def test_shared_timeline_and_snapshot_replay(self):
        state = new_motorcycle_lifecycle(FIXTURE["bike_id"])
        commands = []
        for step in FIXTURE["steps"]:
            for _ in range(step.get("repeat", 1)):
                commands.append(step["input"])
                previous = copy.deepcopy(state)
                state = step_motorcycle_lifecycle(state, **step["input"])
                self.assertEqual(previous["bike_id"], state["bike_id"])
                self.assertTrue(state["bike_solid"])
                if step["input"].get("paused"):
                    self.assertEqual(state, previous)
            self.assertEqual((state["phase"], state["elapsed"]), (step["phase"], step["elapsed"]))
        state = new_motorcycle_lifecycle(FIXTURE["bike_id"])
        for command in commands[:105]:
            state = step_motorcycle_lifecycle(state, **command)
        snapshot = json.loads(json.dumps(state))
        for command in commands[105:]:
            state = step_motorcycle_lifecycle(state, **command)
            snapshot = step_motorcycle_lifecycle(snapshot, **command)
            self.assertEqual(snapshot, state)

    def test_early_clearance_does_not_skip_fall_duration(self):
        state = step_motorcycle_lifecycle(new_motorcycle_lifecycle("bike"), impact_speed=6)
        for _ in range(59):
            state = step_motorcycle_lifecycle(state, clear=True)
        self.assertEqual((state["phase"], state["elapsed"]), ("fallen", 59))
        self.assertEqual(step_motorcycle_lifecycle(state, clear=True)["phase"], "getting_up")

    def test_reimpact_interrupts_recovery_and_replays(self):
        for case in FIXTURE["reimpacts"]:
            with self.subTest(case=case):
                initial = {**new_motorcycle_lifecycle(FIXTURE["bike_id"]),
                           "phase": case["phase"], "elapsed": case["elapsed"]}
                snapshot = json.loads(json.dumps(initial))
                state = step_motorcycle_lifecycle(initial, **case["input"])
                self.assertEqual(state, step_motorcycle_lifecycle(snapshot, **case["input"]))
                self.assertEqual((state["phase"], state["elapsed"]),
                                 (case["expected_phase"], case["expected_elapsed"]))
                self.assertEqual(state["bike_id"], initial["bike_id"])
                self.assertTrue(state["bike_solid"])
                if state["phase"] == "fallen" and state["elapsed"] == 0:
                    for _ in range(59):
                        state = step_motorcycle_lifecycle(state, clear=True)
                    self.assertEqual((state["phase"], state["elapsed"]), ("fallen", 59))
                    self.assertEqual(step_motorcycle_lifecycle(state, clear=True)["phase"], "getting_up")

    def test_validation_and_no_input_mutation(self):
        state = new_motorcycle_lifecycle("bike")
        for bike_id in ("", "a\0b", None):
            with self.subTest(bike_id=bike_id), self.assertRaises(ValueError):
                new_motorcycle_lifecycle(bike_id)
        for change in ({"bike_solid": False}, {"phase": "unknown"}, {"phase": "getting_up", "elapsed": 90},
                       {"elapsed": True}, {"elapsed": -1}, {"elapsed": math.nan}, {"extra": 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                step_motorcycle_lifecycle({**state, **change})
        for options in ({"impact_speed": -1}, {"impact_speed": math.inf}, {"impact_speed": True},
                        {"impact_speed": "6"}, {"clear": None}, {"paused": 1}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                step_motorcycle_lifecycle(state, **options)
        result = step_motorcycle_lifecycle(state, impact_speed=6)
        self.assertEqual(state["phase"], "riding")
        self.assertEqual(result["phase"], "fallen")


if __name__ == "__main__":
    unittest.main()
