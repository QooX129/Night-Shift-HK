import copy
import json
from pathlib import Path
import unittest

from transport_simulation import SimulationError, TransportSimulation


FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "transport-motorcycle.json").read_text())


class MotorcycleTransportTests(unittest.TestCase):
    def test_unknown_clearance_is_rejected_without_advancing_the_bike(self):
        sim = TransportSimulation([FIXTURE["bike"]])
        before = copy.deepcopy(sim.snapshot())
        with self.assertRaisesRegex(SimulationError, "known motorcycle ids"):
            sim.step_external_actor(FIXTURE["player"], clear_motorcycles={"unknown"})
        self.assertEqual(sim.snapshot(), before)

    def test_contact_clearance_pause_replay_and_second_impact(self):
        sim = TransportSimulation([FIXTURE["bike"], FIXTURE["car"]])
        player = FIXTURE["player"]
        sim.step_external_actor(player)
        bike = sim.actors["bike"]
        self.assertEqual(bike["motorcycle_lifecycle"]["phase"], "fallen")
        self.assertEqual(bike["vx"], 0)
        self.assertTrue(any(event["type"] == "contact" for event in sim.events))
        self.assertEqual(len(sim.actors), 2)

        car = sim.actors["car"]
        car.update(x=bike["x"] - 2.2, y=bike["y"], vx=8, vy=0)
        sim.step_external_actor(player, clear_motorcycles={"bike"})
        self.assertEqual(bike["motorcycle_lifecycle"]["elapsed"], 0)
        self.assertTrue(any(event["type"] == "contact" for event in sim.events))
        self.assertIn("bike", sim.actors)
        car.update(x=30, y=0, vx=0, vy=0)
        position = bike["x"], bike["y"]
        sim.step_external_actor(player, controls={"bike": {"throttle": 1}})
        self.assertEqual((bike["x"], bike["y"]), position)
        self.assertEqual(bike["vx"], 0)
        for _ in range(65):
            sim.step_external_actor(player)
        self.assertEqual((bike["motorcycle_lifecycle"]["phase"], bike["motorcycle_lifecycle"]["elapsed"]), ("fallen", 60))
        car["x"] = bike["x"] + 4
        sim.step_external_actor(player, clear_motorcycles={"bike"})
        self.assertEqual(bike["motorcycle_lifecycle"]["phase"], "fallen")
        car["x"] = 30
        sim.step_external_actor(player, clear_motorcycles={"bike"})
        self.assertEqual(bike["motorcycle_lifecycle"]["phase"], "getting_up")
        for _ in range(30):
            sim.step_external_actor(player, clear_motorcycles={"bike"})
        sim.paused = True
        paused = sim.snapshot()
        sim.step_external_actor(player, clear_motorcycles={"bike"})
        self.assertEqual(sim.snapshot(), paused)
        sim.paused = False
        restored = TransportSimulation.from_snapshot(sim.snapshot())
        for current in (sim, restored):
            current_bike, current_car = current.actors["bike"], current.actors["car"]
            current_car.update(x=current_bike["x"] - 2.2, y=current_bike["y"], vx=8, vy=0)
            current.step_external_actor(player, clear_motorcycles={"bike"})
            self.assertEqual(current_bike["motorcycle_lifecycle"]["phase"], "fallen")
            self.assertEqual(current_bike["motorcycle_lifecycle"]["elapsed"], 0)
        self.assertEqual(sim.snapshot(), restored.snapshot())
        car = sim.actors["car"]
        car.update(x=30, y=0, vx=0, vy=0)
        for _ in range(150):
            sim.step_external_actor(player, clear_motorcycles={"bike"})
        self.assertEqual((bike["motorcycle_lifecycle"]["phase"], bike["motorcycle_lifecycle"]["elapsed"]), ("remounting", 0))
        car["x"] = bike["x"] + 4
        sim.step_external_actor(player, clear_motorcycles={"bike"})
        self.assertEqual(bike["motorcycle_lifecycle"]["elapsed"], 0)
        car.update(x=bike["x"] - 2.2, y=bike["y"], vx=8, vy=0)
        sim.step_external_actor(player, clear_motorcycles={"bike"})
        self.assertEqual((bike["motorcycle_lifecycle"]["phase"], bike["motorcycle_lifecycle"]["elapsed"]), ("fallen", 0))
        car.update(x=30, y=0, vx=0, vy=0)
        for _ in range(210):
            sim.step_external_actor(player, clear_motorcycles={"bike"})
        self.assertEqual(bike["motorcycle_lifecycle"]["phase"], "riding")
        self.assertEqual(bike["id"], "bike")

    def test_subthreshold_contact_does_not_trigger_fall(self):
        sim = TransportSimulation([FIXTURE["bike"], {**FIXTURE["car"], "speed": 5}])
        sim.step_external_actor(FIXTURE["player"])
        self.assertTrue(any(event["type"] == "contact" for event in sim.events))
        self.assertEqual(sim.actors["bike"]["motorcycle_lifecycle"]["phase"], "riding")

    def test_subthreshold_push_blocks_recovery_despite_prior_clearance(self):
        bike = {**FIXTURE["bike"], "motorcycle_lifecycle": {
            "bike_id": "bike", "bike_solid": True, "phase": "fallen", "elapsed": 60,
        }}
        sim = TransportSimulation([bike, {**FIXTURE["car"], "speed": 1}])
        sim.step_external_actor(FIXTURE["player"], clear_motorcycles={"bike"})
        bike = sim.actors["bike"]
        self.assertTrue(any(event["type"] == "contact" for event in sim.events))
        self.assertNotEqual((bike["x"], bike["y"]), (0, 0))
        self.assertEqual((bike["motorcycle_lifecycle"]["phase"], bike["motorcycle_lifecycle"]["elapsed"]), ("fallen", 60))

        sim.actors["car"].update(x=30, y=0, vx=0, vy=0)
        sim.step_external_actor(FIXTURE["player"], clear_motorcycles={"bike"})
        self.assertEqual(bike["motorcycle_lifecycle"]["phase"], "getting_up")

    def test_lane_bike_stays_solid_and_does_not_drive_while_fallen(self):
        bike = {**FIXTURE["bike"], "lane": {"start": [-100, 0], "end": [100, 0], "speed": 5}}
        sim = TransportSimulation([bike])
        player = {**FIXTURE["player"], "x": -2.2, "speed": 8}
        sim.step_external_actor(player)
        actor = sim.actors["bike"]
        self.assertEqual(actor["motorcycle_lifecycle"]["phase"], "fallen")
        self.assertTrue(any(event["type"] == "contact" for event in sim.events))
        position = actor["x"], actor["y"]
        for _ in range(10):
            sim.step_external_actor(FIXTURE["player"])
        self.assertEqual((actor["x"], actor["y"]), position)
        self.assertEqual(actor["vx"], 0)
        self.assertIn("lane", actor)

    def test_invalid_snapshots_and_duplicate_commands(self):
        sim = TransportSimulation([FIXTURE["bike"], FIXTURE["car"]])
        snap = sim.snapshot()
        del snap["actors"][0]["motorcycle_lifecycle"]
        with self.assertRaises(SimulationError):
            TransportSimulation.from_snapshot(snap)
        bad = copy.deepcopy(FIXTURE["bike"])
        bad["motorcycle_lifecycle"] = {"bike_id": "wrong", "bike_solid": True, "phase": "fallen", "elapsed": 0}
        with self.assertRaises(SimulationError):
            TransportSimulation([bad])
        result = sim.execute({"seq": 1, "ticks": [{}]})
        self.assertEqual(result["actors"][0]["motorcycle_lifecycle"]["phase"], "fallen")
        self.assertEqual(result, sim.execute({"seq": 1, "ticks": [{}]}))


if __name__ == "__main__":
    unittest.main()
