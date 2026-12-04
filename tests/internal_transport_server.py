"""Loopback-only browser test server for internal road traffic."""

import copy
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import uvicorn
import app as application
from transport_simulation import TRAFFIC_ARCHETYPE_DIMENSIONS, TransportSimulation

full_population = "--population-full" in sys.argv
mixed_queue = "--population-mixed-queue" in sys.argv
queue_continuation = "--population-queue-continuation" in sys.argv or mixed_queue
continuation_scenario = "--population-continuation" in sys.argv or queue_continuation
population_scenario = "--population" in sys.argv or "--population-unsafe" in sys.argv or full_population or continuation_scenario
van_bend_scenario = "--van-bend" in sys.argv
curve_scenario = "--curve" in sys.argv or population_scenario or van_bend_scenario
fixture_file = ("transport-real-van-bend.json" if van_bend_scenario else
                "transport-real-curve.json" if curve_scenario else "transport-road-lane.json")
fixture = json.loads((ROOT / "tests/fixtures" / fixture_file).read_text())
actor = {key: value for key, value in fixture["actor"].items() if key != "lane"}
edge_id = fixture["actor"]["lane"]["road"]["edge_id"]
next_edge_id = fixture["actor"]["lane"].get("transition", {}).get("edge_id")
game = application.game
game._synthetic_transport_prototype_enabled = True
create = game.create
command = game.command
queued = set()
contact_scenario = "--contact" in sys.argv
unsafe_population = "--population-unsafe" in sys.argv
game._road_population_prototype_enabled = population_scenario and not unsafe_population
if unsafe_population:
    game._road_population_pairs = lambda: [(edge_id, next_edge_id)]


def create_session():
    result = create()
    session = game.sessions[result["id"]]
    if continuation_scenario:
        session.paused = session.transport.paused = False
        kind = "van" if mixed_queue else "taxi"
        spec = TRAFFIC_ARCHETYPE_DIMENSIONS[kind]
        vehicle = game._queue_road_transport_birth(session, "101205484:0:1182950283", {
            "id": "continuing-taxi", "kind": kind, "length": spec["length"],
            "width": spec["width"], "mass": 1500,
        }, "101205484:1:332244341")
        session._synthetic_birth = None
        if mixed_queue:
            spec = TRAFFIC_ARCHETYPE_DIMENSIONS["taxi"]
            follower = game._queue_road_transport_birth(session, "101205484:0:1182950283", {
                "id": "queued-taxi", "kind": "taxi", "length": spec["length"],
                "width": spec["width"], "mass": 1500,
            }, "101205484:1:332244341")
        else:
            follower = copy.deepcopy(vehicle)
            follower["id"] = "queued-taxi"
        lane = vehicle["lane"]
        vehicle.update(x=lane["end"][0], y=lane["end"][1],
                       heading=lane["curve"]["headings"][1], speed=0, curve_progress=1)
        session._synthetic_birth = None
        session.transport = TransportSimulation([vehicle, follower] if queue_continuation else [vehicle])
        session._population_next_tick = 100000
        session.paused = session.transport.paused = True
        return game.snapshot(session)
    if full_population:
        pairs = game._road_population_pairs()
        distant = [pair for pair in pairs
                   if math.dist(session.point, game.roads.nodes[game.roads.edges[pair[0]].a]) > 600]
        count = len(distant) or len(pairs)
        if not count:
            raise RuntimeError("No road population candidates for the 48-actor scenario")
        reference_seed = sum((index + 1) * ord(char) for index, char in enumerate("fixed-admission-probe"))
        session_seed = sum((index + 1) * ord(char) for index, char in enumerate(session.id))
        session._population_scan_cursor = (reference_seed % count - session_seed % count) % len(pairs)
        session.paused = session.transport.paused = False
        player = {"id": "__player__", "kind": "taxi", "x": session.point[0], "y": session.point[1],
                  "heading": session.heading, "speed": 0, "length": 2.61, "width": 1.35,
                  "mass": 1500, "road_edge": session.edge}
        for attempt in range(100):
            game._schedule_road_population(session, session.transport)
            if session.transport.pending_birth:
                session.transport.step_external_actor(player)
                if session.transport.events[0]["outcome"] != "admitted":
                    raise RuntimeError(f"48-actor setup admission failed: {session.transport.events[0]}")
            if len(session.transport.actors) == 48:
                break
        else:
            raise RuntimeError(f"48-actor setup reached only {len(session.transport.actors)} actors")
        session.input_tick = session.transport.tick
        session.paused = session.transport.paused = True
        return {**game.snapshot(session), "test_population_attempts": attempt + 1}
    for edge in game.roads.edges.values():
        if edge.length < 20:
            continue
        point = game.midpoint(edge)
        heading = game.roads.angle(edge)
        if math.dist(point, fixture["actor"]["lane"]["start"]) > 600 and game.roads.body_fits(point, heading, edge):
            session.point, session.edge, session.heading = point, edge.id, heading
            session.history = (edge.way,)
            break
    else:
        raise RuntimeError("No remote player position for internal transport test")

    if unsafe_population:
        edge = game.roads.edges[edge_id]
        session.point = tuple(fixture["actor"]["lane"]["start"])
        session.edge, session.heading = edge_id, game.roads.angle(edge)
        session.history = (edge.way,)
        if not game.roads.body_fits(session.point, session.heading, edge):
            raise RuntimeError("Unsafe population test player does not fit the real graph road")

    if contact_scenario:
        command(session.id, session.seq + 1, "pause", {"paused": False})
        game._queue_road_transport_birth(session, edge_id, actor, next_edge_id)
        admitted = None
        for _ in range(4):
            payload = {"x": session.point[0], "y": session.point[1], "speed": 0,
                       "heading": session.heading, "dt": 18 / 60, "ticks": [{}] * 18}
            response = command(session.id, session.seq + 1, "move", payload)
            admitted = response["transport"].get("admissions", admitted)
        if admitted != [{"type": "admission", "actors": [actor["id"]], "outcome": "admitted"}]:
            raise RuntimeError(f"Road actor was not safely admitted: {admitted}")
        distance = math.dist(session.point, fixture["actor"]["lane"]["start"])
        command(session.id, session.seq + 1, "pause", {"paused": True})
        vehicle = session.transport.snapshot()["actors"][0]
        heading = vehicle["heading"]
        session.point = (vehicle["x"] + 4 * math.cos(heading),
                         vehicle["y"] + 4 * math.sin(heading))
        session.edge, session.heading = edge_id, heading
        session.history = (game.roads.edges[edge_id].way,)
        if not game.roads.body_fits(session.point, heading, game.roads.edges[edge_id]):
            raise RuntimeError("Contact test player does not fit the real graph road")
        return {**game.snapshot(session), "test_admission": admitted, "test_admission_distance": distance}
    return game.snapshot(session)


def command_with_birth(session_id, seq, action, payload):
    result = command(session_id, seq, action, payload)
    if (unsafe_population or not (contact_scenario or population_scenario)) and action == "pause" and payload["paused"] is False and session_id not in queued:
        birth = {**actor, "id": "internal-road-1"} if unsafe_population else actor
        game._queue_road_transport_birth(game.sessions[session_id], edge_id, birth, next_edge_id)
        queued.add(session_id)
    return result


game.create = create_session
game.command = command_with_birth

if __name__ == "__main__":
    uvicorn.run(application.app, host="127.0.0.1", port=8766)
