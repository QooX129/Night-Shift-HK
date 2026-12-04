import copy
import json
import math
from pathlib import Path
import unittest

from transport_simulation import (
    ADMISSION_MARGIN,
    ADMISSION_VISIBILITY,
    MAX_PLAYER_CORRECTION,
    SimulationError,
    TRAFFIC_ARCHETYPE_DIMENSIONS,
    TransportSimulation,
    birth_clearance_blocked,
)


def vehicle(
    actor_id: str,
    x: float,
    y: float,
    heading: float = 0,
    speed: float = 0,
    length: float = 4.8,
    width: float = 1.8,
    mass: float = 1200,
) -> dict:
    return {
        "id": actor_id,
        "kind": "car",
        "x": x,
        "y": y,
        "heading": heading,
        "speed": speed,
        "length": length,
        "width": width,
        "mass": mass,
    }


class TransportSimulationTests(unittest.TestCase):
    def test_disjoint_straight_and_curved_roads_move_and_replay(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-real-curve.json").read_text())
        curved = copy.deepcopy(fixture["actor"])
        lane = curved["lane"]
        curved.update(x=lane["start"][0], y=lane["start"][1],
                      heading=lane["curve"]["headings"][0], speed=0, curve_progress=0)
        straight = vehicle("straight", 1002, 1000, length=2.61, width=1.35)
        straight["lane"] = {
            "start": [1000, 1000], "end": [1100, 1000], "speed": 5,
            "road": {"edge_id": "separate", "way": 999, "width": 3, "offset": 1.5, "estimated": True},
        }
        simulation = TransportSimulation([curved, straight])
        replay = TransportSimulation.from_snapshot(simulation.snapshot())
        for _ in range(101):
            simulation.step_external_actor(fixture["player"])
            replay.step_external_actor(fixture["player"])
            self.assertEqual(simulation.snapshot(), replay.snapshot())
            self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in simulation.events))
        self.assertGreater(simulation.actors["straight"]["x"], straight["x"])
        for key in ("x", "y", "heading", "curve_progress"):
            self.assertAlmostEqual(simulation.actors[curved["id"]][key], fixture["after_100_ticks"][key], delta=1e-8)
        for existing, birth in ((curved, straight), (straight, curved)):
            pending = TransportSimulation([existing])
            pending.schedule_external_birth({key: birth[key] for key in ("id", "kind", "length", "width", "mass", "lane")})
            pending.step_external_actor(fixture["player"])
            self.assertEqual(pending.events[0]["outcome"], "admitted")

        unsafe = copy.deepcopy(straight)
        unsafe["lane"]["start"] = [150, -870]
        unsafe["lane"]["end"] = [200, -870]
        unsafe.update(x=152, y=-870)
        with self.assertRaisesRegex(SimulationError, "not independently disjoint"):
            TransportSimulation([curved, unsafe])
        off_lane = copy.deepcopy(straight)
        off_lane.update(x=170, y=-870)
        with self.assertRaisesRegex(SimulationError, "not independently disjoint"):
            TransportSimulation([curved, off_lane])
        unbounded = copy.deepcopy(straight)
        del unbounded["lane"]["road"]
        with self.assertRaisesRegex(SimulationError, "not independently disjoint"):
            TransportSimulation([curved, unbounded])

    def test_birth_clearance_bound_only_rejects_provably_unsafe_positions(self):
        candidate = vehicle("candidate", 0, 0)
        player = vehicle("__player__", 0, 0)
        clearance = math.hypot(candidate["length"], candidate["width"]) + ADMISSION_MARGIN + ADMISSION_VISIBILITY
        player["x"] = clearance - 1
        self.assertTrue(birth_clearance_blocked(candidate, [player], player["id"]))
        self.assertFalse(birth_clearance_blocked(candidate, [player], player["id"], 2))
        player["x"] = clearance - 2
        self.assertTrue(birth_clearance_blocked(candidate, [player], player["id"], 2))

    def test_player_road_observation_is_tick_bound_and_deck_unknown(self):
        simulation = TransportSimulation()
        player = vehicle("__player__", 10, 10)
        simulation.step_external_actor({**player, "road_edge": "lower"})
        first = simulation.snapshot()
        self.assertEqual(first["player_road"], {"tick": 1, "edge_id": "lower", "deck": None})
        replay = TransportSimulation.from_snapshot(first)
        version_14 = copy.deepcopy(first)
        version_14["version"] = 14
        self.assertEqual(TransportSimulation.from_snapshot(version_14).snapshot()["player_road"],
                         first["player_road"])
        version_15 = copy.deepcopy(first)
        version_15["version"] = 15
        self.assertEqual(TransportSimulation.from_snapshot(version_15).snapshot()["player_road"],
                         first["player_road"])
        version_16 = copy.deepcopy(first)
        version_16["version"] = 16
        self.assertEqual(TransportSimulation.from_snapshot(version_16).snapshot()["player_road"],
                         first["player_road"])
        version_17 = copy.deepcopy(first)
        version_17["version"] = 17
        self.assertEqual(TransportSimulation.from_snapshot(version_17).snapshot()["player_road"],
                         first["player_road"])
        version_18 = copy.deepcopy(first)
        version_18["version"] = 18
        self.assertEqual(TransportSimulation.from_snapshot(version_18).snapshot()["player_road"],
                         first["player_road"])
        version_19 = copy.deepcopy(first)
        version_19["version"] = 19
        self.assertEqual(TransportSimulation.from_snapshot(version_19).snapshot()["player_road"],
                         first["player_road"])
        version_20 = copy.deepcopy(first)
        version_20["version"] = 20
        self.assertEqual(TransportSimulation.from_snapshot(version_20).snapshot()["player_road"],
                         first["player_road"])
        for timeline in (simulation, replay):
            timeline.step_external_actor({**player, "road_edge": "upper"})
        self.assertEqual(simulation.snapshot(), replay.snapshot())
        self.assertEqual(simulation.snapshot()["player_road"],
                         {"tick": 2, "edge_id": "upper", "deck": None})
        paused = simulation.execute({"seq": 1, "paused": True, "ticks": [{}]})
        simulation.step_external_actor({**player, "road_edge": "lower"})
        self.assertEqual(simulation.snapshot()["player_road"], paused["player_road"])
        self.assertEqual(simulation.execute({"seq": 1, "paused": True, "ticks": [{}]}), paused)
        simulation.execute({"seq": 2, "paused": False, "ticks": [{}]})
        self.assertNotIn("player_road", simulation.snapshot())
        simulation.step_external_actor(player)
        self.assertEqual(simulation.snapshot()["player_road"]["edge_id"], None)
        invalid = simulation.snapshot()
        invalid["player_road"]["deck"] = "ground"
        with self.assertRaisesRegex(SimulationError, "Invalid player road"):
            TransportSimulation.from_snapshot(invalid)
        before = simulation.snapshot()
        with self.assertRaisesRegex(SimulationError, "Invalid external player road"):
            simulation.step_external_actor({**player, "road_edge": ""})
        self.assertEqual(simulation.snapshot(), before)
        legacy = {key: value for key, value in first.items() if key != "player_road"}
        legacy["version"] = 13
        self.assertNotIn("player_road", TransportSimulation.from_snapshot(legacy).snapshot())

    def test_curve_reservation_requires_full_body_clearance_and_observer(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-rotation-sweep.json").read_text())
        actor = copy.deepcopy(fixture["actor"])
        actor.update(x=95, y=0, heading=math.pi / 2, curve_progress=1,
                     reserved=True, reservation_observer="__player__")
        actor["lane"]["curve"]["seam"] = .98
        simulation = TransportSimulation([actor])
        for _ in range(120):
            simulation.step_external_actor(fixture["player"])
        self.assertTrue(simulation.actors["turning"]["reserved"])
        snapshot = simulation.snapshot()
        simulation = TransportSimulation.from_snapshot(snapshot)
        legacy = {**snapshot, "version": 12}
        legacy.pop("player_road")
        restored = TransportSimulation.from_snapshot(legacy).snapshot()
        self.assertEqual(restored, {key: value for key, value in snapshot.items() if key != "player_road"})
        unsafe_legacy = copy.deepcopy(legacy)
        unsafe_legacy["actors"][0].pop("reserved")
        unsafe_legacy["actors"][0].pop("reservation_observer")
        with self.assertRaisesRegex(SimulationError, "Invalid curve actor pose"):
            TransportSimulation.from_snapshot(unsafe_legacy)
        paused = simulation.execute({"seq": 1, "paused": True, "ticks": [{}]})
        self.assertEqual(simulation.execute({"seq": 1, "paused": True, "ticks": [{}]}), paused)
        self.assertTrue(paused["actors"][0]["reserved"])
        unreserved = copy.deepcopy(actor)
        unreserved.pop("reserved")
        unreserved.pop("reservation_observer")
        with self.assertRaisesRegex(SimulationError, "Invalid curve actor pose"):
            TransportSimulation([unreserved])

        actor["lane"]["curve"]["seam"] = .5
        clear = TransportSimulation([actor])
        clear.execute({"seq": 1, "ticks": [{}]})
        self.assertTrue(clear.actors["turning"]["reserved"])
        clear.step_external_actor(fixture["player"], closed_ways={2})
        self.assertTrue(clear.actors["turning"]["reserved"])
        clear.step_external_actor(fixture["player"])
        self.assertNotIn("reserved", clear.actors["turning"])

    def test_curve_queue_advances_safely_toward_a_stopped_leader(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-real-curve.json").read_text())
        lane = fixture["actor"]["lane"]
        rear = {**fixture["actor"], "id": "rear", "x": lane["start"][0], "y": lane["start"][1],
                "heading": lane["curve"]["headings"][0], "speed": 0, "curve_progress": 0}
        front = {**fixture["actor"], "id": "front", "x": lane["end"][0], "y": lane["end"][1],
                 "heading": lane["curve"]["headings"][1], "speed": 0, "curve_progress": 1}
        simulation = TransportSimulation([rear, front])
        replay = TransportSimulation.from_snapshot(simulation.snapshot())
        minimum_gap = math.hypot(rear["length"], rear["width"]) + 45 / 60
        for tick in range(1600):
            simulation.step_external_actor(fixture["player"])
            replay.step_external_actor(fixture["player"])
            self.assertEqual(simulation.snapshot(), replay.snapshot())
            self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in simulation.events))
            self.assertGreaterEqual(math.dist(
                (simulation.actors["rear"]["x"], simulation.actors["rear"]["y"]),
                (simulation.actors["front"]["x"], simulation.actors["front"]["y"]),
            ), minimum_gap - 1e-8)
            if tick in (599, 1599):
                expected = fixture[f"queue_after_{tick + 1}_ticks"]
                for key, value in expected.items():
                    self.assertAlmostEqual(simulation.actors["rear"][key], value, delta=1e-8)
        self.assertGreater(simulation.actors["rear"]["curve_progress"], .8)
        self.assertEqual(simulation.actors["front"]["curve_progress"], 1)
        self.assertTrue(simulation.actors["rear"]["reserved"])
        self.assertEqual(math.hypot(simulation.actors["rear"]["vx"], simulation.actors["rear"]["vy"]), 0)

    def test_reserved_curve_leader_moves_while_follower_waits(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-real-curve.json").read_text())
        lane = fixture["actor"]["lane"]
        curve = lane["curve"]
        progress = .4
        point = [(1 - progress)**2 * lane["start"][i] + 2 * progress * (1 - progress) * curve["control"][i]
                 + progress**2 * lane["end"][i] for i in range(2)]
        rear = {**fixture["actor"], "id": "rear", "x": lane["start"][0], "y": lane["start"][1],
                "heading": curve["headings"][0], "speed": 0, "curve_progress": 0}
        front = {**fixture["actor"], "id": "front", "x": point[0], "y": point[1],
                 "heading": curve["headings"][0] + progress * (curve["headings"][1] - curve["headings"][0]),
                 "speed": 0, "curve_progress": progress, "reserved": True, "reservation_observer": "__player__"}
        simulation = TransportSimulation([rear, front])
        for _ in range(60):
            simulation.step_external_actor(fixture["player"])
            self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in simulation.events))
        self.assertGreater(simulation.actors["front"]["curve_progress"], progress)
        self.assertEqual(simulation.actors["rear"]["curve_progress"], 0)
        self.assertNotIn("reserved", simulation.actors["rear"])

    def test_mixed_size_curve_queue_and_exclusive_reservation(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-connected-queue.json").read_text())
        front, rear = fixture["mixed_front"], fixture["actors"][1]
        simulation = TransportSimulation([front, rear])
        replay = TransportSimulation.from_snapshot(simulation.snapshot())
        minimum_gap = (math.hypot(front["length"], front["width"])
                       + math.hypot(rear["length"], rear["width"])) / 2 + 45 / 60
        for _ in range(600):
            simulation.step_external_actor(fixture["player"])
            replay.step_external_actor(fixture["player"])
            self.assertEqual(simulation.snapshot(), replay.snapshot())
            self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in simulation.events))
            a, b = simulation.actors["front"], simulation.actors["rear"]
            self.assertGreaterEqual(math.dist((a["x"], a["y"]), (b["x"], b["y"])), minimum_gap - 1e-8)
        for key, value in fixture["mixed_after_600_ticks"].items():
            self.assertAlmostEqual(simulation.actors["rear"][key], value, delta=1e-8)
        self.assertTrue(simulation.actors["rear"]["reserved"])

        lane = front["lane"]
        curve = lane["curve"]
        progress = .4
        point = [(1 - progress)**2 * lane["start"][i] + 2 * progress * (1 - progress) * curve["control"][i]
                 + progress**2 * lane["end"][i] for i in range(2)]
        moving = {**front, "x": point[0], "y": point[1],
                  "heading": curve["headings"][0] + progress * (curve["headings"][1] - curve["headings"][0]),
                  "curve_progress": progress, "reserved": True, "reservation_observer": "__player__"}
        simulation = TransportSimulation([moving, rear])
        for _ in range(60):
            simulation.step_external_actor(fixture["player"])
            self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in simulation.events))
        self.assertGreater(simulation.actors["front"]["curve_progress"], progress)
        self.assertEqual(simulation.actors["rear"]["curve_progress"], 0)
        self.assertNotIn("reserved", simulation.actors["rear"])

        with self.assertRaisesRegex(SimulationError, "reservation already held"):
            TransportSimulation([{**front, "reserved": True, "reservation_observer": "__player__"},
                                 {**rear, "reserved": True, "reservation_observer": "__player__"}])
        mismatch = copy.deepcopy(front)
        mismatch["lane"]["curve"]["corridors"][0]["start"][0] += .000001
        with self.assertRaisesRegex(SimulationError, "not independently disjoint"):
            TransportSimulation([mismatch, rear])

    def test_connected_curves_keep_follower_separated_and_reject_mismatches(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-connected-queue.json").read_text())
        simulation = TransportSimulation(fixture["actors"])
        replay = TransportSimulation.from_snapshot(simulation.snapshot())
        minimum_gap = math.hypot(2.61, 1.35) + 45 / 60
        for _ in range(600):
            simulation.step_external_actor(fixture["player"])
            replay.step_external_actor(fixture["player"])
            self.assertEqual(simulation.snapshot(), replay.snapshot())
            self.assertFalse(any(event["type"] in {"contact", "blocked"} for event in simulation.events))
            front, rear = simulation.actors["front"], simulation.actors["rear"]
            self.assertGreaterEqual(math.dist((front["x"], front["y"]), (rear["x"], rear["y"])),
                                    minimum_gap - 1e-8)
        for actor_id, expected in fixture["after_600_ticks"].items():
            for key, value in expected.items():
                self.assertAlmostEqual(simulation.actors[actor_id][key], value, delta=1e-8)

        for mismatch in ("way", "corridor", "offset"):
            actors = copy.deepcopy(fixture["actors"])
            lane = actors[0]["lane"]
            if mismatch == "way":
                lane["road"]["way"] += 1
            elif mismatch == "corridor":
                lane["curve"]["corridors"][0]["start"][0] += .000001
            else:
                lane["road"]["offset"] += .01
            with self.subTest(mismatch=mismatch), self.assertRaisesRegex(SimulationError, "not independently disjoint"):
                TransportSimulation(actors)

    def test_disjoint_curve_births_reserve_independently_and_reject_conflicts(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-rotation-sweep.json").read_text())
        first = fixture["actor"]
        second = copy.deepcopy(first)
        second["id"] = "other"
        second["y"] += 500
        lane = second["lane"]
        for point in (lane["start"], lane["end"], lane["curve"]["control"],
                      *(point for corridor in lane["curve"]["corridors"] for point in (corridor["start"], corridor["end"]))):
            point[1] += 500
        lane["road"].update(edge_id="other-in", way=3)
        lane["transition"].update(edge_id="other-out", way=4)
        player = {**fixture["player"], "y": -500}
        birth = lambda actor: {key: value for key, value in actor.items() if key not in {"x", "y", "heading", "speed"}}
        simulation = TransportSimulation()
        simulation.schedule_external_birth(birth(first))
        simulation.step_external_actor(player)
        simulation.schedule_external_birth(birth(second))
        pending = simulation.snapshot()
        self.assertEqual(pending["pending_birth"]["tick"], pending["tick"] + 1)
        closed = TransportSimulation.from_snapshot(pending)
        closed.step_external_actor(player, closed_ways={4})
        self.assertEqual(closed.events[0]["outcome"], "closure")
        self.assertEqual(list(closed.actors), ["turning"])
        unsafe = TransportSimulation.from_snapshot(pending)
        unsafe.step_external_actor({**player, "x": second["x"], "y": second["y"]})
        self.assertEqual(unsafe.events[0]["outcome"], "safety")
        self.assertEqual(list(unsafe.actors), ["turning"])
        simulation = TransportSimulation.from_snapshot(pending)
        simulation.step_external_actor(player)
        self.assertEqual(simulation.events[0]["outcome"], "admitted")
        for _ in range(98):
            simulation.step_external_actor(player)
        bodies = {body["id"]: body for body in simulation.snapshot()["actors"]}
        self.assertTrue(all(body["reserved"] for body in bodies.values()))
        for key, value in fixture["after_100_ticks"].items():
            self.assertAlmostEqual(bodies["turning"][key], value, places=8)
        for key, value in fixture["second_after_99_ticks"].items():
            self.assertAlmostEqual(bodies["other"][key], value, places=8)
        replay = TransportSimulation.from_snapshot(simulation.snapshot())
        simulation.step_external_actor(player, closed_ways={2})
        replay.step_external_actor(player, closed_ways={2})
        self.assertEqual(simulation.snapshot(), replay.snapshot())
        self.assertEqual(simulation.actors["turning"]["curve_progress"], bodies["turning"]["curve_progress"])
        self.assertGreater(simulation.actors["other"]["curve_progress"], bodies["other"]["curve_progress"])
        command = {"seq": 1, "paused": True, "ticks": [{}]}
        paused = simulation.execute(command)
        self.assertEqual(simulation.execute(command), paused)
        self.assertEqual(paused["actors"], simulation.snapshot()["actors"])
        collision = TransportSimulation.from_snapshot(replay.snapshot())
        target = collision.actors["other"]
        collision.step_external_actor({**player, "x": target["x"], "y": target["y"]})
        self.assertTrue(collision.actors["other"]["blocked"])
        self.assertEqual(len(collision.actors), 2)

        conflict = copy.deepcopy(first)
        conflict["id"] = "conflict"
        conflict["lane"]["road"]["edge_id"] = "conflict-in"
        conflict["lane"]["transition"]["edge_id"] = "conflict-out"
        for point in (conflict["lane"]["start"], conflict["lane"]["end"], conflict["lane"]["curve"]["control"],
                      *(point for corridor in conflict["lane"]["curve"]["corridors"]
                        for point in (corridor["start"], corridor["end"]))):
            point[1] += 1
        conflict["y"] += 1
        with self.assertRaisesRegex(SimulationError, "not independently disjoint"):
            TransportSimulation([first, conflict])
        conflict = copy.deepcopy(second)
        conflict["lane"]["road"]["edge_id"] = first["lane"]["road"]["edge_id"]
        with self.assertRaisesRegex(SimulationError, "not independently disjoint"):
            TransportSimulation([first, conflict])

    def test_curved_sweep_gate_reservation_closure_contact_and_replay(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-rotation-sweep.json").read_text())
        actor, player = fixture["actor"], fixture["player"]
        simulation = TransportSimulation([actor])
        for _ in range(100):
            simulation.step_external_actor(player)
        first = simulation.snapshot()
        body = first["actors"][0]
        for key, expected in fixture["after_100_ticks"].items():
            self.assertAlmostEqual(body[key], expected, places=8)
        self.assertTrue(body["reserved"])
        self.assertEqual(body["reservation_observer"], "__player__")
        restored = TransportSimulation.from_snapshot(first)
        blind = TransportSimulation.from_snapshot(first)
        blind.execute({"seq": 1, "ticks": [{}]})
        self.assertEqual(blind.snapshot()["actors"][0]["curve_progress"], body["curve_progress"])
        self.assertTrue(blind.snapshot()["actors"][0]["reserved"])
        simulation.step_external_actor(player, closed_ways={2})
        restored.step_external_actor(player, closed_ways={2})
        self.assertEqual(simulation.snapshot(), restored.snapshot())
        self.assertEqual(simulation.snapshot()["actors"][0]["curve_progress"], body["curve_progress"])
        simulation.step_external_actor({**player, "x": 80})
        self.assertEqual(simulation.snapshot()["actors"][0]["curve_progress"], body["curve_progress"])
        paused = simulation.execute({"seq": 1, "paused": True, "ticks": [{}]})
        self.assertEqual(simulation.execute({"seq": 1, "paused": True, "ticks": [{}]}), paused)
        self.assertEqual(paused["actors"][0]["curve_progress"], body["curve_progress"])
        simulation.paused = False
        simulation.step_external_actor(player)
        self.assertGreater(simulation.snapshot()["actors"][0]["curve_progress"], body["curve_progress"])
        for _ in range(1500):
            simulation.step_external_actor(player)
        finished = simulation.snapshot()["actors"][0]
        self.assertEqual(finished["curve_progress"], 1)
        self.assertNotIn("reserved", finished)
        self.assertEqual((finished["x"], finished["y"], finished["heading"]), (95, 0, math.pi / 2))
        self.assertEqual(TransportSimulation.from_snapshot(simulation.snapshot()).snapshot(), simulation.snapshot())

        contact = TransportSimulation.from_snapshot(first)
        contact.step_external_actor({**player, "x": body["x"], "y": body["y"]})
        stopped = contact.snapshot()["actors"][0]
        self.assertTrue(stopped["blocked"])
        self.assertEqual(stopped["curve_progress"], body["curve_progress"])
        self.assertEqual((stopped["x"], stopped["y"], stopped["heading"]),
                         (body["x"], body["y"], body["heading"]))
        self.assertTrue(stopped["reserved"])
        self.assertEqual(TransportSimulation.from_snapshot(contact.snapshot()).snapshot(), contact.snapshot())

        invalid = copy.deepcopy(actor)
        invalid["lane"]["road"]["width"] = 5
        for corridor in invalid["lane"]["curve"]["corridors"]:
            corridor["width"] = 5
        with self.assertRaisesRegex(SimulationError, "swept envelope"):
            TransportSimulation([invalid])
        invalid = copy.deepcopy(actor)
        invalid["lane"]["curve"]["control"][1] = 4
        with self.assertRaisesRegex(SimulationError, "swept envelope"):
            TransportSimulation([invalid])
        invalid = copy.deepcopy(actor)
        invalid["lane"]["curve"]["corridors"][1]["start"][0] += 10
        with self.assertRaisesRegex(SimulationError, "swept envelope"):
            TransportSimulation([invalid])
        invalid = copy.deepcopy(first)
        invalid["actors"][0].pop("reserved")
        invalid["actors"][0].pop("reservation_observer")
        with self.assertRaisesRegex(SimulationError, "curve actor pose"):
            TransportSimulation.from_snapshot(invalid)
        birth = {key: value for key, value in actor.items() if key not in {"x", "y", "heading", "speed"}}
        suppressed = TransportSimulation()
        suppressed.schedule_external_birth(birth)
        suppressed = TransportSimulation.from_snapshot(suppressed.snapshot())
        suppressed.step_external_actor(player, closed_ways={2})
        self.assertEqual(suppressed.events[0]["outcome"], "closure")
        self.assertEqual(suppressed.snapshot()["actors"], [])

    def test_rectangular_sweep_accepts_scaled_vehicles_on_narrow_real_curve(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-real-curve.json").read_text())
        for kind in ("sedan", "bus", "green_minibus", "red_minibus", "van"):
            with self.subTest(kind=kind):
                actor = copy.deepcopy(fixture["actor"])
                actor.update(kind=kind, **{key: TRAFFIC_ARCHETYPE_DIMENSIONS[kind][key]
                                          for key in ("length", "width")})
                self.assertGreater(math.hypot(actor["length"], actor["width"]), actor["lane"]["road"]["width"])
                simulation = TransportSimulation()
                simulation.schedule_external_birth(actor)
                simulation.step_external_actor(fixture["player"])
                self.assertEqual(simulation.events[0]["outcome"], "admitted")
                for _ in range(100):
                    simulation.step_external_actor(fixture["player"])
                checkpoint = simulation.snapshot()
                for key, expected in fixture["after_100_ticks"].items():
                    self.assertAlmostEqual(checkpoint["actors"][0][key], expected, places=8)
                self.assertEqual(TransportSimulation.from_snapshot(checkpoint).snapshot(), checkpoint)
                for _ in range(1400):
                    simulation.step_external_actor(fixture["player"])
                self.assertEqual(simulation.snapshot()["actors"][0]["curve_progress"], 1)

                actor["lane"]["curve"]["headings"][1] = actor["lane"]["curve"]["headings"][0] + math.pi
                with self.assertRaisesRegex(SimulationError, "swept envelope"):
                    TransportSimulation().schedule_external_birth(actor)

    def test_real_van_bend_crosses_without_losing_speed(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-real-van-bend.json").read_text())
        simulation = TransportSimulation()
        simulation.schedule_external_birth(fixture["actor"])
        simulation.step_external_actor(fixture["player"])
        self.assertEqual(simulation.events[0]["outcome"], "admitted")
        for tick in range(1, 301):
            simulation.step_external_actor(fixture["player"])
            body = simulation.snapshot()["actors"][0]
            self.assertLessEqual(body["speed"], fixture["actor"]["lane"]["speed"] + 1e-8)
            if tick in (100, 200):
                for key, expected in fixture[f"after_{tick}_ticks"].items():
                    self.assertAlmostEqual(body[key], expected, places=8)
                self.assertEqual(TransportSimulation.from_snapshot(simulation.snapshot()).snapshot(),
                                 simulation.snapshot())
                closed = TransportSimulation.from_snapshot(simulation.snapshot())
                closed.step_external_actor(fixture["player"], closed_ways={fixture["actor"]["lane"]["transition"]["way"]})
                self.assertEqual(closed.snapshot()["actors"][0]["curve_progress"], body["curve_progress"])
        body = simulation.snapshot()["actors"][0]
        self.assertEqual(body["curve_progress"], 1)
        self.assertNotIn("reserved", body)

    def test_real_graph_curve_birth_and_checkpoint(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-real-curve.json").read_text())
        simulation = TransportSimulation()
        simulation.schedule_external_birth(fixture["actor"])
        simulation.step_external_actor(fixture["player"])
        self.assertEqual(simulation.events[0]["outcome"], "admitted")
        for _ in range(100):
            simulation.step_external_actor(fixture["player"])
        body = simulation.snapshot()["actors"][0]
        for key, expected in fixture["after_100_ticks"].items():
            self.assertAlmostEqual(body[key], expected, places=8)
        self.assertTrue(body["reserved"])
        self.assertEqual(TransportSimulation.from_snapshot(simulation.snapshot()).snapshot(), simulation.snapshot())
        closed_at_seam = False
        for _ in range(600):
            simulation.step_external_actor(fixture["player"])
            body = simulation.snapshot()["actors"][0]
            if not closed_at_seam and body["curve_progress"] >= body["lane"]["curve"]["seam"]:
                branch = TransportSimulation.from_snapshot(simulation.snapshot())
                branch.step_external_actor(fixture["player"], closed_ways={body["lane"]["transition"]["way"]})
                self.assertEqual(branch.snapshot()["actors"][0]["curve_progress"], body["curve_progress"])
                self.assertTrue(branch.snapshot()["actors"][0]["reserved"])
                closed_at_seam = True
        self.assertTrue(closed_at_seam)
        body = simulation.snapshot()["actors"][0]
        for key, expected in fixture["after_700_ticks"].items():
            self.assertAlmostEqual(body[key], expected, places=8)
        self.assertGreater(body["curve_progress"], body["lane"]["curve"]["seam"])
        self.assertTrue(body["reserved"])
        for _ in range(800):
            simulation.step_external_actor(fixture["player"])
        body = simulation.snapshot()["actors"][0]
        self.assertEqual(body["curve_progress"], 1)
        self.assertNotIn("reserved", body)

    def test_rotation_endpoints_can_fit_while_swept_body_escapes(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-rotation-blocker.json").read_text())
        length, width = fixture["vehicle"]["length"], fixture["vehicle"]["width"]
        span = lambda heading: length * abs(math.sin(heading)) + width * abs(math.cos(heading))
        self.assertLessEqual(span(fixture["start_heading"]), fixture["corridor_width"])
        self.assertLessEqual(span(fixture["end_heading"]), fixture["corridor_width"])
        self.assertGreater(span(math.atan2(length, width)), fixture["corridor_width"])
        source = vehicle("turning", 5, 0, length=length, width=width)
        source["lane"] = {"start": [0, 0], "end": [100, 0], "speed": 5,
                          "curve": {"start_heading": fixture["start_heading"],
                                    "end_heading": fixture["end_heading"]}}
        with self.assertRaisesRegex(SimulationError, "Unsupported lane geometry"):
            TransportSimulation([source])

    def test_incoming_corridor_bounds_contact_pause_replay_and_infeasible_overlap(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-bend-contact.json").read_text())
        actor = copy.deepcopy(fixture["actor"])
        actor["lane"]["corridor"] = fixture["incoming_corridor"]
        player = fixture["player"]
        extent = (actor["length"] * abs(math.sin(actor["heading"]))
                  + actor["width"] * abs(math.cos(actor["heading"]))) / 2
        simulation = TransportSimulation([actor])
        simulation.step_external_actor(player, closed_ways={2})
        vehicle = simulation.snapshot()["actors"][0]
        self.assertAlmostEqual(vehicle["x"], fixture["expected"]["bounded_x"])
        self.assertAlmostEqual(vehicle["y"], fixture["expected"]["bounded_y"])
        self.assertLessEqual(vehicle["y"] + extent, fixture["incoming_bounds"]["half_width"])
        self.assertEqual(vehicle["heading"], actor["heading"])
        self.assertNotIn("reserved", vehicle)
        self.assertIn({"type": "contact", "actors": ["__player__", "road-1"]}, simulation.events)
        before = simulation.snapshot()
        paused = simulation.execute({"seq": 1, "paused": True, "ticks": [{}]})
        self.assertEqual(simulation.execute({"seq": 1, "paused": True, "ticks": [{}]}), paused)
        self.assertEqual(paused["actors"], before["actors"])
        restored = TransportSimulation.from_snapshot(paused)
        simulation.paused = restored.paused = False
        for i in range(300):
            closed = {2} if i < 150 else set()
            simulation.step_external_actor({**player, "x": -100}, closed_ways=closed)
            restored.step_external_actor({**player, "x": -100}, closed_ways=closed)
            body = simulation.snapshot()["actors"][0]
            self.assertLessEqual(abs(body["y"]) + extent, fixture["incoming_bounds"]["half_width"])
            self.assertEqual(body["heading"], actor["heading"])
            self.assertNotIn("reserved", body)
        self.assertEqual(simulation.snapshot(), restored.snapshot())
        self.assertEqual(body["speed"], 0)
        infeasible = TransportSimulation([actor])
        infeasible.step_external_actor({**player, "x": actor["x"], "y": actor["y"], "speed": 0}, closed_ways={2})
        body = infeasible.snapshot()["actors"][0]
        self.assertTrue(body["blocked"])
        self.assertLessEqual(abs(body["y"]) + extent, fixture["incoming_bounds"]["half_width"])
        self.assertIn({"type": "blocked", "actors": ["__player__", "road-1"],
                       "reason": "unresolved_contact"}, infeasible.events)
        for corridor in ({"start": [0, 0], "end": [0, 0], "width": 3},
                         {"start": [-10, 0], "end": [20, 0], "width": 1},
                         {"start": [-1e308, 0], "end": [1e308, 0], "width": 3}):
            invalid = copy.deepcopy(actor)
            invalid["lane"]["corridor"] = corridor
            with self.assertRaises(SimulationError):
                TransportSimulation([invalid])
        invalid = copy.deepcopy(actor)
        invalid["reserved"] = True
        with self.assertRaises(SimulationError):
            TransportSimulation([invalid])

    def test_rotated_corridor_contact_remains_replayable(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-bend-contact.json").read_text())
        actor, player = copy.deepcopy(fixture["actor"]), copy.deepcopy(fixture["player"])
        actor["lane"]["corridor"] = fixture["incoming_corridor"]
        angle = math.pi / 180
        cosine, sine = math.cos(angle), math.sin(angle)

        def rotate(point):
            return [point[0] * cosine - point[1] * sine, point[0] * sine + point[1] * cosine]

        for body in (actor, player):
            body["x"], body["y"] = rotate([body["x"], body["y"]])
            body["heading"] += angle
        for geometry in (actor["lane"], actor["lane"]["corridor"]):
            for key in ("start", "end"):
                geometry[key] = rotate(geometry[key])
        simulation = TransportSimulation([actor])
        simulation.step_external_actor(player, closed_ways={2})
        restored = TransportSimulation.from_snapshot(simulation.snapshot())
        self.assertEqual(restored.snapshot(), simulation.snapshot())
        side = -simulation.actors["road-1"]["x"] * sine + simulation.actors["road-1"]["y"] * cosine
        extent = (actor["length"] * math.sin(math.pi / 12) + actor["width"] * math.cos(math.pi / 12)) / 2
        self.assertLessEqual(side + extent, fixture["incoming_bounds"]["half_width"])

    def test_naive_bend_chord_contact_escapes_incoming_lane(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-bend-contact.json").read_text())
        actor, player, bounds = fixture["actor"], fixture["player"], fixture["incoming_bounds"]

        def extent(body):
            return ((body["length"] * abs(math.sin(body["heading"]))
                     + body["width"] * abs(math.cos(body["heading"]))) / 2)

        for body in (actor, player):
            x_extent = (body["length"] * abs(math.cos(body["heading"]))
                        + body["width"] * abs(math.sin(body["heading"]))) / 2
            self.assertGreaterEqual(body["x"] - x_extent, bounds["left"])
            self.assertLessEqual(body["x"] + x_extent, bounds["right"])
            self.assertLessEqual(abs(body["y"]) + extent(body), bounds["half_width"])
        simulation = TransportSimulation([actor])
        simulation.step_external_actor(player, closed_ways={2})
        vehicle = simulation.snapshot()["actors"][0]
        self.assertIn({"type": "contact", "actors": ["__player__", "road-1"]}, simulation.events)
        self.assertNotIn("blocked", vehicle)
        self.assertAlmostEqual(actor["y"] + extent(actor), fixture["expected"]["before_outer"])
        self.assertAlmostEqual(vehicle["x"], fixture["expected"]["actor_x"])
        self.assertAlmostEqual(vehicle["y"], fixture["expected"]["actor_y"])
        self.assertAlmostEqual(vehicle["y"] + extent(vehicle), fixture["expected"]["after_outer"])
        self.assertGreater(vehicle["y"] + extent(vehicle), bounds["half_width"])
        restored = TransportSimulation.from_snapshot(simulation.snapshot())
        restored.paused = True
        restored.step_external_actor(player, closed_ways={2})
        self.assertEqual(restored.snapshot()["actors"], simulation.snapshot()["actors"])
        restored.paused = False
        simulation.step_external_actor(player, closed_ways={2})
        restored.step_external_actor(player, closed_ways={2})
        self.assertEqual(restored.snapshot(), simulation.snapshot())
        unsupported = copy.deepcopy(actor)
        unsupported["lane"]["transition"]["curve"] = [[20, 0]]
        with self.assertRaises(SimulationError):
            TransportSimulation([unsupported])
        unsupported = copy.deepcopy(actor)
        unsupported["lane"]["curve"] = {"control": [20, 0], "end": actor["lane"]["end"]}
        with self.assertRaisesRegex(SimulationError, "Unsupported lane geometry"):
            TransportSimulation([unsupported])
        with self.assertRaisesRegex(SimulationError, "Unsupported lane geometry"):
            TransportSimulation().schedule_external_birth(
                {key: value for key, value in unsupported.items() if key not in {"x", "y", "heading", "speed"}})

    def test_transition_reservation_receiver_and_replay(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-transition.json").read_text())
        actor, player, expected = fixture["actor"], fixture["player"], fixture["expected"]
        simulation = TransportSimulation([actor])
        simulation.step_external_actor(player)
        first = simulation.snapshot()
        self.assertTrue(first["actors"][0]["reserved"])
        self.assertEqual(first["actors"][0]["reservation_observer"], "__player__")
        self.assertAlmostEqual(first["actors"][0]["x"], expected["reservation_x_after_tick"])
        without_player = TransportSimulation.from_snapshot(first)
        without_player.execute({"seq": 1, "ticks": [{}]})
        self.assertEqual(without_player.snapshot()["actors"][0]["x"], first["actors"][0]["x"])
        self.assertTrue(without_player.snapshot()["actors"][0]["reserved"])
        without_player.step_external_actor(player)
        self.assertGreater(without_player.snapshot()["actors"][0]["x"], first["actors"][0]["x"])
        interrupted = TransportSimulation.from_snapshot(first)
        for _ in range(10):
            interrupted.step_external_actor({**player, "x": 54})
        self.assertEqual(interrupted.snapshot()["actors"][0]["x"], first["actors"][0]["x"])
        self.assertTrue(interrupted.snapshot()["actors"][0]["reserved"])
        paused = simulation.execute({"seq": 1, "paused": True, "ticks": [{}]})
        self.assertEqual(simulation.execute({"seq": 1, "paused": True, "ticks": [{}]}), paused)
        restored = TransportSimulation.from_snapshot(paused)
        restored.step_external_actor(player)
        self.assertEqual(restored.snapshot()["actors"], first["actors"])
        restored.paused = False
        for _ in range(120):
            restored.step_external_actor(player)
        arrived = restored.snapshot()["actors"][0]
        self.assertAlmostEqual(arrived["x"], expected["clear_x_after_121_ticks"])
        self.assertNotIn("reserved", arrived)
        for _ in range(800):
            restored.step_external_actor(player, closed_ways={1})
        end = restored.snapshot()["actors"][0]
        self.assertAlmostEqual(end["x"], 100 - actor["length"] / 2)
        self.assertAlmostEqual(end["speed"], 0, delta=1e-8)

        blocked = TransportSimulation([actor])
        for _ in range(300):
            blocked.step_external_actor({**player, "x": 54})
        stopped = blocked.snapshot()["actors"][0]
        self.assertAlmostEqual(stopped["x"], expected["blocked_receiver_x"])
        self.assertEqual(stopped["speed"], 0)
        self.assertNotIn("reserved", stopped)
        blocked.step_external_actor(player)
        self.assertTrue(blocked.snapshot()["actors"][0]["reserved"])
        blind = TransportSimulation([actor])
        for seq in range(1, 21):
            blind.execute({"seq": seq, "ticks": [{}] * 18})
        self.assertLessEqual(blind.snapshot()["actors"][0]["x"] + actor["length"] / 2, 50)
        self.assertNotIn("reserved", blind.snapshot()["actors"][0])
        rounding_edge = TransportSimulation([{**actor, "x": 48.6950000001}])
        rounding_edge.execute({"seq": 1, "ticks": [{}]})
        self.assertEqual(rounding_edge.snapshot()["actors"][0]["x"], 48.6950000001)

    def test_transition_closure_and_contact_cannot_cross_seam(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-transition.json").read_text())
        actor, player, expected = fixture["actor"], fixture["player"], fixture["expected"]
        for x, reserved, expected_x in ((48.69, False, expected["closed_contact_x"]),
                                         (49.5, True, expected["straddling_closure_x"])):
            with self.subTest(reserved=reserved):
                source = {**actor, "x": x}
                if reserved:
                    source["reserved"] = True
                    source["reservation_observer"] = "__player__"
                simulation = TransportSimulation([source])
                simulation.step_external_actor({**player, "x": x - 2}, closed_ways={2})
                current = simulation.snapshot()["actors"][0]
                self.assertAlmostEqual(current["x"], expected_x)
                self.assertTrue(current["blocked"])
                self.assertEqual(bool(current.get("reserved")), reserved)
                self.assertIn({"type": "blocked", "actors": ["__player__", "road-1"],
                               "reason": "unresolved_contact"}, simulation.events)
                restored = TransportSimulation.from_snapshot(simulation.snapshot())
                restored.paused = True
                restored.step_external_actor(player, closed_ways={2})
                self.assertEqual(restored.snapshot()["actors"][0], current)
                restored.paused = False
                restored.step_external_actor(player, closed_ways={2})
                self.assertAlmostEqual(restored.snapshot()["actors"][0]["x"], expected_x)
        simulation = TransportSimulation([{**actor, "x": 50.5, "reserved": True,
                                           "reservation_observer": "__player__"}])
        simulation.step_external_actor({**player, "x": 52.5}, closed_ways={1})
        self.assertEqual(simulation.snapshot()["actors"][0]["x"], 50.5)
        self.assertTrue(simulation.snapshot()["actors"][0]["blocked"])

    def test_transition_reservations_are_exclusive_and_validated(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-transition.json").read_text())
        actor, player = fixture["actor"], fixture["player"]
        trailing = {**actor, "id": "road-2", "x": 42}
        simulation = TransportSimulation([actor, trailing])
        simulation.step_external_actor(player)
        vehicles = simulation.snapshot()["actors"]
        self.assertEqual([a["id"] for a in vehicles if a.get("reserved")], ["road-1"])
        for _ in range(500):
            simulation.step_external_actor(player)
            self.assertLessEqual(sum(bool(a.get("reserved")) for a in simulation.snapshot()["actors"]), 1)
        self.assertTrue(all(a["x"] - a["length"] / 2 >= 50 for a in simulation.snapshot()["actors"]))
        with self.assertRaises(SimulationError):
            TransportSimulation([{**actor, "reserved": True, "reservation_observer": "__player__"},
                                 {**trailing, "reserved": True, "reservation_observer": "__player__"}])
        for change in ({"at": -1}, {"edge_id": "incoming"}, {"way": True}):
            invalid = copy.deepcopy(actor)
            invalid["lane"]["transition"].update(change)
            with self.subTest(change=change), self.assertRaises(SimulationError):
                TransportSimulation([invalid])
        for invalid in ({**actor, "x": 50}, {**actor, "heading": 0.1},
                        {**actor, "reservation_observer": "__player__"}):
            with self.assertRaises(SimulationError):
                TransportSimulation([invalid])

    def test_closed_road_contact_cannot_push_actor_past_endpoint(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-road-lane.json").read_text())
        actor, player = fixture["actor"], fixture["player"]
        lane = actor["lane"]
        dx, dy = lane["end"][0] - lane["start"][0], lane["end"][1] - lane["start"][1]
        distance = math.hypot(dx, dy)
        dx, dy = dx / distance, dy / distance
        x = lane["end"][0] - dx * (actor["length"] / 2 + .01)
        y = lane["end"][1] - dy * (actor["length"] / 2 + .01)
        heading = math.atan2(dy, dx)
        simulation = TransportSimulation([{**actor, "x": x, "y": y, "heading": heading}])
        external = {**player, "x": x - dx * 2, "y": y - dy * 2, "heading": heading}
        corrected = simulation.step_external_actor(external, closed_ways={lane["road"]["way"]})
        vehicle = simulation.snapshot()["actors"][0]
        progress = (vehicle["x"] - lane["start"][0]) * dx + (vehicle["y"] - lane["start"][1]) * dy
        self.assertLessEqual(progress, distance - actor["length"] / 2 + 1e-8)
        self.assertLessEqual(math.dist((external["x"], external["y"]), (corrected["x"], corrected["y"])), .5 + 1e-8)
        self.assertTrue(vehicle["blocked"])
        self.assertIn({"type": "blocked", "actors": ["__player__", "road-1"], "reason": "unresolved_contact"}, simulation.events)
        restored = TransportSimulation.from_snapshot(simulation.snapshot())
        without_player = restored.execute({"seq": 1, "ticks": [{}]})
        self.assertTrue(without_player["actors"][0]["blocked"])
        self.assertEqual(without_player["actors"][0]["blocked_by"], ["__player__"])
        restored.paused = True
        restored.step_external_actor(external, closed_ways={lane["road"]["way"]})
        self.assertTrue(restored.snapshot()["actors"][0]["blocked"])
        restored.paused = False
        restored.step_external_actor(player, closed_ways={lane["road"]["way"]})
        self.assertNotIn("blocked", restored.snapshot()["actors"][0])

    def test_feasible_contact_redistributes_correction_and_preserves_impulse(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-road-lane.json").read_text())
        actor, player = fixture["actor"], fixture["player"]
        lane = actor["lane"]
        dx, dy = lane["end"][0] - lane["start"][0], lane["end"][1] - lane["start"][1]
        distance = math.hypot(dx, dy)
        dx, dy = dx / distance, dy / distance
        x = lane["end"][0] - dx * (actor["length"] / 2 + .01)
        y = lane["end"][1] - dy * (actor["length"] / 2 + .01)
        heading = math.atan2(dy, dx)
        simulation = TransportSimulation([{**actor, "x": x, "y": y, "heading": heading}])
        external = {**player, "x": x - dx * 2.45, "y": y - dy * 2.45, "heading": heading, "speed": 5}
        corrected = simulation.step_external_actor(external, closed_ways={lane["road"]["way"]})
        vehicle = simulation.snapshot()["actors"][0]
        self.assertLessEqual((vehicle["x"] - lane["start"][0]) * dx + (vehicle["y"] - lane["start"][1]) * dy,
                             distance - actor["length"] / 2 + 1e-8)
        self.assertNotIn("blocked", vehicle)
        self.assertGreaterEqual(math.dist((vehicle["x"], vehicle["y"]), (corrected["x"], corrected["y"])),
                                actor["length"] - 1e-8)
        self.assertLess(corrected["vx"] * dx + corrected["vy"] * dy, 5)
        self.assertTrue(any(event["type"] == "contact" for event in simulation.events))
        simulation.refresh_external_blocks(external)
        self.assertTrue(simulation.snapshot()["actors"][0]["blocked"])
        simulation.refresh_external_blocks(player)
        self.assertNotIn("blocked", simulation.snapshot()["actors"][0])

    def test_infeasible_road_contact_is_blocked_and_replayable(self):
        lane = {"start": [0, 0], "end": [4.5, 0], "speed": 5,
                "road": {"edge_id": "test", "way": 1, "width": 2.5, "offset": 0, "estimated": True}}
        actors = [{**vehicle(name, 2.25, 0, length=4, width=2), "lane": lane} for name in ("a", "b")]
        simulation = TransportSimulation(actors)
        command = {"seq": 1, "ticks": [{}]}
        result = simulation.execute(command)
        self.assertEqual(simulation.execute(copy.deepcopy(command)), result)
        self.assertIn({"type": "blocked", "actors": ["a", "b"], "reason": "unresolved_contact"}, result["events"])
        for actor in result["actors"]:
            self.assertTrue(actor["blocked"])
            self.assertTrue(2 <= actor["x"] <= 2.5)
            self.assertLessEqual(abs(actor["y"]), .25 + 1e-8)
        paused = simulation.execute({"seq": 2, "paused": True, "ticks": [{}]})
        self.assertTrue(all(actor["blocked"] for actor in paused["actors"]))
        self.assertEqual(TransportSimulation.from_snapshot(paused).snapshot(), simulation.snapshot())

    def test_graph_lane_fixture_follows_stops_and_respects_player(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-road-lane.json").read_text())
        actor, player = fixture["actor"], fixture["player"]
        lane = actor["lane"]
        dx, dy = lane["end"][0] - lane["start"][0], lane["end"][1] - lane["start"][1]
        distance = math.hypot(dx, dy)
        dx, dy = dx / distance, dy / distance
        simulation = TransportSimulation()
        simulation.schedule_external_birth(actor)
        simulation = TransportSimulation.from_snapshot(simulation.snapshot())
        simulation.step_external_actor(player)
        self.assertEqual(simulation.events[0]["outcome"], "admitted")
        for _ in range(900):
            simulation.step_external_actor(player)
            self.assertEqual(simulation.events, [])
        vehicle = simulation.snapshot()["actors"][0]
        progress = (vehicle["x"] - lane["start"][0]) * dx + (vehicle["y"] - lane["start"][1]) * dy
        self.assertAlmostEqual(progress, distance - actor["length"] / 2, delta=1e-8)
        self.assertAlmostEqual(vehicle["speed"], 0, delta=1e-8)
        self.assertEqual(vehicle["lane"]["road"], lane["road"])

        simulation = TransportSimulation()
        simulation.schedule_external_birth(actor)
        simulation.step_external_actor(player)
        obstacle = {**player, "x": lane["start"][0] + dx * 18,
                    "y": lane["start"][1] + dy * 18, "heading": math.atan2(dy, dx)}
        for _ in range(400):
            simulation.step_external_actor(obstacle)
            self.assertEqual(simulation.events, [])
        vehicle = simulation.snapshot()["actors"][0]
        progress = (vehicle["x"] - lane["start"][0]) * dx + (vehicle["y"] - lane["start"][1]) * dy
        self.assertLessEqual(progress, 18 - actor["length"] / 2 - player["length"] / 2 - 2 + 1e-8)
        self.assertAlmostEqual(vehicle["speed"], 0, delta=1e-8)

    def test_graph_lane_closure_suppresses_birth_and_stops_existing_actor(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-road-lane.json").read_text())
        actor, player = fixture["actor"], fixture["player"]
        closed = {actor["lane"]["road"]["way"]}
        simulation = TransportSimulation()
        simulation.schedule_external_birth(actor)
        simulation.step_external_actor(player, closed_ways=closed)
        self.assertEqual(simulation.events[0]["outcome"], "closure")
        self.assertEqual(simulation.snapshot()["actors"], [])
        simulation.schedule_external_birth(actor)
        simulation.step_external_actor(player)
        before = simulation.snapshot()["actors"][0]
        simulation.step_external_actor(player, closed_ways=closed)
        stopped = simulation.snapshot()["actors"][0]
        self.assertEqual((stopped["x"], stopped["y"]), (before["x"], before["y"]))
        self.assertEqual(stopped["speed"], 0)
        simulation.step_external_actor(player)
        self.assertGreater(simulation.snapshot()["actors"][0]["speed"], 0)

    def test_graph_lane_metadata_validation_and_displacement_stop(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-road-lane.json").read_text())
        actor, player = fixture["actor"], fixture["player"]
        for field, value in (("estimated", False), ("width", 1.5), ("way", True), ("offset", -1)):
            invalid = copy.deepcopy(actor)
            invalid["lane"]["road"][field] = value
            with self.subTest(field=field), self.assertRaises(SimulationError):
                TransportSimulation().schedule_external_birth(invalid)
        simulation = TransportSimulation()
        simulation.schedule_external_birth(actor)
        simulation.step_external_actor(player)
        lane = actor["lane"]
        dx, dy = lane["end"][0] - lane["start"][0], lane["end"][1] - lane["start"][1]
        distance = math.hypot(dx, dy)
        simulation.actors[actor["id"]]["x"] -= dy / distance * 2
        simulation.actors[actor["id"]]["y"] += dx / distance * 2
        before = simulation.snapshot()["actors"][0]
        simulation.step_external_actor(player)
        after = simulation.snapshot()["actors"][0]
        self.assertEqual((after["x"], after["y"]), (before["x"], before["y"]))
        self.assertEqual(after["speed"], 0)

    def test_external_birth_requires_authoritative_pose_and_survives_pause(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-admission.json").read_text())
        birth = fixture["commands"][0]["birth"]["actor"]
        simulation = TransportSimulation()
        simulation.schedule_external_birth(birth)
        pending = simulation.snapshot()
        simulation = TransportSimulation.from_snapshot(pending)
        with self.assertRaisesRegex(SimulationError, "External player pose required"):
            simulation.execute({"seq": 1, "paused": False, "ticks": [{}]})
        self.assertEqual(simulation.snapshot(), pending)
        with self.assertRaisesRegex(SimulationError, "External player pose required"):
            simulation.step_external_actor(vehicle("other", 600, 0))
        self.assertEqual(simulation.snapshot(), pending)
        with self.assertRaisesRegex(SimulationError, "between -1 and 1"):
            simulation.step_external_actor(vehicle("__player__", 600, 0), {"a": {"throttle": 2}})
        self.assertEqual(simulation.snapshot(), pending)
        simulation.paused = True
        simulation.step_external_actor(vehicle("__player__", 600, 0))
        self.assertEqual(simulation.tick, 0)
        simulation.paused = False
        simulation.step_external_actor(vehicle("__player__", 600, 0))
        self.assertEqual(simulation.events[0]["outcome"], "admitted")
        self.assertEqual(list(simulation.actors), ["a"])
        self.assertAlmostEqual(simulation.actors["a"]["x"], 2.0008680555555554, delta=1e-8)
        self.assertEqual(simulation.tick, 1)

    def test_external_birth_counts_traffic_not_temporary_player_at_cap(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-admission.json").read_text())
        birth = fixture["commands"][0]["birth"]["actor"]
        for size, outcome in ((71, "admitted"), (72, "capacity")):
            actors = [vehicle(str(i), 1000 + i * 20, 1000) for i in range(size)]
            simulation = TransportSimulation(actors)
            simulation.schedule_external_birth(birth)
            simulation.step_external_actor(vehicle("__player__", 600, 0))
            self.assertEqual(simulation.events[0]["outcome"], outcome)
            self.assertEqual(len(simulation.actors), 72)
            self.assertNotIn("__player__", simulation.actors)

    def test_shared_admission_fixture_ack_pause_replay_and_rebase(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-admission.json").read_text())
        simulation = TransportSimulation(fixture["actors"])
        for command, expected in zip(fixture["commands"], fixture["expected"]):
            result = simulation.execute(command)
            self.assertEqual(simulation.execute(copy.deepcopy(command)), result)
            self.assertEqual(result["tick"], expected["tick"])
            self.assertEqual([actor["id"] for actor in result["actors"]], expected["ids"])
            self.assertEqual(result.get("admissions"), expected.get("admissions"))
            self.assertEqual(result.get("pending_birth", {}).get("tick"), expected.get("pending_tick"))
            if "a" in expected:
                self.assertAlmostEqual(result["actors"][0]["x"], expected["a"][0], delta=1e-8)
                self.assertAlmostEqual(result["actors"][0]["vx"], expected["a"][1], delta=1e-8)
            simulation = TransportSimulation.from_snapshot(result)

    def test_birth_suppression_at_capacity_preserves_existing_actors(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-admission.json").read_text())
        actors = fixture["actors"] + [vehicle(str(i), 1000 + i * 20, 1000) for i in range(71)]
        simulation = TransportSimulation(actors)
        before = simulation.snapshot()["actors"]
        simulation.execute(fixture["commands"][0])
        result = simulation.execute({"seq": 2, "ticks": [{}, {}]})
        self.assertEqual(result["admissions"][0]["outcome"], "capacity")
        self.assertEqual(result["actors"], before)
        self.assertEqual(len(result["actors"]), 72)

    def test_birth_rechecks_player_safety_after_acknowledged_ticks(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-admission.json").read_text())
        player = {**fixture["actors"][0], "x": 470, "speed": -45}
        simulation = TransportSimulation([player])
        command = {**fixture["commands"][0], "ticks": [{}] * 18}
        scheduled = simulation.execute(command)
        self.assertEqual(scheduled["pending_birth"]["tick"], 19)
        self.assertLess(scheduled["actors"][0]["x"], 460)
        result = simulation.execute({"seq": 2, "ticks": [{}]})
        self.assertEqual(result["admissions"][0]["outcome"], "safety")
        self.assertEqual([actor["id"] for actor in result["actors"]], ["player"])

    def test_birth_validation_is_atomic(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-admission.json").read_text())
        simulation = TransportSimulation(fixture["actors"])
        before = simulation.snapshot()
        for birth in (None, {}, {"player_id": "missing", "actor": {}},
                      {**fixture["commands"][0]["birth"], "actor": {"id": "a", "x": 1}},
                      {**fixture["commands"][0]["birth"], "actor": {
                          **fixture["commands"][0]["birth"]["actor"], "mass": True}},
                      {**fixture["commands"][0]["birth"], "actor": {
                          **fixture["commands"][0]["birth"]["actor"], "id": "player"}}):
            with self.subTest(birth=birth), self.assertRaises(SimulationError):
                simulation.execute({"seq": 1, "paused": False, "ticks": [{}], "birth": birth})
            self.assertEqual(simulation.snapshot(), before)
        with self.assertRaisesRegex(SimulationError, "while paused"):
            simulation.execute({**fixture["commands"][0], "paused": True})
        scheduled = simulation.execute(fixture["commands"][0])
        for field, value in (("tick", 0), ("tick", True)):
            invalid = copy.deepcopy(scheduled)
            invalid["pending_birth"][field] = value
            with self.assertRaises(SimulationError):
                TransportSimulation.from_snapshot(invalid)
        invalid = copy.deepcopy(scheduled)
        invalid["pending_birth"]["actor"]["x"] = 600
        with self.assertRaisesRegex(SimulationError, "pose"):
            TransportSimulation.from_snapshot(invalid)
        with self.assertRaisesRegex(SimulationError, "already pending"):
            simulation.execute({**fixture["commands"][0], "seq": 2})

    def test_birth_enters_at_upstream_end_of_rotated_lane(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-admission.json").read_text())
        player = {**fixture["actors"][0], "x": 0, "y": 500}
        command = copy.deepcopy(fixture["commands"][0])
        command["birth"]["actor"]["lane"] = {"start": [0, -100], "end": [0, 1100], "speed": 10}
        simulation = TransportSimulation([player])
        scheduled = simulation.execute(command)
        pending = scheduled["pending_birth"]["actor"]
        self.assertAlmostEqual(pending["x"], 0)
        self.assertAlmostEqual(pending["y"], -98)
        result = simulation.execute({"seq": 2, "ticks": [{}]})
        self.assertEqual(result["admissions"][0]["outcome"], "admitted")
        self.assertGreater(result["actors"][0]["y"], -98)

    def test_lane_queue_shared_fixture_stops_resumes_and_reaches_endpoint(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-lane.json").read_text())
        simulation = TransportSimulation(fixture["actors"])
        seq = 0
        for phase in fixture["phases"]:
            for _ in range(phase["commands"] * phase["ticks"]):
                seq += 1
                result = simulation.execute({"seq": seq, "ticks": [phase["controls"]]})
                actors = {actor["id"]: actor for actor in result["actors"]}
                self.assertEqual(result["events"], [])
                self.assertGreaterEqual(actors["front"]["x"] - actors["rear"]["x"], 6 - 1e-8)
                self.assertGreaterEqual(actors["player"]["x"] - actors["front"]["x"], 6 - 1e-8)
            for actor_id, (x, speed) in phase["expected"].items():
                self.assertAlmostEqual(actors[actor_id]["x"], x, delta=1e-8)
                self.assertAlmostEqual(actors[actor_id]["speed"], speed, delta=1e-8)

    def test_lane_pause_replay_rebase_and_validation(self):
        fixture = json.loads((Path(__file__).with_name("fixtures") / "transport-lane.json").read_text())
        simulation = TransportSimulation(fixture["actors"])
        paused = simulation.execute({"seq": 1, "paused": True, "ticks": [{}]})
        self.assertEqual(paused["tick"], 0)
        command = {"seq": 2, "paused": False, "ticks": [{}] * 18}
        result = simulation.execute(command)
        self.assertEqual(simulation.execute(copy.deepcopy(command)), result)
        restored = TransportSimulation.from_snapshot(result)
        with self.assertRaisesRegex(SimulationError, "version mismatch"):
            TransportSimulation.from_snapshot({**result, "version": 9})
        next_command = {"seq": 3, "ticks": [{}] * 18}
        self.assertEqual(restored.execute(next_command), simulation.execute(next_command))
        before = simulation.snapshot()
        with self.assertRaisesRegex(SimulationError, "cannot receive controls"):
            simulation.execute({"seq": 4, "paused": True, "ticks": [{}, {"front": {}}]})
        self.assertEqual(simulation.snapshot(), before)
        for lane in (None, {"start": [0, 0], "end": [0, 0], "speed": 1},
                     {"start": [0, 0], "end": [1, 0], "speed": True},
                     {"start": [0, 0], "end": [10001, 0], "speed": 1}):
            with self.subTest(lane=lane), self.assertRaises(SimulationError):
                TransportSimulation([{**vehicle("a", 0, 0), "lane": lane}])
        different_path = copy.deepcopy(fixture["actors"])
        different_path[1]["lane"]["end"] = [101, 0]
        with self.assertRaisesRegex(SimulationError, "not independently disjoint"):
            TransportSimulation(different_path)

    def test_following_handles_proven_disjoint_straight_lanes(self):
        horizontal = {"start": [0, 0], "end": [200, 0], "speed": 10}
        vertical = {"start": [100, 100], "end": [100, 300], "speed": 10}
        simulation = TransportSimulation([
            {**vehicle("h-front", 40, 0, speed=5, length=4, width=2), "lane": horizontal},
            {**vehicle("h-rear", 20, 0, speed=5, length=4, width=2), "lane": horizontal},
            {**vehicle("v-front", 100, 140, heading=math.pi / 2, speed=5, length=4, width=2), "lane": vertical},
            {**vehicle("v-rear", 100, 120, heading=math.pi / 2, speed=5, length=4, width=2), "lane": vertical},
        ])
        for seq in range(1, 61):
            simulation.execute({"seq": seq, "ticks": [{}]})
        actors = simulation.actors
        self.assertGreater(actors["h-front"]["x"], 40)
        self.assertAlmostEqual(actors["h-front"]["y"], 0, delta=1e-8)
        self.assertGreater(actors["v-front"]["y"], 140)
        self.assertAlmostEqual(actors["v-front"]["x"], 100, delta=1e-8)
        self.assertGreaterEqual(actors["h-front"]["x"] - actors["h-rear"]["x"], 6 - 1e-8)
        self.assertGreaterEqual(actors["v-front"]["y"] - actors["v-rear"]["y"], 6 - 1e-8)

        horizontal_actor = {**vehicle("horizontal", 0, 0, length=4, width=2),
                            "lane": horizontal}
        crossing = {**vehicle("crossing", 100, -20, heading=math.pi / 2, length=4, width=2),
                    "lane": {"start": [100, -100], "end": [100, 100], "speed": 10}}
        with self.assertRaisesRegex(SimulationError, "not independently disjoint"):
            TransportSimulation([horizontal_actor, crossing])

    def test_lane_ignores_off_lane_player_and_external_player_blocks(self):
        lane = {"start": [0, 0], "end": [0, 100], "speed": 10}
        npc = {**vehicle("npc", 0, 0, heading=math.pi / 2, length=4, width=2), "lane": lane}
        simulation = TransportSimulation([npc])
        player = vehicle("__player__", 10, 12, length=4, width=2)
        for _ in range(240):
            simulation.step_external_actor(player)
        self.assertGreater(simulation.actors["npc"]["y"], 12)

        simulation = TransportSimulation([npc])
        player["x"] = 0
        for _ in range(240):
            simulation.step_external_actor(player)
            self.assertEqual(simulation.events, [])
        self.assertAlmostEqual(simulation.actors["npc"]["y"], 7, delta=1e-8)

    def test_shared_cross_runtime_fixture_matches_python(self):
        fixture_path = Path(__file__).with_name("fixtures") / "transport-timeline.json"
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        simulation = TransportSimulation(fixture["actors"])
        for command, expected in zip(fixture["commands"], fixture["expected"]):
            with self.subTest(seq=command["seq"]):
                result = simulation.execute(command)
                self.assertEqual(result["version"], expected["version"])
                self.assertEqual(result["tick"], expected["tick"])
                self.assertEqual(result["seq"], expected["seq"])
                self.assertEqual(result["ack"], expected["ack"])
                self.assertEqual(result["events"], expected["events"])
                for actual_actor, expected_actor in zip(result["actors"], expected["actors"]):
                    self.assertEqual(actual_actor["id"], expected_actor["id"])
                    for field in ("x", "y", "heading", "vx", "vy"):
                        self.assertAlmostEqual(actual_actor[field], expected_actor[field], delta=1e-8)

    def test_long_shared_replay_stays_within_python_drift_bound(self):
        fixture_path = Path(__file__).with_name("fixtures") / "transport-drift.json"
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        timeline_path = fixture_path.with_name(fixture["timeline_fixture"])
        timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
        simulation = TransportSimulation(timeline["actors"])
        seq = 0
        for _ in range(fixture["repeats"]):
            for command in timeline["commands"]:
                seq += 1
                simulation.execute({**command, "seq": seq})

        result = simulation.snapshot()
        self.assertEqual(result["tick"], fixture["expected"]["tick"])
        self.assertEqual(result["seq"], fixture["expected"]["seq"])
        errors = []
        for actual, expected in zip(result["actors"], fixture["expected"]["actors"]):
            self.assertEqual(actual["id"], expected["id"])
            errors.extend(
                abs(actual[field] - expected[field])
                for field in ("x", "y", "heading", "vx", "vy")
            )
        self.assertLessEqual(max(errors), fixture["tolerance"])

    def test_commands_are_ordered_idempotent_and_replayable(self):
        simulation = TransportSimulation([vehicle("player", 0, 0)])
        command = {
            "seq": 1,
            "ticks": [{"player": {"throttle": 1, "steer": .2}} for _ in range(6)],
        }
        first = simulation.execute(command)
        replay = simulation.execute(copy.deepcopy(command))
        self.assertEqual(first, replay)
        self.assertEqual(first["ack"], {"seq": 1, "tick_start": 0, "tick_end": 6})
        self.assertEqual(first["tick"], 6)
        self.assertGreater(first["actors"][0]["x"], 0)
        self.assertNotEqual(first["actors"][0]["heading"], 0)

        with self.assertRaisesRegex(SimulationError, "different content"):
            simulation.execute({"seq": 1, "ticks": []})
        with self.assertRaisesRegex(SimulationError, "Expected command sequence 2"):
            simulation.execute({"seq": 3, "ticks": []})

    def test_pause_freezes_ticks_and_resume_applies_controls(self):
        simulation = TransportSimulation([vehicle("player", 0, 0)])
        paused = simulation.execute({
            "seq": 1,
            "paused": True,
            "ticks": [{"player": {"throttle": 1}}],
        })
        self.assertEqual(paused["tick"], 0)
        self.assertEqual(paused["actors"][0]["x"], 0)
        resumed = simulation.execute({
            "seq": 2,
            "paused": False,
            "ticks": [{"player": {"throttle": 1}}],
        })
        self.assertEqual(resumed["tick"], 1)
        self.assertGreater(resumed["actors"][0]["x"], 0)

    def test_fast_mixed_size_contact_is_swept_and_bounded(self):
        first = vehicle("a", -4.25, 0, speed=45)
        bus = vehicle("bus", 4.25, 0, heading=math.pi, speed=45,
                      length=10, width=2.5, mass=9000)
        self.assertGreater(bus["x"] - first["x"], (first["length"] + bus["length"]) / 2)
        simulation = TransportSimulation([
            first, bus,
        ])
        result = simulation.execute({"seq": 1, "ticks": [{}]})
        self.assertEqual(result["events"], [{"type": "contact", "actors": ["a", "bus"]}])
        first, second = result["actors"]
        self.assertGreaterEqual(second["x"] - first["x"], (first["length"] + second["length"]) / 2 - .01)
        self.assertLess(first["speed"], 45)
        self.assertLess(second["speed"], 45)

    def test_steering_rotation_causes_contact_from_a_separated_start(self):
        first = vehicle("a", 0, 0, speed=45)
        second = vehicle("b", 0, 1.83)
        self.assertGreater(second["y"] - first["y"],
                           (first["width"] + second["width"]) / 2)

        straight = TransportSimulation([first, second]).execute({
            "seq": 1, "ticks": [{}],
        })
        self.assertEqual(straight["events"], [])

        turning = TransportSimulation([first, second]).execute({
            "seq": 1, "ticks": [{"a": {"steer": 1}}],
        })
        self.assertEqual(turning["events"], [{"type": "contact", "actors": ["a", "b"]}])
        self.assertGreater(turning["actors"][0]["heading"], 0)

    def test_invalid_commands_do_not_mutate_timeline_or_pause(self):
        simulation = TransportSimulation([vehicle("player", 0, 0)])
        with self.assertRaisesRegex(SimulationError, "between -1 and 1"):
            simulation.execute({
                "seq": 1,
                "paused": True,
                "ticks": [{"player": {"throttle": 2}}],
            })
        self.assertEqual(simulation.snapshot()["tick"], 0)
        self.assertFalse(simulation.paused)
        self.assertEqual(simulation.last_seq, 0)

    def test_prediction_can_rebase_on_delayed_ack_and_replay_pending_input(self):
        initial = [vehicle("player", 0, 0)]
        client = TransportSimulation(initial)
        server = TransportSimulation(initial)
        first = {"seq": 1, "ticks": [{"player": {"throttle": 1}} for _ in range(6)]}
        second = {"seq": 2, "ticks": [{"player": {"throttle": .5, "steer": .2}} for _ in range(6)]}
        client.execute(first)
        predicted = client.execute(second)
        acknowledged = server.execute(first)
        rebased = TransportSimulation.from_snapshot(acknowledged)
        self.assertEqual(rebased.snapshot()["events"], acknowledged["events"])
        corrected = rebased.execute(second)
        self.assertEqual(predicted, corrected)
        with self.assertRaisesRegex(SimulationError, "version mismatch"):
            TransportSimulation.from_snapshot({**acknowledged, "version": 999})

    def test_actor_and_tick_limits_are_explicit(self):
        actors = [vehicle(str(index), index * 20, 0) for index in range(73)]
        with self.assertRaisesRegex(SimulationError, "actor limit"):
            TransportSimulation(actors)
        simulation = TransportSimulation([vehicle("player", 0, 0)])
        with self.assertRaisesRegex(SimulationError, "at most 18"):
            simulation.execute({"seq": 1, "ticks": [{}] * 19})

    def test_sparse_traffic_uses_bounded_multi_actor_broadphase(self):
        actors = [vehicle(str(index), index * 20, 0) for index in range(72)]
        simulation = TransportSimulation(actors)
        result = simulation.execute({"seq": 1, "ticks": [{}]})
        self.assertEqual(len(result["actors"]), 72)
        self.assertEqual(result["events"], [])
        self.assertEqual(
            {actor["id"]: actor["x"] for actor in result["actors"]},
            {str(index): index * 20 for index in range(72)},
        )

    def test_external_player_contact_advances_once_and_pause_freezes_it(self):
        simulation = TransportSimulation([vehicle("traffic", 2.5, 0, speed=-10)])
        player = vehicle("__player__", 0, 0, speed=0, length=2.61, width=1.35)
        impacted = simulation.step_external_actor(player)
        self.assertEqual(simulation.tick, 1)
        self.assertEqual(simulation.events, [{
            "type": "contact", "actors": ["__player__", "traffic"],
        }])
        self.assertLess(impacted["vx"], 0)

        simulation.paused = True
        frozen = simulation.step_external_actor(player)
        self.assertEqual(simulation.tick, 1)
        self.assertEqual(frozen["x"], player["x"])

    def test_external_player_correction_is_bounded_per_tick(self):
        simulation = TransportSimulation([vehicle("traffic", 0, 0)])
        player = vehicle("__player__", 0, 0, length=2.61, width=1.35)
        corrected = simulation.step_external_actor(player)
        self.assertLessEqual(
            math.dist((player["x"], player["y"]), (corrected["x"], corrected["y"])),
            MAX_PLAYER_CORRECTION,
        )


if __name__ == "__main__":
    unittest.main()