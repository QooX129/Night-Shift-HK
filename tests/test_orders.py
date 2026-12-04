import copy
import math
import random
from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app, game as api_game
from game import CITIZEN_HAIL_COOLDOWN, CITIZEN_RADIUS, Citizen, Game, NoReachableTrip, PassengerTraits, RivalTaxi, RuleError, Stop, urban_meter
from passenger_profiles import generate_passenger
from pedestrians import CITIZEN_CELL_SIZE, advance_walk, segment_distance
from roads import DRIVING, RoadMap, project
from stand_queues import MEMBER_SPACING, PassengerGroup, StandPassenger


class OrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.game = Game(RoadMap(Path(__file__).resolve().parents[1] / "data" / "district.json"))
        cls.initial = cls.game.create()

    def setUp(self):
        self.session = copy.deepcopy(self.game.sessions[self.initial["id"]])
        self.session.id = self.id()
        self.session.rng.seed(2026)
        self.game.sessions[self.session.id] = self.session

    def cmd(self, action, **payload):
        return self.game.command(self.session.id, self.session.seq + 1, action, payload)

    def advance(self, seconds):
        self.session.elapsed += seconds
        self.game.advance_city(self.session, seconds)

    def at_stop(self, key):
        stop = self.game.stops[key]
        edge = self.game.roads.edges[stop.edge]
        point = stop.point
        if key == self.session.pickup and self.session.pickup_point is not None:
            point = self.session.pickup_point
            bay = self.game.taxi_bays.get(key)
            if bay:
                point = project(point, self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b])[0]
        elif key == self.session.destination and self.session.destination_point is not None:
            point = self.session.destination_point
        self.session.point = point
        self.session.edge = edge.id
        self.session.heading = self.game.roads.angle(edge)
        self.session.history = (edge.way,)
        self.session.speed = 0

    def phone_pickup(self, traits=PassengerTraits()):
        order = self.session.offers[0]
        estimate = order.fare - order.extra_fare
        order.traits = traits
        order.fare = estimate + order.extra_fare
        self.cmd("accept", order=self.session.offers[0].id)
        self.at_stop(self.session.pickup)
        self.cmd("service")
        self.advance(2)

    def citizen(self, hailing=True):
        self.at_stop("depot")
        citizen = Citizen("street-rider", "depot", 0.5, 1,
                          generate_passenger(self.session.rng), self.session.elapsed + 100, hailing)
        self.session.citizens = [citizen]
        self.session.paused = False
        return citizen

    def rival_hail_fixture(self, taxi_id="rival-a"):
        stop = next(
            candidate for candidate in self.game.street_stops
            if self.game.street_pickup_allowed(
                self.game.roads.edges[candidate.edge], candidate.point
            )
            and .2 < project(
                candidate.point,
                self.game.roads.nodes[self.game.roads.edges[candidate.edge].a],
                self.game.roads.nodes[self.game.roads.edges[candidate.edge].b],
            )[2] < .8
        )
        edge = self.game.roads.edges[stop.edge]
        fraction = project(
            stop.point, self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b]
        )[2]
        citizen = Citizen(
            "street-rider", stop.id, fraction, 1,
            generate_passenger(self.session.rng), self.session.elapsed + 100, True,
        )
        taxi_fraction = fraction - min(12, edge.length * .1) / edge.length
        taxi = RivalTaxi(
            taxi_id, edge.id, self.game.rival_lane_point(edge, taxi_fraction),
            self.game.roads.angle(edge), taxi_fraction, (edge.way,), stop.id,
            stop.point, [edge.id], 1, phase="cruising",
        )
        self.session.citizens = [citizen]
        self.session.rival_taxis = {taxi_id: taxi}
        self.session.paused = False
        self.session.point = stop.point
        self.session.edge = edge.id
        self.session.heading = self.game.roads.angle(edge)
        self.session.phase = "available"
        return citizen, taxi

    def test_random_offer_ranges_and_reachable_map_locations(self):
        pickups, destinations, passengers, fares = set(), set(), set(), set()
        for _ in range(12):
            order = self.game.make_order(self.session)
            self.assertTrue(30 <= order.expires - self.session.elapsed <= 180)
            pickup = self.game.stops[order.pickup]
            destination = self.game.stops[order.destination]
            start = self.game.roads.edges[self.session.edge]
            target = self.game.roads.edges[pickup.edge]
            self.assertTrue(self.game.roads.route(start, target, self.session.history, set()))
            self.assertTrue(self.game.roads.route(
                target, self.game.roads.edges[destination.edge], (target.way,), set()))
            self.assertGreaterEqual(math.dist(order.pickup_point, order.destination_point), 60)
            for stop, point in ((pickup, order.pickup_point), (destination, order.destination_point)):
                a = self.game.roads.nodes[self.game.roads.edges[stop.edge].a]
                b = self.game.roads.nodes[self.game.roads.edges[stop.edge].b]
                self.assertGreaterEqual(math.dist(point, a), 5 - 1e-8)
                self.assertGreaterEqual(math.dist(point, b), 5 - 1e-8)
                self.assertTrue(all(
                    project(point, self.game.roads.nodes[flyover.a],
                            self.game.roads.nodes[flyover.b])[1] >= 30
                    for flyover in self.game.flyover_edges
                ))
                self.assertNotIn(self.game.roads.edges[stop.edge].way, self.game.roads.no_stopping_ways)
            pickups.add(order.pickup)
            destinations.add(order.destination)
            passengers.add(order.passenger["name"])
            fares.add(order.fare)
        self.assertGreater(len(pickups), 1)
        self.assertGreater(len(destinations), 1)
        self.assertGreater(len(passengers), 1)
        self.assertTrue(any(fare > 34 for fare in fares))

    def test_weighted_selection_prefers_more_popular_stops(self):
        stops = [Stop("low", "", "", "x", (0, 0), 1),
                 Stop("high", "", "", "x", (0, 0), 3)]
        counts = {"low": 0, "high": 0}
        for _ in range(4000):
            counts[next(self.game.weighted_stops(self.session, stops)).id] += 1
        self.assertTrue(2.6 < counts["high"] / counts["low"] < 3.4)

    def test_same_road_gets_distinct_safe_points(self):
        stop = next(stop for stop in self.game.street_stops if stop.id.startswith("street-")
                    and self.game.flyover_clear(stop.point))
        points = [self.game.randomized_stop_point(self.session, stop) for _ in range(30)]
        self.assertTrue(all(point is not None and self.game.flyover_clear(point) for point in points))
        self.assertGreater(len(set(points)), 20)

    def test_explicit_parking_entrance_and_taxi_stand_are_candidates(self):
        road = next(stop for stop in self.game.street_stops if stop.id.startswith("street-")
                    and self.game.flyover_clear(stop.point))
        places = [{"id": "test-place", "name": "Mall", "zh": "Mall",
                   "point": road.point, "popularity": 3,
                   "parking_entrances": [road.point]}]
        stands = [{"id": "test-stand", "name": "Taxi stand", "zh": "Taxi stand",
                   "point": road.point}]
        with patch.object(self.game.roads, "places", places), \
             patch.object(self.game.roads, "taxi_stands", stands), \
             patch("game.Sidewalks"):
            game = Game(self.game.roads)
        destination = next(stop for stop in game.destination_stops if stop.group == "test-place")
        pickup = next(stop for stop in game.pickup_stops if stop.id == "test-stand")
        self.assertIn(":parking:", destination.id)
        self.assertLessEqual(math.dist(destination.point, road.point), 30)
        self.assertEqual(game.randomized_stop_point(self.session, destination), destination.point)
        self.assertEqual(game.randomized_stop_point(self.session, pickup), pickup.point)
        self.assertGreater(pickup.popularity, destination.popularity)

    def at_taxi_bay(self, slot=-1):
        bay = self.game.taxi_bays["osm-node-3230280737"]
        self.session.point = tuple(bay["slots"][slot])
        self.session.edge = bay["edge"]
        self.session.heading = bay["heading"]
        self.session.history = (self.game.roads.edges[bay["edge"]].way,)
        self.session.speed = 0
        self.session.paused = False
        return bay

    def test_taxi_stand_queue_requires_rear_join_and_front_only_boarding(self):
        bay = self.at_taxi_bay(0)
        self.game.advance_taxi_queues(self.session, 0)
        self.assertIsNone(self.session.taxi_queue, "cutting directly to the front cannot join")
        with self.assertRaisesRegex(RuleError, "rear"):
            self.cmd("service")
        self.at_taxi_bay()
        self.game.advance_taxi_queues(self.session, 0)
        self.assertEqual(self.session.taxi_queue, bay["id"])
        self.assertEqual(self.game.snapshot(self.session)["taxi_queue"]["position"], 4)
        with self.assertRaisesRegex(RuleError, "front"):
            self.cmd("service")
        self.session.next_offer = self.session.next_citizen = math.inf
        for _ in range(100):
            self.advance(1)
            self.session.point = self.game.taxi_queue_target(self.session, bay)
        self.session.point = tuple(bay["point"])
        self.assertTrue(self.game.snapshot(self.session)["service_ready"])
        response = self.cmd("service")
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "service", {}), response)
        self.assertEqual(self.session.phase, "boarding")
        self.assertEqual(self.session.order.source, "street")
        self.assertEqual(self.session.order.traits.charges("street")["booking"], 0)
        self.advance(self.session.boarding["ends"] - self.session.elapsed)
        self.assertEqual(self.session.phase, "onboard")
        with self.assertRaises(RuleError):
            self.cmd("service")

    def test_stand_group_boards_together_with_combined_extras_and_one_paid_trip(self):
        bay = self.at_taxi_bay(0)
        taxis = self.session.taxi_queues[bay["id"]]
        taxis.taxis.clear()
        taxis.departing = None
        taxis.player = True
        self.session.taxi_queue = bay["id"]
        passengers = self.session.stand_queues[bay["id"]]
        group = PassengerGroup("friends", [
            StandPassenger(str(index), generate_passenger(self.session.rng), traits)
            for index, traits in enumerate((
                PassengerTraits(2, "backpack", "dog"),
                PassengerTraits(1, "handbag", "cat", True),
                PassengerTraits(2, "", "bird"),
                PassengerTraits(0, "backpack", "dog"),
            ))
        ])
        passengers.groups = [group]
        money, trips = self.session.money, self.session.trips
        state = self.cmd("service")
        self.assertEqual(passengers.groups, [])
        self.assertEqual([member["id"] for member in state["passengers"]], ["0", "1", "2", "3"])
        self.assertEqual(state["fare_breakdown"], {"luggage": 30, "animal": 20, "booking": 0})
        self.assertEqual(state["extra_fare"], 50)
        self.assertEqual([member["traits"] for member in state["boarding"]["members"]],
                         [member.traits.data() for member in group.members])
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "service", {}), state)
        self.advance(self.session.boarding["ends"] - self.session.elapsed)
        state = self.game.snapshot(self.session)
        self.assertEqual(state["phase"], "onboard")
        self.assertEqual(state["meter"], 29)
        self.assertEqual(state["fare"], 79)
        self.at_stop(self.session.destination)
        state = self.cmd("service")
        self.assertEqual(state["money"], money + 79)
        self.assertEqual(state["trips"], trips + 1)
        self.assertTrue(state["boarding"]["alighting"])
        self.assertEqual(len(state["boarding"]["members"]), 4)

    def test_empty_stand_blocks_player_and_npc_pickups_until_a_group_arrives(self):
        bay = self.at_taxi_bay(0)
        taxis = self.session.taxi_queues[bay["id"]]
        passengers = self.session.stand_queues[bay["id"]]
        passengers.groups.clear()
        passengers.next_arrival = 1000
        before = copy.deepcopy(taxis.taxis)
        self.session.elapsed = 30
        self.game.advance_taxi_queues(self.session, 30)
        self.assertEqual(taxis.taxis, before)
        self.assertIsNone(taxis.departing)
        self.assertIsNone(taxis.boarding)
        taxis.taxis.clear()
        taxis.player = True
        self.session.taxi_queue = bay["id"]
        self.assertFalse(self.game.snapshot(self.session)["service_ready"])
        with self.assertRaisesRegex(RuleError, "passenger group"):
            self.cmd("service")

    def test_npc_boards_one_group_before_departure_and_pause_freezes_arrivals(self):
        bay = self.game.taxi_bays["osm-node-3230280737"]
        taxis = self.session.taxi_queues[bay["id"]]
        passengers = self.session.stand_queues[bay["id"]]
        group = passengers.groups[0]
        before = len(passengers.groups)
        self.session.paused = True
        frozen = copy.deepcopy(passengers)
        self.game.advance_taxi_queues(self.session, 100)
        self.assertEqual(passengers, frozen)
        self.session.paused = False
        self.session.elapsed = 9.99
        self.game.advance_taxi_queues(self.session, 9.99)
        self.assertIsNone(taxis.boarding)
        self.assertEqual(len(passengers.groups), before)
        self.session.elapsed = 10
        self.game.advance_taxi_queues(self.session, .01)
        self.assertEqual(len(passengers.groups), before - 1)
        self.assertIsNone(taxis.departing)
        self.assertEqual([member["id"] for member in taxis.boarding["members"]],
                         [member.id for member in group.members])
        ends = taxis.boarding["ends"]
        self.session.elapsed = ends
        self.game.advance_taxi_queues(self.session, ends)
        self.assertIsNone(taxis.boarding)
        self.assertIsNotNone(taxis.departing)
        self.assertEqual(len(passengers.groups), before - 1)
        self.session.elapsed = ends + 9.99
        self.game.advance_taxi_queues(self.session, 9.99)
        self.assertIsNone(taxis.boarding)
        self.session.elapsed = ends + 10
        self.game.advance_taxi_queues(self.session, .01)
        self.assertIsNotNone(taxis.boarding)

    def test_unreachable_stand_trip_does_not_consume_waiting_group(self):
        bay = self.at_taxi_bay(0)
        taxis = self.session.taxi_queues[bay["id"]]
        taxis.taxis.clear()
        taxis.player = True
        self.session.taxi_queue = bay["id"]
        before = list(self.session.stand_queues[bay["id"]].groups)
        with patch.object(self.game, "make_order", side_effect=NoReachableTrip("No reachable trip")):
            state = self.cmd("service")
        self.assertEqual(state["command_error"], "trip_unreachable")
        self.assertEqual(self.session.stand_queues[bay["id"]].groups, before)
        self.assertIsNone(self.session.boarding)

    def test_taxi_bay_is_drivable_but_queue_taxis_block_swept_movement(self):
        bay = self.at_taxi_bay()
        edge = self.game.roads.edges[bay["edge"]]
        self.assertTrue(self.game.roads.body_fits(self.session.point, self.session.heading, edge))
        self.assertIsNotNone(self.game.roads.corridor_match(self.session.point, self.session.heading, edge))
        original = self.session.point
        point = bay["slots"][0]
        halfway = [(original[axis] + point[axis]) / 2 for axis in range(2)]
        result = self.cmd("move", x=point[0], y=point[1], heading=bay["heading"], speed=1, dt=1,
                          trail=[{"x": halfway[0], "y": halfway[1], "heading": bay["heading"]}])
        self.assertTrue(result["taxi_collision"])
        self.assertEqual(self.session.speed, 0)
        self.assertGreater(math.dist(self.session.point, original), 0)
        self.assertTrue(self.game.taxi_queue_clear(
            self.session.point, self.session.heading, edge, self.game.taxi_queue_poses(self.session)))
        self.assertAlmostEqual(self.session.fuel, 100 - math.dist(self.session.point, original) * .006)
        result = self.cmd("move", x=original[0], y=original[1], heading=bay["heading"], speed=-1, dt=1, trail=[])
        self.assertNotIn("taxi_collision", result)
        self.assertEqual(self.session.point, original)

    def test_phone_taxi_stand_pickup_bypasses_queue_and_pause_freezes_it(self):
        bay = self.at_taxi_bay()
        self.game.advance_taxi_queues(self.session, 0)
        order = self.game.make_order(self.session, self.game.stops[bay["id"]])
        order.customer_point = tuple(bay["sign_point"])
        self.session.order = order
        self.game.display_order(self.session, order, "pickup", "accepted")
        before = self.game.taxi_queue_poses(self.session)
        self.session.paused = True
        self.game.advance_taxi_queues(self.session, 100)
        self.assertEqual(self.game.taxi_queue_poses(self.session), before)
        self.session.paused = False
        self.assertTrue(self.game.snapshot(self.session)["service_ready"])
        edge = self.game.roads.edges[bay["edge"]]
        self.session.point = project(
            tuple(bay["point"]), self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b])[0]
        self.assertTrue(self.game.taxi_queue_clear(
            self.session.point, self.session.heading, edge, before))
        self.assertTrue(self.game.snapshot(self.session)["service_ready"])
        groups = list(self.session.stand_queues[bay["id"]].groups)
        self.cmd("service")
        self.assertEqual(self.session.phase, "boarding")
        self.assertEqual(self.session.order.source, "phone")
        self.assertEqual(self.session.stand_queues[bay["id"]].groups, groups)
        self.assertEqual(self.game.snapshot(self.session)["fare_breakdown"]["booking"], 5)

    def test_phone_taxi_stand_pickup_requires_safe_nearby_stop(self):
        bay = self.at_taxi_bay()
        order = self.game.make_order(self.session, self.game.stops[bay["id"]])
        self.session.order = order
        self.game.display_order(self.session, order, "pickup", "accepted")
        self.session.point = tuple(bay["slots"][0])
        self.assertFalse(self.game.snapshot(self.session)["service_ready"])
        edge = self.game.roads.edges[bay["edge"]]
        point = project(tuple(bay["point"]), self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b])[0]
        self.session.point = point
        self.session.speed = 2
        self.assertFalse(self.game.snapshot(self.session)["service_ready"])
        self.session.speed = 0
        self.session.point = (point[0] - 60 * math.cos(bay["heading"]),
                              point[1] - 60 * math.sin(bay["heading"]))
        self.assertFalse(self.game.snapshot(self.session)["service_ready"])

    def test_urban_meter_increment_and_discount_boundaries(self):
        self.assertEqual(urban_meter(0), 29)
        self.assertEqual(urban_meter(.999), 29)
        self.assertEqual(urban_meter(1), 31.1)
        self.assertEqual(urban_meter(35), 102.5)
        self.assertEqual(urban_meter(35.999), 102.5)
        self.assertEqual(urban_meter(36), 103.9)

    def test_phone_meter_counts_distance_and_waiting_and_pays_once(self):
        self.assertGreaterEqual(self.session.offers[0].fare, 34)
        self.phone_pickup()
        self.session.paused = False
        self.session.next_offer = self.session.next_citizen = math.inf
        self.assertEqual(self.game.snapshot(self.session)["meter"], 29)
        self.assertEqual(self.session.fare, 34)

        edge = next(e for e in self.game.roads.edges.values() if not e.wrongway and e.length > 100)
        a, b = self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b]
        self.session.point = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        self.session.edge, self.session.heading = edge.id, self.game.roads.angle(edge)
        self.session.history = (edge.way,)
        self.session.meter_distance = 499
        x, y = self.session.point
        heading = self.session.heading
        payload = dict(x=x + 4 * math.cos(heading), y=y + 4 * math.sin(heading),
                       speed=4, heading=heading, dt=1)
        response = self.cmd("move", **payload)
        self.assertAlmostEqual(self.session.meter_units, 3 / 200)
        self.assertEqual(response["meter"], 29)
        self.session.meter_distance = 699
        self.session.meter_units = 199 / 200
        x, y = self.session.point
        payload.update(x=x + 4 * math.cos(heading), y=y + 4 * math.sin(heading))
        response = self.cmd("move", **payload)
        self.assertAlmostEqual(self.session.meter_units, 203 / 200)
        self.assertEqual(response["meter"], 31.1)
        self.assertEqual(response["fare"], 36.1)
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "move", payload), response)
        self.assertAlmostEqual(self.session.meter_units, 203 / 200)

        x, y = self.session.point
        self.cmd("move", x=x + math.cos(heading), y=y + math.sin(heading),
                 speed=1, heading=heading, dt=1)
        self.assertAlmostEqual(self.session.meter_units, 203 / 200 + 1 / 60)
        units = self.session.meter_units
        self.cmd("pause", paused=True)
        self.assertEqual(self.session.meter_units, units)
        self.cmd("pause", paused=False)

        self.at_stop(self.session.destination)
        old_money, fare = self.session.money, self.session.fare
        completed = self.cmd("service")
        self.assertEqual(completed["meter"], 31.1)
        committed_money = self.session.money
        self.assertEqual(committed_money, round(old_money + fare, 1))
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "service", {}), completed)
        self.assertEqual(self.session.money, committed_money)

    def test_street_trip_has_no_phone_booking_charge(self):
        citizen = self.citizen()
        self.cmd("door", citizen=citizen.id)
        self.advance(1.8)
        self.assertEqual(self.session.fare, 29)
        self.assertEqual(self.game.snapshot(self.session)["meter"], 29)

    def test_phone_extras_are_itemized_preserved_and_paid_once(self):
        traits = PassengerTraits(2, "backpack", "bird", True)
        money = self.session.money
        self.phone_pickup(traits)
        state = self.game.snapshot(self.session)
        self.assertEqual(state["extra_fare"], 22)
        self.assertEqual(state["fare_breakdown"], {"luggage": 12, "animal": 5, "booking": 5})
        self.assertEqual(state["traits"], traits.data())
        self.assertEqual(state["meter"], 29)
        self.assertEqual(state["fare"], 51)
        self.assertEqual(state["money"], money)
        self.session.paused = False
        self.session.next_offer = self.session.next_citizen = math.inf
        for _ in range(15):
            state = self.cmd("move", x=self.session.point[0], y=self.session.point[1],
                             speed=0, heading=self.session.heading, dt=4)
        self.assertEqual(state["meter"], 31.1)
        self.assertEqual(state["extra_fare"], 22)
        self.assertEqual(state["fare"], 53.1)
        self.assertEqual(state["money"], money)
        self.at_stop(self.session.destination)
        completed = self.cmd("service")
        self.assertEqual(completed["money"], round(money + 53.1, 1))
        self.assertEqual(completed["boarding"]["traits"], traits.data())
        self.assertEqual(self.game.command(self.session.id, self.session.seq, "service", {}), completed)
        self.assertEqual(self.session.money, round(money + 53.1, 1))

    def test_street_traits_survive_boarding_and_free_equipment_stays_free(self):
        for animal in ("dog", "cat", "bird", ""):
            with self.subTest(animal=animal):
                self.setUp()
                citizen = self.citizen()
                citizen.traits = PassengerTraits(1 if animal else 0, "handbag", animal, True)
                traits = citizen.traits.data()
                self.assertEqual(self.game.snapshot(self.session)["citizens"][0]["traits"], traits)
                state = self.cmd("door", citizen=citizen.id)
                self.assertEqual(state["boarding"]["traits"], traits)
                self.assertEqual(self.session.order.traits, citizen.traits)
                self.advance(2)
                state = self.game.snapshot(self.session)
                extra = 11 if animal else 0
                self.assertEqual(state["extra_fare"], extra)
                self.assertEqual(state["fare"], 29 + extra)
                self.assertEqual(state["fare_breakdown"]["booking"], 0)
                self.assertEqual(state["traits"], traits)

    def test_uncollected_phone_extras_are_not_charged_or_carried_to_next_order(self):
        order = self.session.offers[0]
        order.traits = PassengerTraits(2, "", "dog")
        money = self.session.money
        self.cmd("accept", order=order.id)
        self.cmd("next")
        self.assertEqual(self.session.money, money)
        citizen = self.citizen()
        self.cmd("door", citizen=citizen.id)
        self.advance(2)
        self.assertEqual(self.session.extra_fare, 0)
        self.assertEqual(self.session.fare, 29)

    def test_generated_traits_follow_rates_and_exclusive_categories(self):
        rng = random.Random(914)
        samples = [PassengerTraits.generate(rng) for _ in range(30000)]
        for name, expected, predicate in [
            ("one suitcase", .05, lambda t: t.luggage == 1),
            ("two suitcases", .01, lambda t: t.luggage == 2),
            ("handbag", .20, lambda t: t.bag == "handbag"),
            ("backpack", .20, lambda t: t.bag == "backpack"),
            ("pet", .05, lambda t: t.animal in ("dog", "cat")),
            ("bird", .02, lambda t: t.animal == "bird"),
            ("wheelchair", .03, lambda t: t.wheelchair),
        ]:
            with self.subTest(trait=name):
                self.assertAlmostEqual(sum(map(predicate, samples)) / len(samples), expected, delta=.008)
        self.assertEqual({t.luggage for t in samples}, {0, 1, 2})
        self.assertEqual({t.bag for t in samples}, {"", "handbag", "backpack"})
        self.assertEqual({t.animal for t in samples}, {"", "dog", "cat", "bird"})
        rng = random.Random()
        with patch.object(rng, "random", side_effect=[.005, .1, .06, .01]):
            self.assertEqual(PassengerTraits.generate(rng), PassengerTraits(2, "handbag", "bird", True))
        self.assertTrue(any(t.animal == "dog" for t in samples))
        self.assertTrue(any(t.animal == "cat" for t in samples))

    def test_generated_passengers_are_bilingual_varied_and_seeded(self):
        rng = random.Random(91)
        passengers = [generate_passenger(rng) for _ in range(500)]
        fields = {"name", "zh", "role", "role_zh", "pickup", "pickup_zh", "arrival", "arrival_zh"}
        self.assertTrue(all(set(passenger) == fields and all(passenger.values()) for passenger in passengers))
        for field, minimum in (("name", 100), ("zh", 100), ("role", 12),
                               ("pickup", 12), ("arrival", 12)):
            self.assertGreaterEqual(len({passenger[field] for passenger in passengers}), minimum)
        rng = random.Random(91)
        self.assertEqual(passengers, [generate_passenger(rng) for _ in range(500)])

    def test_stationary_waiting_accumulates_across_updates(self):
        self.phone_pickup()
        self.session.paused = False
        self.session.next_offer = self.session.next_citizen = math.inf
        x, y = self.session.point
        payload = dict(x=x, y=y, speed=0, heading=self.session.heading, dt=4)
        state = self.cmd("move", **{**payload, "dt": .1})
        self.assertEqual(state["meter"], 29)
        for _ in range(14):
            self.cmd("move", **payload)
        state = self.cmd("move", **{**payload, "dt": 3.8})
        self.assertEqual(state["meter"], 29)
        state = self.cmd("move", **{**payload, "dt": .1})
        self.assertAlmostEqual(self.session.meter_units, 1)
        self.assertEqual(state["meter"], 31.1)
        state = self.cmd("move", **{**payload, "dt": .1})
        self.assertEqual(state["meter"], 31.1)
        self.assertEqual(state["fare"], 36.1)
        for _ in range(14):
            self.cmd("move", **payload)
        state = self.cmd("move", **{**payload, "dt": 3.8})
        self.assertEqual(state["meter"], 31.1)
        state = self.cmd("move", **{**payload, "dt": .1})
        self.assertEqual(state["meter"], 33.2)
        self.assertEqual(state["fare"], 38.2)

    def test_meter_ticks_after_driving_700_metres(self):
        self.phone_pickup()
        self.session.paused = False
        self.session.next_offer = self.session.next_citizen = math.inf
        edge = max((e for e in self.game.roads.edges.values() if not e.wrongway), key=lambda e: e.length)
        a = self.game.roads.nodes[edge.a]
        heading = self.game.roads.angle(edge)
        dx, dy = math.cos(heading), math.sin(heading)
        self.session.point = (a[0] + 5 * dx, a[1] + 5 * dy)
        self.session.edge, self.session.heading = edge.id, heading
        self.session.history = (edge.way,)
        pickup = Stop("meter-pickup", "Pickup", "上車", edge.id, self.session.point)
        destination = Stop("meter-destination", "Destination", "落車", edge.id,
                           (a[0] + 705 * dx, a[1] + 705 * dy))
        with patch.object(self.game, "destination_stops", [destination]), \
             patch.object(PassengerTraits, "generate", return_value=PassengerTraits()):
            estimate = self.game.make_order(self.session, pickup).fare
        self.assertEqual(estimate, 36.1)
        for _ in range(21):
            x, y = self.session.point
            state = self.cmd("move", x=x + 32 * dx, y=y + 32 * dy, speed=8, heading=heading, dt=4)
        self.assertAlmostEqual(self.session.meter_distance, 672, places=5)
        self.assertEqual(state["meter"], 29)
        x, y = self.session.point
        state = self.cmd("move", x=x + 28 * dx, y=y + 28 * dy, speed=8, heading=heading, dt=3.5)
        self.assertAlmostEqual(self.session.meter_distance, 700, places=5)
        self.assertEqual(state["meter"], 31.1)
        self.assertEqual(state["fare"], estimate)

    def test_offers_arrive_at_scheduled_times_and_expire_independently(self):
        old = self.session.offers[0]
        old.expires = 50
        self.session.next_offer = 45
        self.advance(44)
        self.assertEqual(len(self.session.offers), 1)
        self.advance(1)
        self.assertEqual(len(self.session.offers), 2)
        self.assertTrue(45 <= self.session.next_offer - self.session.elapsed <= 180)
        self.advance(5)
        self.assertNotIn(old, self.session.offers)
        with self.assertRaisesRegex(RuleError, "no longer available"):
            self.cmd("accept", order=old.id)

    def test_unreachable_scheduled_offer_does_not_reject_or_repeat_movement(self):
        self.session.paused = False
        self.session.next_offer = .1
        self.session.next_citizen = math.inf
        before = self.session.elapsed
        payload = dict(x=self.session.point[0], y=self.session.point[1],
                       heading=self.session.heading, speed=0, dt=.3)
        with patch.object(self.game.roads, "route", return_value=None), self.assertLogs("game", level="WARNING") as logs:
            state = self.cmd("move", **payload)
        self.assertIn("Scheduled passenger offer deferred", logs.output[0])
        self.assertAlmostEqual(state["elapsed"], before + .3)
        self.assertEqual(state["seq"], 1)
        self.assertFalse(state["paused"])
        self.assertTrue(45 <= self.session.next_offer - self.session.elapsed <= 180)
        self.assertEqual(self.game.command(self.session.id, 1, "move", payload), state)
        self.assertAlmostEqual(self.session.elapsed, before + .3)
        self.session.elapsed = self.session.next_offer
        self.game.advance_city(self.session, 0)
        self.assertGreater(len(self.session.offers), 0)

    def test_explicit_trip_failure_and_unexpected_dispatch_errors_still_surface(self):
        with patch.object(self.game.roads, "route", return_value=None):
            with self.assertRaisesRegex(RuleError, "No reachable passenger trip"):
                self.game.make_order(self.session)
        self.session.next_offer = 0
        with patch.object(self.game, "offer", side_effect=RuleError("Unexpected dispatch error")):
            with self.assertRaisesRegex(RuleError, "Unexpected dispatch error"):
                self.game.advance_city(self.session, 0)

    def test_no_arbitrary_offer_cap_and_no_countdowns_in_snapshot(self):
        for _ in range(7):
            self.game.offer(self.session)
        state = self.game.snapshot(self.session)
        self.assertEqual(len(state["offers"]), 8)
        self.assertNotIn("expires", state["offers"][0])
        self.assertNotIn("deadline", state["offers"][0])
        self.assertIn("distance", state["offers"][0])

    def test_phone_pickup_route_is_cached_and_preserved_after_accepting(self):
        order = self.session.offers[0]
        pickup_edge = self.game.stops[order.pickup].edge
        expected = self.game.roads.route(
            self.game.roads.edges[self.session.edge], self.game.roads.edges[pickup_edge],
            self.session.history, self.session.closed,
        )
        order.route_key = None
        with patch.object(self.game.roads, "route", wraps=self.game.roads.route) as search:
            offered = self.game.snapshot(self.session)["offers"][0]
            self.assertEqual(offered["pickup_route"], expected)
            self.game.snapshot(self.session)
            search.assert_called_once()
            accepted = self.cmd("accept", order=order.id)
            self.assertEqual(accepted["route"], offered["pickup_route"])
            self.assertEqual(accepted["accepted_orders"][0]["pickup_route"], accepted["route"])
            search.assert_called_once()

    def test_phone_pickup_route_becomes_unavailable_when_closed(self):
        order = self.session.offers[0]
        self.session.closed = {self.game.roads.edges[self.game.stops[order.pickup].edge].way}
        self.assertIsNone(self.game.snapshot(self.session)["offers"][0]["pickup_route"])

    def test_pause_does_not_advance_city_or_deadlines(self):
        before = self.game.snapshot(self.session)
        self.cmd("pause", paused=True)
        self.cmd("pause", paused=False)
        self.cmd("pause", paused=True)
        after = self.game.snapshot(self.session)
        self.assertEqual(after["elapsed"], before["elapsed"])
        self.assertEqual(after["offers"], before["offers"])
        self.assertEqual(after["citizens"], before["citizens"])

    def test_citizen_snapshot_identifies_its_road_surface(self):
        state = self.game.snapshot(self.session)
        self.assertTrue(state["citizens"])
        for citizen, snapshot in zip(self.session.citizens, state["citizens"]):
            self.assertEqual(snapshot["edge"], self.game.stops[citizen.stop].edge)

    def test_accept_uses_order_id_and_replay_cannot_duplicate(self):
        self.game.offer(self.session)
        chosen = self.session.offers[1]
        response = self.cmd("accept", order=chosen.id)
        self.assertEqual(self.session.order.id, chosen.id)
        self.assertTrue(120 <= chosen.deadline - self.session.elapsed <= 300)
        self.assertEqual(self.game.command(
            self.session.id, self.session.seq, "accept", {"order": chosen.id}), response)
        self.assertEqual(len(self.session.offers), 1)
        with self.assertRaisesRegex(RuleError, "pending"):
            self.cmd("accept", order=self.session.offers[0].id)

    def test_accept_while_driving_wrong_way_routes_via_turnaround(self):
        roads = self.game.roads
        pickup = roads.edges[self.game.stops[self.session.offers[0].pickup].edge]
        edge = next(e for e in roads.edges.values() if e.wrongway and e.length > 30
                    and roads.route(roads.edges[e.id[1:]], pickup, (e.way,), set()))
        self.session.point = roads.nodes[edge.a]
        self.session.edge, self.session.history = edge.id, (edge.way,)
        self.session.heading, self.session.speed = roads.angle(edge), 0
        self.cmd("accept", order=self.session.offers[0].id)
        self.assertEqual(self.session.phase, "pickup")
        self.assertFalse(self.game.snapshot(self.session)["no_route"])

    def test_following_the_route_does_not_search_again(self):
        roads = self.game.roads
        calls = []
        search = roads.route
        roads.route = lambda *args: calls.append(1) or search(*args)
        try:
            self.cmd("accept", order=self.session.offers[0].id)
            accepted_searches = len(calls)
            route = self.session.route
            for edge_id in route[1:6]:
                self.session.edge = edge_id
                self.session.history = roads.history(self.session.history, roads.edges[edge_id].way)
                state = self.game.snapshot(self.session)
                self.assertEqual(state["route"][0], edge_id)
        finally:
            del roads.route
        self.assertEqual(len(calls), accepted_searches)

    def test_phone_customer_waits_at_pickup_then_walks_in(self):
        self.cmd("accept", order=self.session.offers[0].id)
        state = self.game.snapshot(self.session)
        edge = self.game.roads.edges[self.game.stops[self.session.pickup].edge]
        bay = self.game.taxi_bays.get(self.session.pickup)
        if bay:
            self.assertEqual(state["customer"], tuple(bay["sign_point"]))
        else:
            self.assertAlmostEqual(math.dist(state["customer"], state["pickup_point"]),
                                   self.game.roads.radius(edge) + 2)
        self.at_stop(self.session.pickup)
        self.session.paused = False
        response = self.cmd("service")
        self.assertEqual(response["phase"], "boarding")
        self.assertIsNone(response["customer"])
        self.assertEqual(response["boarding"]["point"], state["customer"])
        self.assertTrue(response["destination"])
        with self.assertRaisesRegex(RuleError, "boarding"):
            self.cmd("move", x=self.session.point[0] + 0.2, y=self.session.point[1], speed=1,
                     heading=self.session.heading, dt=0.1)
        self.advance(1.8)
        self.assertEqual(self.session.phase, "onboard")

    def test_phone_customers_use_safe_sidewalks_at_the_pickup(self):
        for _ in range(30):
            order = self.game.make_order(self.session)
            self.session.order = order
            self.game.display_order(self.session, order, "pickup", "accepted")
            point = self.game.snapshot(self.session)["customer"]
            edge = self.game.roads.edges[self.game.stops[order.pickup].edge]
            bay = self.game.taxi_bays.get(order.pickup)
            if bay:
                self.assertEqual(point, tuple(bay["sign_point"]))
                self.assertGreater(project(point, self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b])[1],
                                   self.game.roads.radius(edge) + bay["width"])
                continue
            self.assertTrue(self.game.sidewalks.safe(point, point), (order.pickup, point))
            self.assertTrue(self.game.flyover_clear(point), (order.pickup, point))
            self.assertTrue(any(
                project(point, *path)[1] < 1e-6
                for side, path in self.game.sidewalks.paths(edge) if side == 1
            ), (order.pickup, point))
            centre = project(point, self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b])[0]
            self.assertLess(math.dist(centre, order.pickup_point), 1e-6)

    def test_phone_order_rejects_pickups_without_a_clear_sidewalk(self):
        order = self.game.make_order(self.session)
        stop = self.game.stops[order.pickup]
        edge = self.game.roads.edges[stop.edge]
        with patch.object(self.game, "flyover_clear", return_value=False):
            self.assertIsNone(self.game.phone_customer_point(edge, order.pickup_point))
        with patch.object(self.game, "pickup_stops", [stop]), \
             patch.object(self.game.sidewalks, "paths", return_value=[]):
            with self.assertRaises(NoReachableTrip):
                self.game.make_order(self.session)

    def test_dropoff_stops_the_taxi_at_the_allowed_speed_limit(self):
        self.phone_pickup()
        self.at_stop(self.session.destination)
        self.session.speed = .6
        response = self.cmd("service")
        self.assertEqual(response["speed"], 0)
        self.assertEqual(response["phase"], "complete")
        self.assertTrue(response["boarding"]["alighting"])

    def test_dropoff_stops_the_taxi_when_reversing_slowly(self):
        self.phone_pickup()
        self.at_stop(self.session.destination)
        self.session.speed = -.6
        response = self.cmd("service")
        self.assertEqual(response["speed"], 0)
        self.assertEqual(response["phase"], "complete")

    def test_dropoff_does_not_force_a_stop_outside_the_allowed_conditions(self):
        self.phone_pickup()
        self.at_stop(self.session.destination)
        point, edge = self.session.point, self.session.edge
        other = next(e.id for e in self.game.roads.edges.values()
                     if e.way != self.game.roads.edges[edge].way)
        money, trips = self.session.money, self.session.trips
        for speed, position, road in (
            (.600001, point, edge),
            (-.600001, point, edge),
            (.5, (point[0] + 13.01, point[1]), edge),
            (.5, point, other),
        ):
            with self.subTest(speed=speed, position=position, road=road):
                self.session.speed, self.session.point, self.session.edge = speed, position, road
                with self.assertRaisesRegex(RuleError, "marked roadside point"):
                    self.cmd("service")
                self.assertEqual(self.session.speed, speed)
                self.assertEqual(self.session.phase, "onboard")
                self.assertIsNone(self.session.boarding)
                self.assertEqual((self.session.money, self.session.trips), (money, trips))

    def test_dropoff_plays_alighting_animation_that_holds_the_taxi(self):
        self.phone_pickup()
        self.game.offer(self.session)
        self.cmd("accept", order=self.session.offers[-1].id)
        self.at_stop(self.session.destination)
        self.session.paused = False
        destination = self.game.stops[self.session.destination]
        response = self.cmd("service")
        self.assertEqual(response["phase"], "complete")
        self.assertTrue(response["boarding"]["alighting"])
        point = response["boarding"]["point"]
        left = (math.sin(self.session.heading), -math.cos(self.session.heading))
        self.assertGreater(sum((point[i] - self.session.point[i]) * left[i] for i in (0, 1)), 0)
        with self.assertRaisesRegex(RuleError, "boarding"):
            self.cmd("move", x=self.session.point[0] + 0.2, y=self.session.point[1], speed=1,
                     heading=self.session.heading, dt=0.1)
        self.cmd("next")
        self.assertEqual(self.session.phase, "pickup")
        self.assertIsNotNone(self.session.boarding)
        with self.assertRaisesRegex(RuleError, "getting out"):
            self.cmd("service")
        self.advance(1.8)
        self.assertIsNone(self.session.boarding)
        self.assertEqual(self.session.phase, "pickup")

    def test_dropoff_uses_taxi_left_even_when_facing_against_destination_edge(self):
        self.phone_pickup()
        self.at_stop(self.session.destination)
        self.session.heading += math.pi
        self.session.paused = False
        state = self.cmd("service")
        point = state["boarding"]["point"]
        dx, dy = point[0] - self.session.point[0], point[1] - self.session.point[1]
        self.assertGreater(math.sin(self.session.heading) * dx - math.cos(self.session.heading) * dy, 0)
        self.assertAlmostEqual(math.cos(self.session.heading) * dx + math.sin(self.session.heading) * dy, 0)

    def test_empty_tank_coasts_then_dismisses_passenger_without_fare(self):
        with patch.object(self.game, "stop_valid", return_value=True):
            self.phone_pickup()
        money = self.session.money
        self.session.paused = False
        self.session.fuel = .00001
        edge = self.game.roads.edges[self.session.edge]
        x, y = self.session.point
        heading = self.game.roads.angle(edge)
        state = self.cmd("move", x=x + .1 * math.cos(heading), y=y + .1 * math.sin(heading),
                         heading=heading, speed=.5, dt=.3)
        self.assertEqual(state["fuel"], 0)
        self.assertEqual(state["speed"], .5)
        self.assertEqual(state["money"], money)
        with self.assertRaisesRegex(RuleError, "fuel"):
            self.cmd("service")
        with self.assertRaisesRegex(RuleError, "fuel"):
            self.cmd("next")
        with self.assertRaisesRegex(RuleError, "fuel"):
            self.cmd("move", x=state["x"], y=state["y"], heading=heading, speed=.7, dt=.3)
        self.cmd("pause", paused=True)
        with self.assertRaisesRegex(RuleError, "Stop"):
            self.cmd("recover")
        self.cmd("pause", paused=False)
        state = self.cmd("move", x=state["x"] + .05 * math.cos(heading),
                         y=state["y"] + .05 * math.sin(heading), heading=heading, speed=0, dt=.3)
        self.assertEqual(state["phase"], "available")
        self.assertIsNone(self.session.order)
        self.assertEqual(state["money"], money - 100)
        self.assertEqual(state["trips"], 0)
        self.assertIsNone(state["meter"])
        self.assertTrue(state["boarding"]["alighting"])
        self.cmd("move", x=state["x"], y=state["y"], heading=heading, speed=0, dt=2)
        self.assertEqual(self.session.money, money - 100)
        self.cmd("recover")
        self.assertIsNone(self.session.order)
        self.assertEqual(self.session.fuel, 0)

    def test_empty_tank_without_passenger_has_no_penalty(self):
        self.session.paused = False
        self.session.fuel = 0
        self.session.speed = 1
        money = self.session.money
        x, y = self.session.point
        heading = self.session.heading
        state = self.cmd("move", x=x + .1 * math.cos(heading), y=y + .1 * math.sin(heading),
                         heading=heading, speed=0, dt=.3)
        self.assertEqual(state["money"], money)
        self.assertIsNone(state["boarding"])
        with self.assertRaisesRegex(RuleError, "fuel"):
            self.cmd("door", citizen="any")
        with self.assertRaisesRegex(RuleError, "fuel"):
            self.cmd("service")

    def test_empty_tank_promotes_waiting_order_and_preserves_debt_on_recovery(self):
        with patch.object(self.game, "stop_valid", return_value=True):
            self.phone_pickup()
        pending = copy.deepcopy(self.session.order)
        pending.id = "waiting"
        self.session.queue.append(pending)
        self.session.money = 25
        self.session.fuel = 0
        self.session.paused = False
        x, y = self.session.point
        state = self.cmd("move", x=x, y=y, heading=self.session.heading, speed=0, dt=.3)
        self.assertEqual(state["money"], -75)
        self.assertEqual(state["active_order"], pending.id)
        self.assertEqual(state["phase"], "pickup")
        self.cmd("move", x=x, y=y, heading=self.session.heading, speed=0, dt=2)
        state = self.cmd("recover")
        self.assertEqual(state["money"], -75)

    def test_one_pending_order_during_trip_then_promoted_after_dropoff(self):
        self.phone_pickup()
        active_passenger = self.session.order.passenger.copy()
        self.game.offer(self.session)
        pending = self.session.offers[-1]
        pending_passenger = pending.passenger.copy()
        self.cmd("accept", order=pending.id)
        self.assertEqual(self.session.phase, "onboard")
        self.assertEqual(self.game.snapshot(self.session)["passenger"], active_passenger)
        self.assertEqual(self.game.snapshot(self.session)["accepted_orders"][0]["passenger"], pending_passenger)
        self.assertEqual([o.id for o in self.session.queue], [pending.id])
        self.game.offer(self.session)
        with self.assertRaisesRegex(RuleError, "pending"):
            self.cmd("accept", order=self.session.offers[-1].id)
        self.at_stop(self.session.destination)
        self.cmd("service")
        self.cmd("next")
        self.assertEqual(self.session.order.id, pending.id)
        self.assertEqual(self.session.phase, "pickup")
        self.assertEqual(self.game.snapshot(self.session)["passenger"], pending_passenger)
        self.assertEqual(self.session.queue, [])

    def test_pending_order_cancels_but_onboard_passenger_never_times_out(self):
        self.phone_pickup()
        active = self.session.order
        self.game.offer(self.session)
        self.cmd("accept", order=self.session.offers[-1].id)
        pending = self.session.queue[0]
        self.session.next_offer = math.inf
        self.advance(pending.deadline - self.session.elapsed)
        self.assertEqual(self.session.queue, [])
        self.assertIs(self.session.order, active)
        self.assertEqual(self.session.phase, "onboard")
        self.assertEqual(self.game.snapshot(self.session)["cancelled_orders"], 1)

    def test_active_phone_pickup_cancels_at_deadline_without_penalty(self):
        self.cmd("accept")
        money = self.session.money
        self.session.next_offer = math.inf
        self.advance(self.session.order.deadline - self.session.elapsed)
        self.assertIsNone(self.session.order)
        self.assertEqual(self.session.phase, "available")
        self.assertEqual(self.session.money, money)
        self.assertEqual(self.session.cancelled_orders, 1)

    def test_street_boarding_hides_destination_then_reveals_it_and_is_idempotent(self):
        citizen = self.citizen()
        passenger = citizen.passenger.copy()
        visible_passenger = self.game.snapshot(self.session)["citizens"][0]["passenger"]
        self.assertEqual(visible_passenger, {key: passenger[key] for key in ("name", "zh", "role", "role_zh")})
        response = self.cmd("door", citizen=citizen.id)
        self.assertEqual(response["passenger"], passenger)
        self.assertEqual(response["phase"], "boarding")
        self.assertEqual(response["destination"], "")
        self.assertIsNone(response["destination_point"])
        self.assertIsNone(response["route"])
        self.assertEqual(response["order_source"], "street")
        self.assertEqual(self.session.citizens, [])
        self.assertEqual(self.game.command(
            self.session.id, self.session.seq, "door", {"citizen": citizen.id}), response)
        with self.assertRaisesRegex(RuleError, "marked roadside"):
            self.cmd("service")
        self.advance(1.7)
        self.assertEqual(self.session.phase, "boarding")
        self.advance(0.1)
        state = self.game.snapshot(self.session)
        self.assertEqual(state["phase"], "onboard")
        self.assertEqual(state["passenger"], passenger)
        self.assertTrue(state["destination"])
        self.assertEqual(state["destination_point"], self.session.order.destination_point)
        self.assertIsNone(state["boarding"])

    def test_cannot_drive_or_recover_while_boarding(self):
        citizen = self.citizen()
        self.cmd("door", citizen=citizen.id)
        x, y = self.session.point
        with self.assertRaisesRegex(RuleError, "boarding"):
            self.cmd("move", x=x + 0.2, y=y, speed=1, heading=self.session.heading, dt=0.1)
        with self.assertRaisesRegex(RuleError, "boarding"):
            self.cmd("recover")
        self.cmd("move", x=x, y=y, speed=0, heading=self.session.heading, dt=2)
        self.assertEqual(self.session.phase, "onboard")

    def test_street_pickup_holds_phone_order_and_original_deadline(self):
        self.cmd("accept")
        phone = self.session.order
        phone_passenger = phone.passenger.copy()
        deadline = phone.deadline
        citizen = self.citizen()
        state = self.cmd("door", citizen=citizen.id)
        self.assertEqual(state["passenger"], citizen.passenger)
        self.assertEqual(state["accepted_orders"][0]["passenger"], phone_passenger)
        self.assertEqual(self.session.queue, [phone])
        self.assertEqual(phone.deadline, deadline)
        self.advance(2)
        self.at_stop(self.session.destination)
        self.cmd("service")
        self.cmd("next")
        self.assertIs(self.session.order, phone)
        self.assertEqual(self.game.snapshot(self.session)["passenger"], phone_passenger)
        self.assertEqual(phone.deadline, deadline)

    def test_door_requires_hailing_stopped_same_road_and_empty_taxi(self):
        citizen = self.citizen(hailing=False)
        with self.assertRaisesRegex(RuleError, "hailing"):
            self.cmd("door", citizen=citizen.id)
        citizen.hailing = True
        self.session.speed = 2
        with self.assertRaisesRegex(RuleError, "Stop beside"):
            self.cmd("door", citizen=citizen.id)
        self.session.speed = 0
        self.at_stop("mongkok")
        with self.assertRaisesRegex(RuleError, "same road"):
            self.cmd("door", citizen=citizen.id)
        self.at_stop("depot")
        self.cmd("door", citizen=citizen.id)
        self.advance(2)
        with self.assertRaisesRegex(RuleError, "current passenger"):
            self.cmd("door", citizen=citizen.id)

    def test_rival_claim_is_stable_and_blocks_player_pickup(self):
        citizen, taxi = self.rival_hail_fixture()
        second = copy.deepcopy(taxi)
        second.id = "rival-b"
        self.session.rival_taxis[second.id] = second
        old_point = taxi.point
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.rival_claim_hails(self.session, 17)
            self.game.rival_claim_hails(self.session, 17)
            self.assertEqual(citizen.claimed_by, "rival-a")
            self.assertEqual(citizen.claim_tick, 17)
            self.assertEqual(taxi.citizen_id, citizen.id)
            self.assertIsNone(second.citizen_id)
            self.assertEqual(taxi.point, old_point)
            self.assertTrue(self.game.snapshot(self.session)["citizens"][0]["claimed"])
            with self.assertRaisesRegex(RuleError, "committed"):
                self.cmd("door", citizen=citizen.id)

    def test_rivals_claim_alternative_hails_in_the_same_tick(self):
        citizen, taxi = self.rival_hail_fixture()
        alternative = copy.deepcopy(citizen)
        alternative.id = "street-rider-z"
        second = copy.deepcopy(taxi)
        second.id = "rival-b"
        self.session.citizens = [alternative, citizen]
        self.session.rival_taxis = {second.id: second, taxi.id: taxi}

        self.game.rival_claim_hails(self.session, 17)
        self.assertEqual((citizen.claimed_by, citizen.claim_tick), ("rival-a", 17))
        self.assertEqual((alternative.claimed_by, alternative.claim_tick), ("rival-b", 17))
        self.assertEqual((taxi.citizen_id, second.citizen_id), (citizen.id, alternative.id))
        self.game.rival_claim_hails(self.session, 17)
        self.assertEqual((taxi.citizen_id, second.citizen_id), (citizen.id, alternative.id))

    def test_rival_does_not_claim_hail_after_its_expiration_tick(self):
        citizen, taxi = self.rival_hail_fixture()
        citizen.hail_until = 1
        self.game.rival_claim_hails(self.session, 60)
        self.assertIsNone(citizen.claimed_by)
        self.assertIsNone(taxi.citizen_id)

    def test_phone_order_prevents_rival_claim_and_releases_existing_claim(self):
        citizen, taxi = self.rival_hail_fixture()
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.session.phase = "pickup"
            self.game.rival_claim_hails(self.session, 17)
            self.assertIsNone(citizen.claimed_by)
            self.session.phase = "available"
            self.game.rival_claim_hails(self.session, 18)
            self.assertEqual(citizen.claimed_by, taxi.id)
            self.session.phase = "pickup"
            self.session.elapsed = .1
            self.game.advance_rival_taxis(self.session, .1)
        self.assertIsNone(citizen.claimed_by)
        self.assertIsNone(taxi.citizen_id)

    def test_rival_boarding_survives_hail_expiry_without_moving_taxi(self):
        citizen, taxi = self.rival_hail_fixture()
        edge = self.game.roads.edges[taxi.edge]
        self.session.point = (10_000, 10_000)
        self.session.next_offer = self.session.next_citizen = math.inf
        self.session.offers = []
        citizen.hail_until = .25
        citizen.cell = (12345, 12345)
        self.session.citizen_cells[citizen.cell] = [citizen]
        history = (987654321, edge.way)
        plan = {
            "route": [edge.id], "fraction": .5, "target_fraction": .95,
            "point": self.game.rival_lane_point(edge, .95),
        }
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(
                self.game, "rival_destination",
                return_value=(self.game.stops["depot"], plan),
            ) as destination,
            patch.object(self.game, "rival_motion_clear", return_value=False),
        ):
            self.game.rival_claim_hails(self.session, 0)
            taxi.fraction = taxi.target_fraction
            taxi.point = self.game.rival_lane_point(edge, taxi.fraction)
            taxi.history = history
            self.session.elapsed = .1
            self.game.advance_city(self.session, .1)
            self.assertEqual(taxi.phase, "hail_boarding")
            boarding_until = taxi.boarding_until
            position, fraction = taxi.point, taxi.fraction
            self.session.elapsed = .5
            self.game.advance_city(self.session, .4)
            self.assertEqual(taxi.phase, "hail_boarding")
            self.assertTrue(citizen.hailing)
            self.assertEqual(citizen.claimed_by, taxi.id)
            self.session.elapsed = boarding_until + .1
            self.game.advance_city(self.session, self.session.elapsed - .5)
        self.assertEqual(taxi.phase, "occupied")
        self.assertEqual((taxi.point, taxi.fraction, taxi.history), (position, fraction, history))
        self.assertEqual(taxi.passenger_count, 1)
        self.assertIsNone(taxi.citizen_id)
        self.assertNotIn(citizen, self.session.citizens)
        self.assertIsNone(self.session.citizen_cells[citizen.cell][0])
        destination.assert_called_once_with(self.session, edge, position, history, self.game.stops[citizen.stop])

    def test_rival_does_not_board_passenger_who_moves_away(self):
        citizen, taxi = self.rival_hail_fixture()
        edge = self.game.roads.edges[taxi.edge]
        self.session.point = (10_000, 10_000)
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(self.game, "rival_choose_empty_target"),
            patch.object(
                self.game, "rival_destination",
                return_value=(self.game.stops["depot"], {
                    "route": [edge.id], "fraction": .5, "target_fraction": .95,
                    "point": self.game.rival_lane_point(edge, .95),
                }),
            ) as destination,
        ):
            self.game.rival_claim_hails(self.session, 17)
            taxi.fraction = taxi.target_fraction
            taxi.point = self.game.rival_lane_point(edge, taxi.fraction)
            position = taxi.point
            self.session.elapsed = .1
            self.game.advance_rival_taxis(self.session, .1)
            self.assertEqual(taxi.phase, "hail_boarding")
            citizen.path = ((position[0] + 50, position[1]), (position[0] + 51, position[1]))
            citizen.distance = 0
            self.session.elapsed = taxi.boarding_until + .1
            self.game.advance_rival_taxis(self.session, .1)
        self.assertIn(citizen, self.session.citizens)
        self.assertIsNone(citizen.claimed_by)
        self.assertIsNone(taxi.citizen_id)
        self.assertEqual(taxi.point, position)
        self.assertEqual(taxi.passenger_count, 0)
        destination.assert_not_called()

    def test_rival_skips_unreachable_hail_and_claims_alternative(self):
        citizen, taxi = self.rival_hail_fixture()
        alternative = copy.deepcopy(citizen)
        alternative.id = "street-rider-z"
        self.session.citizens.append(alternative)
        self.session.point = (10_000, 10_000)
        edge = self.game.roads.edges[taxi.edge]
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(self.game, "rival_stand_destination", return_value=None),
            patch.object(self.game, "rival_destination", return_value=None),
        ):
            self.game.rival_claim_hails(self.session, 0)
            taxi.fraction = taxi.target_fraction
            taxi.point = self.game.rival_lane_point(edge, taxi.fraction)
            taxi.phase = "hail_boarding"
            taxi.boarding_until = .1
            self.session.elapsed = .2
            self.game.advance_rival_taxis(self.session, .1)
            self.assertIn(citizen, self.session.citizens)
            self.assertIsNone(citizen.claimed_by)
            self.assertEqual(alternative.claimed_by, taxi.id)
            self.assertEqual(taxi.citizen_id, alternative.id)
            taxi.boarding_until = .3
            self.session.elapsed = .4
            self.game.advance_rival_taxis(self.session, .1)
            self.assertIsNone(citizen.claimed_by)
            self.assertIsNone(alternative.claimed_by)
            self.session.elapsed = 1
            self.game.advance_rival_taxis(self.session, .1)
            self.assertIsNone(citizen.claimed_by)
            self.assertIsNone(alternative.claimed_by)
            self.session.elapsed = 5.3
            self.game.advance_rival_taxis(self.session, .1)
        self.assertEqual(citizen.claimed_by, taxi.id)

    def test_rival_retries_unreachable_hail_after_cooldown(self):
        citizen, taxi = self.rival_hail_fixture()
        self.session.point = (10_000, 10_000)
        edge = self.game.roads.edges[taxi.edge]
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(self.game, "rival_stand_destination", return_value=None),
            patch.object(self.game, "rival_destination", return_value=None) as destination,
        ):
            self.game.rival_claim_hails(self.session, 0)
            taxi.fraction = taxi.target_fraction
            taxi.point = self.game.rival_lane_point(edge, taxi.fraction)
            taxi.phase = "hail_boarding"
            taxi.boarding_until = .1
            self.session.elapsed = .2
            self.game.advance_rival_taxis(self.session, .1)
            self.assertIsNone(citizen.claimed_by)
            self.assertEqual(destination.call_count, 2)
            self.session.elapsed = 1
            self.game.advance_rival_taxis(self.session, .1)
            self.assertIsNone(citizen.claimed_by)
            self.assertEqual(destination.call_count, 2)
            self.session.paused = True
            self.game.advance_rival_taxis(self.session, 100)
            self.assertIsNone(citizen.claimed_by)
            self.assertEqual(destination.call_count, 2)
            self.session.paused = False
            self.session.elapsed = 5.3
            self.game.advance_rival_taxis(self.session, .1)
        self.assertEqual(citizen.claimed_by, taxi.id)

    def test_streaming_out_a_claimed_citizen_releases_the_claim(self):
        original_point = self.session.point
        citizen, taxi = self.rival_hail_fixture()
        cell = next(iter(self.session.active_citizen_cells))
        citizen.cell = cell
        self.session.citizen_cells[cell][0] = citizen
        with patch.object(self.game, "rival_choose_empty_target"):
            self.game.rival_claim_hails(self.session, 17)
            self.assertEqual(citizen.claimed_by, taxi.id)
            self.session.point = (100_000, 100_000)
            self.game.sync_citizens(self.session)
            self.assertNotIn(citizen, self.session.citizens)
            self.assertIs(self.session.citizen_cells[cell][0], citizen)
            self.assertIsNone(citizen.claimed_by)
            self.assertIsNone(citizen.claim_tick)
            self.assertIsNone(taxi.citizen_id)
            self.session.point = original_point
            self.session.elapsed += 1
            self.game.sync_citizens(self.session)
        self.assertIn(citizen, self.session.citizens)
        self.assertIsNone(citizen.claimed_by)

    def test_streaming_defers_an_occupied_cell_and_preserves_resident_time(self):
        citizen, taxi = self.rival_hail_fixture()
        cell = next(iter(self.session.active_citizen_cells))
        center = ((cell[0] + .5) * CITIZEN_CELL_SIZE, (cell[1] + .5) * CITIZEN_CELL_SIZE)
        taxi.point = center
        residents = []
        for index in range(4 + sum(cell) % 2):
            resident = copy.deepcopy(citizen)
            resident.id = f"resident-{index}"
            point = center if index == 0 else (center[0] + 30 + index * 5, center[1])
            resident.path = (point, (point[0] + 100, point[1]))
            resident.distance, resident.direction, resident.path_length = 0, 1, 100
            resident.speed, resident.walk_link = 1, None
            resident.hailing = index == 0
            resident.hail_until = 100 if resident.hailing else None
            resident.cell = cell
            residents.append(resident)
        self.session.point = center
        self.session.citizens = []
        self.session.active_citizen_cells.clear()
        self.session.citizen_cells = {cell: residents}
        self.session.citizen_cell_updated = {cell: 0}
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(self.game.sidewalks, "citizen_cells", {cell: self.game.sidewalks.citizen_cells[cell]}),
            patch.object(self.game.sidewalks, "popular_citizen_cells", {}),
        ):
            for elapsed in (10, 11):
                self.session.elapsed = elapsed
                self.game.sync_citizens(self.session)
                self.assertNotIn(cell, self.session.active_citizen_cells)
                self.assertEqual(self.session.citizens, [])
                self.assertEqual(residents[1].distance, elapsed)
            self.session.point = (100_000, 100_000)
            self.session.elapsed = 12
            self.game.sync_citizens(self.session)
            self.session.point = center
            self.session.elapsed = 13
            self.game.sync_citizens(self.session)
            self.assertNotIn(cell, self.session.active_citizen_cells)
            self.assertEqual(residents[1].distance, 13)
            self.session.rival_taxis.clear()
            self.session.elapsed = 14
            self.game.sync_citizens(self.session)
            self.assertIn(cell, self.session.active_citizen_cells)
            self.assertEqual(self.session.citizens, residents)
            self.assertEqual(residents[1].distance, 14)
            self.game.sync_citizens(self.session)
        self.assertEqual(self.session.citizens, residents)

    def test_deferred_new_citizens_are_not_rerolled_on_retry(self):
        citizen, taxi = self.rival_hail_fixture()
        cell = next(iter(self.session.active_citizen_cells))
        center = ((cell[0] + .5) * CITIZEN_CELL_SIZE, (cell[1] + .5) * CITIZEN_CELL_SIZE)
        taxi.point = center
        self.session.point = center
        self.session.citizens = []
        self.session.active_citizen_cells.clear()
        self.session.citizen_cells.clear()
        self.session.citizen_cell_updated.clear()
        self.session.elapsed = 0
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        spawn = self.game.spawn_citizen

        def place_resident(session, paths):
            resident = spawn(session, paths)
            point = center if len(session.citizens) == 1 else (center[0] + 40 + len(session.citizens), center[1])
            resident.stop = citizen.stop
            resident.path = (point, (point[0] + 100, point[1]))
            resident.distance, resident.path_length, resident.speed, resident.walk_link = 0, 100, 0, None
            return resident

        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(self.game.sidewalks, "citizen_cells", {cell: self.game.sidewalks.citizen_cells[cell]}),
            patch.object(self.game.sidewalks, "popular_citizen_cells", {}),
            patch.object(self.game, "spawn_citizen", side_effect=place_resident) as mocked_spawn,
        ):
            self.game.sync_citizens(self.session)
            residents = list(self.session.citizen_cells[cell])
            self.assertEqual(self.session.citizens, [])
            self.session.elapsed = .5
            self.game.sync_citizens(self.session)
            self.assertEqual(mocked_spawn.call_count, len(residents))
            self.session.rival_taxis.clear()
            self.session.elapsed = 1
            self.game.sync_citizens(self.session)
        self.assertEqual(self.session.citizens, residents)

    def test_streaming_waits_for_stand_queue_taxi_while_paused(self):
        bay = next(bay for bay in self.game.taxi_bays.values()
                   if self.session.taxi_queues[bay["id"]].taxis)
        queue = self.session.taxi_queues[bay["id"]]
        pose = queue.poses(bay)[0]
        point = tuple(pose["point"])
        cell = min(self.game.sidewalks.citizen_cells,
                   key=lambda key: math.dist(point, ((key[0] + .5) * CITIZEN_CELL_SIZE,
                                                    (key[1] + .5) * CITIZEN_CELL_SIZE)))
        citizen = self.citizen()
        citizen.stop = bay["id"]
        citizen.path = (point, (point[0] + 10, point[1]))
        citizen.path_length, citizen.distance, citizen.speed = 10, 0, 0
        citizen.hail_until, citizen.cell = 100, cell
        residents = [copy.deepcopy(citizen) for _ in range(4 + sum(cell) % 2)]
        for index, resident in enumerate(residents):
            resident.id = f"stand-resident-{index}"
        self.session.point, self.session.paused = point, True
        self.session.citizens = []
        self.session.active_citizen_cells.clear()
        self.session.citizen_cells = {cell: residents}
        self.session.citizen_cell_updated = {cell: self.session.elapsed}
        self.session.rival_taxis.clear()
        for key, other in self.session.taxi_queues.items():
            if key != bay["id"]:
                other.taxis.clear()
                other.departing = other.boarding = None
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(self.game.sidewalks, "citizen_cells", {cell: self.game.sidewalks.citizen_cells[cell]}),
            patch.object(self.game.sidewalks, "popular_citizen_cells", {}),
        ):
            self.game.sync_citizens(self.session)
            self.assertNotIn(cell, self.session.active_citizen_cells)
            self.assertEqual(self.session.citizens, [])
            queue.taxis.clear()
            queue.departing = None
            self.game.sync_citizens(self.session)
        self.assertEqual(self.session.citizens, residents)

    def test_rival_stand_trip_consumes_one_group_and_keeps_taxi_identity(self):
        bay = next(
            bay for bay in self.game.taxi_bays.values()
            if self.session.stand_queues[bay["id"]].ready
            and self.session.taxi_queues[bay["id"]].taxis
        )
        queue = self.session.taxi_queues[bay["id"]]
        for key, other in self.session.taxi_queues.items():
            if key != bay["id"]:
                other.taxis.clear()
        passengers = self.session.stand_queues[bay["id"]]
        before = len(passengers.groups)
        taxi_id = queue.taxis[0]["id"]
        edge = self.game.roads.edges[bay["edge"]]
        plan = {
            "route": [edge.id], "fraction": .8, "target_fraction": .9,
            "point": self.game.rival_lane_point(edge, .9),
        }
        self.session.paused = False
        self.session.elapsed = 10.1
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(
                self.game, "rival_destination",
                return_value=(self.game.stops["depot"], plan),
            ),
        ):
            self.game.advance_taxi_queues(self.session, 10.1)
            self.assertEqual(len(passengers.groups), before - 1)
            self.assertEqual(queue.boarding["taxi_id"], taxi_id)
            self.assertIn(taxi_id, self.session.rival_trips)
            self.session.elapsed = queue.boarding["ends"] + 22
            self.game.advance_taxi_queues(self.session, self.session.elapsed - 10.1)
        self.assertNotIn(taxi_id, self.session.rival_trips)
        self.assertIn(taxi_id, self.session.rival_taxis)

    def test_unreachable_rival_stand_trip_keeps_waiting_group(self):
        bay = next(
            bay for bay in self.game.taxi_bays.values()
            if self.session.stand_queues[bay["id"]].ready
            and self.session.taxi_queues[bay["id"]].taxis
        )
        for key, queue in self.session.taxi_queues.items():
            if key != bay["id"]:
                queue.taxis.clear()
        passengers = self.session.stand_queues[bay["id"]]
        before = list(passengers.groups)
        self.session.paused = False
        self.session.elapsed = 10.1
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(self.game, "rival_destination", return_value=None),
        ):
            self.game.advance_taxi_queues(self.session, 10.1)
        self.assertEqual(passengers.groups, before)
        self.assertIsNone(self.session.taxi_queues[bay["id"]].boarding)
        self.assertFalse(self.session.rival_trips)

    def test_departing_stand_taxi_yields_to_rival_and_keeps_trip(self):
        bay = next(bay for bay in self.game.taxi_bays.values() if bay["capacity"] > 1)
        edge = self.game.roads.edges[bay["edge"]]
        dx = bay["exit"][0] - bay["point"][0]
        dy = bay["exit"][1] - bay["point"][1]
        length = math.hypot(dx, dy)
        dx, dy = dx / length, dy / length
        heading = math.atan2(dy, dx)
        fraction = project(bay["exit"], self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b])[2]
        for remaining in (.1, 5):
            with self.subTest(remaining=remaining):
                for queue in self.session.taxi_queues.values():
                    queue.taxis.clear()
                    queue.departing = queue.boarding = None
                queue = self.session.taxi_queues[bay["id"]]
                start = (bay["exit"][0] - dx * remaining, bay["exit"][1] - dy * remaining)
                candidate = (
                    start[0] + dx * min(remaining, .15),
                    start[1] + dy * min(remaining, .15),
                )
                obstacle = (candidate[0] + dx * 2.71, candidate[1] + dy * 2.71)
                queue.departing = {"id": "stand-taxi", "point": list(start), "heading": heading}
                plan = {
                    "route": [edge.id], "fraction": fraction, "target_fraction": .9,
                    "point": self.game.rival_lane_point(edge, .9),
                }
                self.session.rival_trips = {
                    "stand-taxi": {"stop": self.game.stops["depot"], "plan": plan, "passengers": [{}]},
                }
                blocker = RivalTaxi(
                    "blocker", edge.id, obstacle, heading, fraction, (edge.way,),
                    "depot", obstacle, [edge.id], fraction, phase="hail_boarding",
                )
                self.session.rival_taxis = {blocker.id: blocker}
                self.session.citizens = []
                self.session.point = (10_000, 10_000)
                self.session.paused = False
                self.session.elapsed = .1
                with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
                    self.game.advance_taxi_queues(self.session, .1)
                    self.assertEqual(queue.departing["point"], list(start))
                    self.assertIn("stand-taxi", self.session.rival_trips)
                    del self.session.rival_taxis[blocker.id]
                    self.session.elapsed += .1
                    self.game.advance_taxi_queues(self.session, .1)
                if remaining <= .15:
                    self.assertIsNone(queue.departing)
                    self.assertIn("stand-taxi", self.session.rival_taxis)
                    self.assertNotIn("stand-taxi", self.session.rival_trips)
                else:
                    self.assertNotEqual(queue.departing["point"], list(start))
                    self.assertIn("stand-taxi", self.session.rival_trips)

    def test_stand_queue_taxi_yields_to_nearby_rival(self):
        bay = next(bay for bay in self.game.taxi_bays.values() if bay["capacity"] > 1)
        edge = self.game.roads.edges[bay["edge"]]
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        queue = self.session.taxi_queues[bay["id"]]
        queue.taxis.append({"id": "queued-taxi", "distance": 2})
        dx, dy = math.cos(bay["heading"]), math.sin(bay["heading"])
        candidate = (bay["point"][0] - dx * 1.85, bay["point"][1] - dy * 1.85)
        obstacle = (candidate[0] + dx * 2.71, candidate[1] + dy * 2.71)
        blocker = RivalTaxi(
            "blocker", edge.id, obstacle, bay["heading"], .5, (edge.way,),
            "depot", obstacle, [edge.id], .5, phase="hail_boarding",
        )
        self.session.rival_taxis = {blocker.id: blocker}
        self.session.citizens = []
        self.session.point = (10_000, 10_000)
        self.session.paused = False
        self.session.elapsed = .1
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_taxi_queues(self.session, .1)
            self.assertEqual(queue.taxis[0]["distance"], 2)
            del self.session.rival_taxis[blocker.id]
            self.session.elapsed += .1
            self.game.advance_taxi_queues(self.session, .1)
        self.assertAlmostEqual(queue.taxis[0]["distance"], 1.85)

    def test_stand_queue_taxi_yields_to_nearby_pedestrian(self):
        citizen, _ = self.rival_hail_fixture()
        bay = next(bay for bay in self.game.taxi_bays.values() if bay["capacity"] > 1)
        edge = self.game.roads.edges[bay["edge"]]
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        for passengers in self.session.stand_queues.values():
            passengers.groups.clear()
            passengers.next_arrival = None
        queue = self.session.taxi_queues[bay["id"]]
        queue.taxis.append({"id": "queued-taxi", "distance": 2})
        dx, dy = math.cos(bay["heading"]), math.sin(bay["heading"])
        candidate = (bay["point"][0] - dx * 1.85, bay["point"][1] - dy * 1.85)
        pedestrian = (candidate[0] + dx * 1.75, candidate[1] + dy * 1.75)
        citizen.stop = bay["id"]
        citizen.path = (pedestrian, (pedestrian[0] - dy, pedestrian[1] + dx))
        citizen.distance, citizen.speed, citizen.hailing = 0, 0, False
        self.session.rival_taxis = {}
        self.session.point = (10_000, 10_000)
        self.session.edge = edge.id
        self.session.elapsed = .1
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_taxi_queues(self.session, .1)
            self.assertEqual(queue.taxis[0]["distance"], 2)
            self.session.citizens.clear()
            self.session.elapsed += .1
            self.game.advance_taxi_queues(self.session, .1)
        self.assertAlmostEqual(queue.taxis[0]["distance"], 1.85)

    def test_rival_taxi_enters_stand_before_rejoining_queue(self):
        bay = next(iter(self.game.taxi_bays.values()))
        queue = self.session.taxi_queues[bay["id"]]
        queue.player = False
        queue.taxis.clear()
        queue.departing = None
        self.session.citizens = []
        for passengers in self.session.stand_queues.values():
            passengers.groups.clear()
            passengers.next_arrival = None
        edge = self.game.roads.edges[bay["edge"]]
        target = self.game.rival_queue_point(self.session, bay)
        fraction = project(target, self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b])[2]
        taxi = RivalTaxi(
            "returning-taxi", edge.id, self.game.rival_lane_point(edge, fraction),
            self.game.roads.angle(edge), fraction, (edge.way,), bay["id"], target,
            [edge.id], fraction, phase="stand",
        )
        self.session.rival_taxis = {taxi.id: taxi}
        self.session.paused = False
        self.session.elapsed = 3
        self.session.point = (10_000, 10_000)
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_rival_taxis(self.session, 3)
        self.assertNotIn(taxi.id, self.session.rival_taxis)
        self.assertEqual(queue.taxis[0]["id"], taxi.id)

    def test_returning_rival_yields_to_player_at_stand_entry(self):
        bay = next(iter(self.game.taxi_bays.values()))
        queue = self.session.taxi_queues[bay["id"]]
        queue.player = False
        queue.taxis.clear()
        queue.departing = None
        edge = self.game.roads.edges[bay["edge"]]
        target = self.game.rival_queue_point(self.session, bay)
        dx, dy = math.cos(bay["heading"]), math.sin(bay["heading"])
        start = (target[0] - dx * .3, target[1] - dy * .3)
        fraction = project(target, self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b])[2]
        taxi = RivalTaxi(
            "returning-taxi", edge.id, start, bay["heading"], fraction, (edge.way,),
            bay["id"], target, [edge.id], fraction, phase="stand_entry",
        )
        self.session.rival_taxis = {taxi.id: taxi}
        self.session.citizens = []
        self.session.paused = False
        self.session.elapsed = .1
        self.session.point = (target[0] + dx * 2.7, target[1] + dy * 2.7)
        self.session.edge, self.session.heading = edge.id, bay["heading"]
        player = [{"edge": edge.id, "point": self.session.point, "heading": self.session.heading}]
        self.assertTrue(self.game.taxi_queue_clear(start, bay["heading"], edge, player))
        self.assertFalse(self.game.taxi_queue_clear(target, bay["heading"], edge, player))
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_rival_taxis(self.session, .1)
            self.assertIn(taxi.id, self.session.rival_taxis)
            self.assertEqual(taxi.point, start)
            self.assertEqual(queue.taxis, [])
            self.session.point = (10_000, 10_000)
            self.game.advance_rival_taxis(self.session, .1)
        self.assertNotIn(taxi.id, self.session.rival_taxis)
        self.assertEqual(queue.taxis[0]["id"], taxi.id)

    def test_returning_rival_checks_rotation_into_queue(self):
        bay = next(bay for bay in self.game.taxi_bays.values() if bay["capacity"] > 1)
        queue = self.session.taxi_queues[bay["id"]]
        queue.player = False
        queue.taxis.clear()
        queue.departing = None
        for passengers in self.session.stand_queues.values():
            passengers.groups.clear()
            passengers.next_arrival = None
        edge = self.game.roads.edges[bay["edge"]]
        target = self.game.rival_queue_point(self.session, bay)
        approach = bay["heading"] - math.pi / 2
        start = (target[0] - math.cos(approach) * .3, target[1] - math.sin(approach) * .3)
        fraction = project(target, self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b])[2]
        taxi = RivalTaxi(
            "returning-taxi", edge.id, start, approach, fraction, (edge.way,),
            bay["id"], target, [edge.id], fraction, phase="stand_entry",
        )
        self.session.rival_taxis = {taxi.id: taxi}
        self.session.citizens = []
        self.session.paused = False
        self.session.elapsed = .1
        self.session.point = (
            target[0] + math.cos(bay["heading"]) * 1.8,
            target[1] + math.sin(bay["heading"]) * 1.8,
        )
        self.session.edge, self.session.heading = edge.id, approach
        player = [{"edge": edge.id, "point": self.session.point, "heading": approach}]
        self.assertTrue(self.game.taxi_queue_clear(target, approach, edge, player))
        self.assertFalse(self.game.taxi_queue_clear(target, bay["heading"], edge, player))
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_rival_taxis(self.session, .1)
            self.assertIn(taxi.id, self.session.rival_taxis)
            self.assertEqual(taxi.point, start)
            self.session.point = (10_000, 10_000)
            self.game.advance_rival_taxis(self.session, .1)
        self.assertNotIn(taxi.id, self.session.rival_taxis)
        self.assertEqual(queue.taxis[0]["id"], taxi.id)

    def test_rival_taxi_drives_on_left_of_directed_road(self):
        _, taxi = self.rival_hail_fixture()
        self.session.citizens = []
        self.session.point = (10_000, 10_000)
        self.session.elapsed = 1
        edge = self.game.roads.edges[taxi.edge]
        initial_fraction = taxi.fraction
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_rival_taxis(self.session, 1)
        self.assertGreater(taxi.fraction, initial_fraction)
        a, b = self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b]
        dx, dy = b[0] - a[0], b[1] - a[1]
        self.assertLess(dx * (taxi.point[1] - a[1]) - dy * (taxi.point[0] - a[0]), 0)

    def test_rival_yields_to_player_and_taxi_on_opposite_edge(self):
        edge = next(
            edge for edge in self.game.street_edges
            if edge.length > 30 and any(
                other.a == edge.b and other.b == edge.a and other.way == edge.way
                for other in self.game.roads.outgoing.get(edge.b, ())
            )
        )
        reverse = next(
            other for other in self.game.roads.outgoing[edge.b]
            if other.a == edge.b and other.b == edge.a and other.way == edge.way
        )
        heading = self.game.roads.angle(edge)
        dx, dy = math.cos(heading), math.sin(heading)
        start = self.game.rival_lane_point(edge, .5)
        obstacle = (start[0] + dx * 2.9, start[1] + dy * 2.9)
        for blocker in ("player", "rival"):
            with self.subTest(blocker=blocker):
                taxi = RivalTaxi(
                    "moving-rival", edge.id, start, heading, .5, (edge.way,),
                    "depot", self.game.rival_lane_point(edge, .9), [edge.id], .9,
                    phase="cruising", speed=9,
                )
                self.session.rival_taxis = {taxi.id: taxi}
                self.session.citizens = []
                self.session.paused = False
                self.session.elapsed = .1
                self.session.edge, self.session.heading = reverse.id, heading
                self.session.point = obstacle if blocker == "player" else (10_000, 10_000)
                if blocker == "rival":
                    other = RivalTaxi(
                        "parked-rival", reverse.id, obstacle, heading, .5, (reverse.way,),
                        "depot", obstacle, [reverse.id], .5, phase="hail_boarding",
                    )
                    self.session.rival_taxis[other.id] = other
                with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
                    self.game.advance_rival_taxis(self.session, .1)
                    self.assertEqual(taxi.point, start)
                    self.assertEqual(taxi.speed, 0)
                    self.session.point = (10_000, 10_000)
                    self.session.rival_taxis.pop("parked-rival", None)
                    self.game.advance_rival_taxis(self.session, .1)
                self.assertGreater(taxi.fraction, .5)

    def test_rival_yields_to_active_pedestrian_on_its_road(self):
        citizen, taxi = self.rival_hail_fixture()
        dx, dy = math.cos(taxi.heading), math.sin(taxi.heading)
        pedestrian = (taxi.point[0] + dx * 2.5, taxi.point[1] + dy * 2.5)
        citizen.path = (pedestrian, (pedestrian[0] - dy, pedestrian[1] + dx))
        citizen.distance, citizen.speed, citizen.hailing = 0, 0, False
        taxi.speed = 9
        start, fraction = taxi.point, taxi.fraction
        self.session.point = (10_000, 10_000)
        self.session.elapsed = .1
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_rival_taxis(self.session, .1)
            self.assertEqual(taxi.point, start)
            self.assertEqual(taxi.speed, 0)
            self.session.citizens.clear()
            self.game.advance_rival_taxis(self.session, .1)
        self.assertGreater(taxi.fraction, fraction)
        self.assertNotEqual(taxi.point, start)

    def test_rival_accounts_for_pedestrian_motion_until_city_update(self):
        citizen, taxi = self.rival_hail_fixture()
        edge = self.game.roads.edges[taxi.edge]
        dx, dy = math.cos(taxi.heading), math.sin(taxi.heading)
        pedestrian = (taxi.point[0] - dy * 1.3, taxi.point[1] + dx * 1.3)
        citizen.path = (pedestrian, (pedestrian[0] + dy, pedestrian[1] - dx))
        citizen.distance, citizen.speed, citizen.hailing = 0, 1.35, False
        self.session.point = (10_000, 10_000)
        self.session.elapsed = .3
        self.session.next_offer = self.session.next_citizen = math.inf
        self.session.offers = []
        start = taxi.point
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        for passengers in self.session.stand_queues.values():
            passengers.groups.clear()
            passengers.next_arrival = None
        end = self.game.rival_lane_point(edge, taxi.fraction + .03 / edge.length)
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.assertTrue(self.game.rival_motion_clear(self.session, taxi, end, taxi.heading, edge))
            self.game.advance_city(self.session, .3)
            self.assertEqual(taxi.point, start)
            self.assertEqual(taxi.speed, 0)
            self.assertEqual(self.game.citizen_point(citizen), pedestrian)
            self.assertTrue(citizen.traffic_waiting)
            snapshot = self.game.snapshot(self.session)
            self.assertEqual(next(c for c in snapshot["citizens"] if c["id"] == citizen.id)["motion"]["speed"], 0)
            self.session.rival_taxis.clear()
            self.session.elapsed = .6
            self.game.advance_city(self.session, .3)
        self.assertNotEqual(self.game.citizen_point(citizen), pedestrian)
        self.assertFalse(citizen.traffic_waiting)

    def test_pedestrian_can_walk_away_from_waiting_rival_taxi(self):
        citizen, taxi = self.rival_hail_fixture()
        dx, dy = math.cos(taxi.heading), math.sin(taxi.heading)
        pedestrian = (taxi.point[0] - dy * 1.3, taxi.point[1] + dx * 1.3)
        citizen.path = (pedestrian, (pedestrian[0] - dy * 5, pedestrian[1] + dx * 5))
        citizen.distance, citizen.speed, citizen.hailing = 0, 1.35, False
        self.session.point = (10_000, 10_000)
        self.session.next_offer = self.session.next_citizen = math.inf
        self.session.offers = []
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        for passengers in self.session.stand_queues.values():
            passengers.groups.clear()
            passengers.next_arrival = None
        start = taxi.point
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.session.elapsed = .3
            self.game.advance_city(self.session, .3)
            self.assertEqual(taxi.point, start)
            self.assertGreater(citizen.distance, 0)
            self.assertFalse(citizen.traffic_waiting)
            for tick in range(2, 6):
                self.session.elapsed = tick * .3
                self.game.advance_city(self.session, .3)
        self.assertNotEqual(taxi.point, start)

    def test_pedestrian_waits_when_path_turns_towards_taxi(self):
        citizen, taxi = self.rival_hail_fixture()
        dx, dy = math.cos(taxi.heading), math.sin(taxi.heading)
        pedestrian = (taxi.point[0] - dy * 1.3, taxi.point[1] + dx * 1.3)
        corner = (pedestrian[0] - dy * .05, pedestrian[1] + dx * .05)
        citizen.path = (pedestrian, corner, taxi.point)
        citizen.distance, citizen.speed, citizen.hailing = 0, 1.35, False
        self.session.point = (10_000, 10_000)
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_citizen(self.session, citizen, .3)
        self.assertEqual(self.game.citizen_point(citizen), pedestrian)
        self.assertTrue(citizen.traffic_waiting)

    def test_pedestrian_can_walk_around_a_clear_bend_near_taxi(self):
        citizen, taxi = self.rival_hail_fixture()
        dx, dy = math.cos(taxi.heading), math.sin(taxi.heading)
        pedestrian = (taxi.point[0] - dy * 1.3, taxi.point[1] + dx * 1.3)
        corner = (pedestrian[0] - dy * .1, pedestrian[1] + dx * .1)
        end = (corner[0] + dx * 3, corner[1] + dy * 3)
        self.session.point = (10_000, 10_000)
        citizen.speed, citizen.hailing = 1.35, False
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            for direction in (1, -1):
                with self.subTest(direction=direction):
                    citizen.path = (pedestrian, corner, end) if direction == 1 else (end, corner, pedestrian)
                    citizen.distance = 0 if direction == 1 else sum(
                        math.dist(a, b) for a, b in zip(citizen.path, citizen.path[1:])
                    )
                    citizen.direction = direction
                    self.game.advance_citizen(self.session, citizen, .3)
                    self.assertFalse(citizen.traffic_waiting)
                    self.assertGreater(math.dist(self.game.citizen_point(citizen), pedestrian), .1)

    def test_pedestrian_cannot_cut_across_taxi_at_bend(self):
        citizen, taxi = self.rival_hail_fixture()
        dx, dy = math.cos(taxi.heading), math.sin(taxi.heading)
        start = (taxi.point[0] - dy * 1.3, taxi.point[1] + dx * 1.3)
        corner = (taxi.point[0] - dy * 1.1, taxi.point[1] + dx * 1.1)
        end = (taxi.point[0] - dy * 2, taxi.point[1] + dx * 2)
        citizen.path = (start, corner, end)
        citizen.distance, citizen.speed, citizen.hailing = 0, 1.35, False
        self.session.point = (10_000, 10_000)
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_citizen(self.session, citizen, .3)
        self.assertEqual(self.game.citizen_point(citizen), start)
        self.assertTrue(citizen.traffic_waiting)

    def test_pedestrian_escape_uses_curb_trip_direction(self):
        citizen, taxi = self.rival_hail_fixture()
        dx, dy = math.cos(taxi.heading), math.sin(taxi.heading)
        pedestrian = (taxi.point[0] - dy * 1.3, taxi.point[1] + dx * 1.3)
        away = (pedestrian[0] - dy * 5, pedestrian[1] + dx * 5)
        self.session.point = (10_000, 10_000)
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        citizen.speed, citizen.hailing = 1.35, False
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            for returning in (False, True):
                with self.subTest(returning=returning):
                    citizen.seeking_curb = not returning
                    citizen.returning_to_walk = returning
                    citizen.path = (away, pedestrian) if returning else (pedestrian, away)
                    citizen.distance = 5 if returning else 0
                    citizen.direction = 1 if returning else -1
                    self.game.advance_citizen(self.session, citizen, .3)
                    self.assertFalse(citizen.traffic_waiting)
                    self.assertGreater(math.dist(self.game.citizen_point(citizen), taxi.point), 1.3)

    def test_pedestrian_completes_clear_curb_transition_near_taxi(self):
        citizen, taxi = self.rival_hail_fixture()
        dx, dy = math.cos(taxi.heading), math.sin(taxi.heading)
        near = (taxi.point[0] - dy * 1.3, taxi.point[1] + dx * 1.3)
        away = (taxi.point[0] - dy * 1.5, taxi.point[1] + dx * 1.5)
        self.session.point = (10_000, 10_000)
        self.session.elapsed = .3
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            for returning in (False, True):
                with self.subTest(returning=returning):
                    citizen.hailing = False
                    citizen.seeking_curb = not returning
                    citizen.returning_to_walk = returning
                    citizen.path = (away, near) if returning else (near, away)
                    citizen.path_length = math.dist(near, away)
                    citizen.distance = citizen.path_length if returning else 0
                    citizen.speed = 1.35
                    citizen.resume_walk = ((away, (away[0] - dy, away[1] + dx)), 0, 1)
                    self.game.advance_citizen(self.session, citizen, .3)
                    self.assertFalse(citizen.traffic_waiting)
                    self.assertEqual(self.game.citizen_point(citizen), away)
                    if returning:
                        self.assertFalse(citizen.returning_to_walk)
                        self.assertIsNone(citizen.resume_walk)
                    else:
                        self.assertTrue(citizen.hailing)
                        self.assertFalse(citizen.seeking_curb)

    def test_pedestrian_waits_when_curb_transition_is_blocked_by_taxi(self):
        citizen, taxi = self.rival_hail_fixture()
        dx, dy = math.cos(taxi.heading), math.sin(taxi.heading)
        near = (taxi.point[0] - dy * 1.1, taxi.point[1] + dx * 1.1)
        away = (taxi.point[0] - dy * 1.3, taxi.point[1] + dx * 1.3)
        self.session.point = (10_000, 10_000)
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            for returning in (False, True):
                with self.subTest(returning=returning):
                    citizen.hailing = False
                    citizen.seeking_curb = not returning
                    citizen.returning_to_walk = returning
                    citizen.path = (near, away) if returning else (away, near)
                    citizen.path_length = math.dist(near, away)
                    citizen.distance = citizen.path_length if returning else 0
                    citizen.speed = 1.35
                    citizen.resume_walk = ((near, (near[0] - dy, near[1] + dx)), 0, 1)
                    self.game.advance_citizen(self.session, citizen, .3)
                    self.assertTrue(citizen.traffic_waiting)
                    self.assertEqual(self.game.citizen_point(citizen), away)
                    self.assertEqual(citizen.seeking_curb, not returning)
                    self.assertEqual(citizen.returning_to_walk, returning)

    def test_pedestrian_can_leave_taxi_safety_margin_but_not_approach(self):
        citizen, taxi = self.rival_hail_fixture()
        dx, dy = math.cos(taxi.heading), math.sin(taxi.heading)
        start = (taxi.point[0] - dy * 1.1, taxi.point[1] + dx * 1.1)
        outward = (taxi.point[0] - dy * 3, taxi.point[1] + dx * 3)
        inward = (taxi.point[0] - dy * .5, taxi.point[1] + dx * .5)
        self.session.point = (10_000, 10_000)
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        citizen.speed, citizen.hailing = 1.35, False
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            for direction in (1, -1):
                for moving_away, end in ((True, outward), (False, inward)):
                    with self.subTest(direction=direction, moving_away=moving_away):
                        citizen.path = (start, end) if direction == 1 else (end, start)
                        citizen.distance = 0 if direction == 1 else math.dist(start, end)
                        citizen.path_length = math.dist(start, end)
                        citizen.direction = direction
                        self.game.advance_citizen(self.session, citizen, .1)
                        self.assertEqual(citizen.traffic_waiting, not moving_away)
                        moved = math.dist(self.game.citizen_point(citizen), start)
                        if moving_away:
                            self.assertGreater(moved, .1)
                        else:
                            self.assertAlmostEqual(moved, 0)

    def test_pedestrian_inside_taxi_footprint_cannot_escape_through_it(self):
        citizen, taxi = self.rival_hail_fixture()
        dx, dy = math.cos(taxi.heading), math.sin(taxi.heading)
        start = (taxi.point[0] - dy * .9, taxi.point[1] + dx * .9)
        citizen.path = (start, (taxi.point[0] - dy * 3, taxi.point[1] + dx * 3))
        citizen.distance, citizen.speed, citizen.hailing = 0, 1.35, False
        self.session.point = (10_000, 10_000)
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_citizen(self.session, citizen, .1)
        self.assertTrue(citizen.traffic_waiting)
        self.assertEqual(self.game.citizen_point(citizen), start)

    def test_stand_passenger_waits_for_nearby_taxi(self):
        bay = next(bay for bay in self.game.taxi_bays.values()
                   if self.session.stand_queues[bay["id"]].groups)
        passengers = self.session.stand_queues[bay["id"]]
        group = passengers.groups[0]
        group.members = [group.members[0]]
        passengers.groups = [group]
        group.members[0].distance = 2
        passengers.next_arrival = None
        before = passengers.layout.pose(2, 0, 1)
        after = passengers.layout.pose(1.89, 0, 1)
        distance = math.dist(before, after)
        dx, dy = (after[0] - before[0]) / distance, (after[1] - before[1]) / distance
        obstacle = (after[0] + dx * 1.75, after[1] + dy * 1.75)
        edge = self.game.roads.edges[bay["edge"]]
        blocker = RivalTaxi(
            "blocker", edge.id, obstacle, math.atan2(dy, dx), .5, (edge.way,),
            bay["id"], obstacle, [edge.id], .5, phase="hail_boarding",
        )
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        self.session.citizens = []
        self.session.rival_taxis = {blocker.id: blocker}
        self.session.point = (10_000, 10_000)
        self.session.paused = False
        self.session.elapsed = .1
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_taxi_queues(self.session, .1)
            self.assertEqual(group.members[0].distance, 2)
            person = passengers.people(bay, before, 400)[0]
            self.assertFalse(person["walking"])
            self.assertEqual(person["motion"]["speed"], 0)
            self.session.rival_taxis.clear()
            self.session.elapsed = .2
            self.game.advance_taxi_queues(self.session, .1)
        self.assertAlmostEqual(group.members[0].distance, 1.89)

    def test_stand_passenger_leaves_margin_only_if_other_taxis_are_clear(self):
        bay = next(bay for bay in self.game.taxi_bays.values()
                   if self.session.stand_queues[bay["id"]].layout.capacity)
        passengers = self.session.stand_queues[bay["id"]]
        group = PassengerGroup.create(self.session.stand_rng)
        group.members = [group.members[0]]
        group.members[0].distance = 2
        passengers.groups = [group]
        passengers.next_arrival = None
        start = passengers.layout.pose(2, 0, 1)
        end = passengers.layout.pose(1.89, 0, 1)
        distance = math.dist(start, end)
        dx, dy = (end[0] - start[0]) / distance, (end[1] - start[1]) / distance
        edge = self.game.roads.edges[bay["edge"]]
        heading = math.atan2(dy, dx)
        offset = DRIVING["taxi_length"] / 2 + .425
        taxis = []
        for name, point in (
            ("behind", (start[0] - dx * offset, start[1] - dy * offset)),
            ("ahead", (start[0] + dx * offset, start[1] + dy * offset)),
        ):
            taxis.append(RivalTaxi(name, edge.id, point, heading, .5, (edge.way,),
                                   bay["id"], point, [edge.id], .5, phase="hail_boarding"))
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        self.session.citizens = []
        self.session.rival_taxis = {taxi.id: taxi for taxi in taxis}
        self.session.point = (10_000, 10_000)
        self.session.paused = False
        self.session.elapsed = .1
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_taxi_queues(self.session, .1)
            self.assertEqual(group.members[0].distance, 2)
            del self.session.rival_taxis["ahead"]
            self.session.elapsed = .2
            self.game.advance_taxi_queues(self.session, .1)
        self.assertAlmostEqual(group.members[0].distance, 1.89)

    def test_stand_arrival_waits_until_spawn_is_clear(self):
        bay = next(bay for bay in self.game.taxi_bays.values()
                   if self.session.stand_queues[bay["id"]].layout.capacity)
        passengers = self.session.stand_queues[bay["id"]]
        passengers.groups.clear()
        passengers.next_arrival = .1
        spawn = passengers.layout.pose(passengers.layout.length - MEMBER_SPACING, 0, 1)
        edge = self.game.roads.edges[bay["edge"]]
        blocker = RivalTaxi(
            "blocker", edge.id, spawn, bay["heading"], .5, (edge.way,),
            bay["id"], spawn, [edge.id], .5, phase="hail_boarding",
        )
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = queue.boarding = None
        self.session.citizens = []
        self.session.rival_taxis = {blocker.id: blocker}
        self.session.point = (10_000, 10_000)
        self.session.paused = False
        self.session.elapsed = .1
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_taxi_queues(self.session, .1)
            self.assertEqual(passengers.groups, [])
            self.assertEqual(passengers.next_arrival, .1)
            self.session.elapsed = 10
            self.game.advance_taxi_queues(self.session, .1)
            self.assertEqual(passengers.groups, [])
            self.assertEqual(passengers.next_arrival, .1)
            self.session.rival_taxis.clear()
            self.session.elapsed = 10.1
            self.game.advance_taxi_queues(self.session, .1)
        self.assertEqual(len(passengers.groups), 1)
        self.assertAlmostEqual(passengers.groups[0].members[0].distance,
                               passengers.layout.length - MEMBER_SPACING - .11)

    def test_rival_ignores_pedestrian_on_different_deck(self):
        citizen, taxi = self.rival_hail_fixture()
        edge = self.game.roads.edges[taxi.edge]
        other_stop = next(stop for stop in self.game.street_stops if stop.edge != edge.id)
        citizen.stop = other_stop.id
        pedestrian = taxi.point
        citizen.path = (pedestrian, (pedestrian[0] + 1, pedestrian[1]))
        citizen.distance, citizen.speed, citizen.hailing = 0, 0, False
        self.session.point = (10_000, 10_000)
        for passengers in self.session.stand_queues.values():
            passengers.groups.clear()
            passengers.next_arrival = None
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = None
        end = self.game.rival_lane_point(edge, taxi.fraction + .01 / edge.length)
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(self.game.roads, "surface", return_value={"height": 0}),
        ):
            self.assertFalse(self.game.rival_motion_clear(self.session, taxi, end, taxi.heading, edge))
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(
                self.game.roads, "surface",
                side_effect=lambda road, *_: {"height": 5 if road.id == other_stop.edge else 0},
            ),
        ):
            self.assertTrue(self.game.rival_motion_clear(self.session, taxi, end, taxi.heading, edge))

    def test_rival_swept_clearance_includes_waiting_stand_passengers(self):
        bay = next(
            bay for bay in self.game.taxi_bays.values()
            if self.session.stand_queues[bay["id"]].groups
        )
        passengers = self.session.stand_queues[bay["id"]]
        group = passengers.groups[0]
        member = group.members[0]
        person = passengers.layout.pose(member.distance, 0, len(group.members))
        for key, other in self.session.stand_queues.items():
            if key != bay["id"]:
                other.groups.clear()
            other.next_arrival = None
        edge = self.game.roads.edges[bay["edge"]]
        heading = bay["heading"]
        dx, dy = math.cos(heading), math.sin(heading)
        start = (person[0] - dx * 5, person[1] - dy * 5)
        end = (person[0] + dx * 5, person[1] + dy * 5)
        taxi = RivalTaxi(
            "swept-rival", edge.id, start, heading, .5, (edge.way,),
            bay["id"], end, [edge.id], .9,
        )
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = None
        self.session.citizens = []
        self.session.point = (10_000, 10_000)
        self.session.rival_taxis = {taxi.id: taxi}
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.assertFalse(self.game.rival_motion_clear(self.session, taxi, end, heading, edge))
            passengers.groups.clear()
            self.assertTrue(self.game.rival_motion_clear(self.session, taxi, end, heading, edge))

    def test_rival_swept_clearance_includes_scheduled_stand_arrivals(self):
        bay = next(bay for bay in self.game.taxi_bays.values()
                   if self.session.stand_queues[bay["id"]].layout.capacity)
        passengers = self.session.stand_queues[bay["id"]]
        for other in self.session.stand_queues.values():
            other.groups.clear()
            other.next_arrival = None
        passengers.next_arrival = .2
        person = passengers.layout.pose(passengers.layout.length - MEMBER_SPACING, 0, 1)
        edge = self.game.roads.edges[bay["edge"]]
        heading = bay["heading"]
        dx, dy = math.cos(heading), math.sin(heading)
        start = (person[0] - dx * 5, person[1] - dy * 5)
        end = (person[0] + dx * 5, person[1] + dy * 5)
        taxi = RivalTaxi(
            "swept-rival", edge.id, start, heading, .5, (edge.way,),
            bay["id"], end, [edge.id], .9,
        )
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = None
        self.session.citizens = []
        self.session.point = (10_000, 10_000)
        self.session.elapsed = .3
        self.session.rival_taxis = {taxi.id: taxi}
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.assertFalse(self.game.rival_motion_clear(self.session, taxi, end, heading, edge, .3))
            passengers.next_arrival = .4
            self.assertTrue(self.game.rival_motion_clear(self.session, taxi, end, heading, edge, .3))

    def test_rival_swept_clearance_checks_intermediate_poses_and_height(self):
        edge = self.game.roads.edges[self.session.edge]
        start = self.game.rival_lane_point(edge, .5)
        heading = self.game.roads.angle(edge)
        dx, dy = math.cos(heading), math.sin(heading)
        end = (start[0] + dx * 10, start[1] + dy * 10)
        self.session.point = (start[0] + dx * 5, start[1] + dy * 5)
        self.session.heading = heading
        self.session.rival_taxis = {}
        taxi = RivalTaxi(
            "swept-rival", edge.id, start, heading, .5, (edge.way,),
            "depot", end, [edge.id], .9,
        )
        player = [{"edge": edge.id, "point": self.session.point, "heading": heading}]
        self.assertTrue(self.game.taxi_queue_clear(start, heading, edge, player))
        self.assertTrue(self.game.taxi_queue_clear(end, heading, edge, player))
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.assertFalse(self.game.rival_motion_clear(self.session, taxi, end, heading, edge))
            different_edge = next(other for other in self.game.roads.edges.values() if other.id != edge.id)
            self.session.edge = different_edge.id
            with patch.object(
                self.game.roads, "surface",
                side_effect=lambda road, *_: {"height": 0 if road.id == edge.id else 5},
            ):
                self.assertTrue(self.game.rival_motion_clear(self.session, taxi, end, heading, edge))

    def test_rival_swept_clearance_includes_queued_taxis(self):
        bay = next(bay for bay in self.game.taxi_bays.values() if bay["capacity"] > 1)
        edge = self.game.roads.edges[bay["edge"]]
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = None
        queue = self.session.taxi_queues[bay["id"]]
        queue.taxis.append({"id": "queued-taxi", "distance": 0})
        dx, dy = math.cos(bay["heading"]), math.sin(bay["heading"])
        start = (bay["point"][0] - dx * 5, bay["point"][1] - dy * 5)
        end = (bay["point"][0] + dx * 5, bay["point"][1] + dy * 5)
        taxi = RivalTaxi(
            "swept-rival", edge.id, start, bay["heading"], .5, (edge.way,),
            bay["id"], end, [edge.id], .9,
        )
        self.session.point = (10_000, 10_000)
        self.session.rival_taxis = {taxi.id: taxi}
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.assertFalse(self.game.rival_motion_clear(self.session, taxi, end, bay["heading"], edge))
            queue.taxis.clear()
            self.assertTrue(self.game.rival_motion_clear(self.session, taxi, end, bay["heading"], edge))

    def test_rival_waits_in_place_at_blocked_road_handoff(self):
        edge = next(
            edge for edge in self.game.street_edges
            if any(not other.wrongway and other.b != edge.a
                   for other in self.game.roads.outgoing.get(edge.b, ()))
        )
        following = next(
            other for other in self.game.roads.outgoing[edge.b]
            if not other.wrongway and other.b != edge.a
        )
        start = self.game.rival_lane_point(edge, 1)
        taxi = RivalTaxi(
            "moving-rival", edge.id, start, self.game.roads.angle(edge), 1, (edge.way,),
            "depot", self.game.rival_lane_point(following, .8), [edge.id, following.id], .8,
            phase="occupied", passenger_count=1,
        )
        blocker = RivalTaxi(
            "parked-rival", following.id, self.game.rival_lane_point(following, .01),
            self.game.roads.angle(following), .01, (following.way,), "depot",
            self.game.rival_lane_point(following, .01), [following.id], .01,
            phase="hail_boarding",
        )
        for queue in self.session.taxi_queues.values():
            queue.taxis.clear()
            queue.departing = None
        self.session.rival_taxis = {taxi.id: taxi, blocker.id: blocker}
        self.session.rival_reservations.clear()
        self.session.citizens = []
        self.session.paused = False
        self.session.elapsed = .1
        self.session.point = (10_000, 10_000)
        with patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}):
            self.game.advance_rival_taxis(self.session, .1)
            self.assertEqual((taxi.edge, taxi.fraction, taxi.point), (edge.id, 1, start))
            self.assertEqual(taxi.speed, 0)
            del self.session.rival_taxis[blocker.id]
            self.session.edge = next(
                other.id for other in self.game.roads.edges.values()
                if edge.b not in {other.a, other.b}
            )
            self.session.point = self.game.rival_lane_point(following, 0)
            self.session.heading = self.game.roads.angle(following)
            with patch.object(self.game.roads, "surface", return_value={"height": 0}):
                self.game.advance_rival_taxis(self.session, .1)
            self.assertEqual((taxi.edge, taxi.fraction, taxi.point), (edge.id, 1, start))
            self.session.point = (10_000, 10_000)
            self.game.advance_rival_taxis(self.session, .1)
        self.assertEqual(taxi.edge, following.id)

    def test_occupied_rival_trip_returns_taxi_to_available_cruising(self):
        edge = self.game.roads.edges[self.session.edge]
        stop = self.game.stops["mongkok"]
        taxi = RivalTaxi(
            "occupied-taxi", edge.id, self.game.rival_lane_point(edge, .5),
            self.game.roads.angle(edge), .5, (edge.way,), stop.id,
            self.game.rival_lane_point(edge, .5), [edge.id], .50000001,
            phase="occupied", passenger_count=2,
        )
        self.session.rival_taxis = {taxi.id: taxi}
        self.session.paused = False
        self.session.elapsed = .2
        plan = {
            "route": [edge.id], "fraction": .5, "target_fraction": .7,
            "point": self.game.rival_lane_point(edge, .7),
        }
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(self.game, "rival_stand_destination", return_value=None),
            patch.object(
                self.game, "rival_destination",
                return_value=(stop, plan),
            ),
        ):
            self.game.advance_rival_taxis(self.session, .2)
        self.assertEqual(taxi.passenger_count, 0)
        self.assertEqual(taxi.phase, "cruising")
        self.assertTrue(taxi.route)

    def test_unreachable_rival_routes_are_retried_without_per_tick_searches(self):
        edge = self.game.roads.edges[self.session.edge]
        taxi = RivalTaxi(
            "stranded-taxi", edge.id, self.session.point, self.session.heading,
            .5, (edge.way,), "depot", self.session.point, [], .8,
            phase="cruising",
        )
        self.session.rival_taxis = {taxi.id: taxi}
        self.session.paused = False
        self.session.elapsed = 1
        with (
            patch.dict(self.game.roads.document["transport_simulation"], {"enabled": True}),
            patch.object(self.game, "rival_stand_destination", return_value=None),
            patch.object(self.game, "rival_destination", return_value=None) as route,
        ):
            self.game.advance_rival_taxis(self.session, 1)
            self.assertEqual(route.call_count, 1)
            self.session.elapsed = 6.1
            self.game.advance_rival_taxis(self.session, .1)
        self.assertEqual(route.call_count, 2)

    def test_unreachable_street_hail_keeps_the_passenger_waiting(self):
        citizen = self.citizen()
        with patch.object(self.game, "make_order", side_effect=NoReachableTrip("No reachable trip")):
            result = self.cmd("door", citizen=citizen.id)
        self.assertEqual(result["command_error"], "trip_unreachable")
        self.assertEqual(result["phase"], "available")
        self.assertIsNone(result["boarding"])
        self.assertIn(citizen, self.session.citizens)

    def test_unreachable_taxi_stand_pickup_keeps_the_taxi_in_queue(self):
        bay = self.at_taxi_bay()
        self.session.taxi_queue = bay["id"]
        with patch.object(self.game, "target", return_value=None), \
             patch.object(self.game, "board_taxi_stand", side_effect=NoReachableTrip("No reachable trip")):
            result = self.cmd("service")
        self.assertEqual(result["command_error"], "trip_unreachable")
        self.assertEqual(result["phase"], "available")
        self.assertEqual(self.session.taxi_queue, bay["id"])
        self.assertIsNone(result["boarding"])

    def test_citizens_walk_while_nearby(self):
        citizen = self.citizen(hailing=False)
        self.session.point = (self.session.point[0] + 100, self.session.point[1])
        point = self.game.citizen_point(citizen)
        self.session.next_citizen = math.inf
        self.advance(1)
        self.assertNotEqual(point, self.game.citizen_point(citizen))
        self.assertIn(citizen, self.session.citizens)

    def test_citizens_are_preloaded_and_persist_with_offscreen_walking(self):
        self.session.paused = False
        self.session.next_offer = math.inf
        original_point = self.session.point
        initial = self.game.snapshot(self.session)["citizens"]
        self.assertTrue(any(math.dist(original_point, c["point"]) > 220 for c in initial))
        self.assertLessEqual(len(initial), 600)
        citizen = next(c for c in self.session.citizens if c.path)
        original_distance, direction = citizen.distance, citizen.direction
        self.session.point = (100000, 100000)
        self.session.next_citizen = 0
        self.game.advance_city(self.session, 0)
        self.assertNotIn(citizen, self.session.citizens)
        self.session.elapsed = 100
        self.session.point = original_point
        self.game.advance_city(self.session, 0)
        self.assertIn(citizen, self.session.citizens)
        expected, expected_direction = advance_walk(
            original_distance, direction, 100 * citizen.speed, citizen.path_length)
        self.assertAlmostEqual(citizen.distance, expected)
        self.assertEqual(citizen.direction, expected_direction)
        self.assertEqual({c["id"] for c in initial},
                         {c["id"] for c in self.game.snapshot(self.session)["citizens"]})

    def test_collected_citizen_does_not_reappear_after_area_reload(self):
        citizen = next(c for c in self.session.citizens if c.path)
        cell = citizen.cell
        self.assertIsNotNone(cell)
        citizen.hailing = True
        self.session.paused = False
        self.session.next_offer = math.inf
        original_point = self.session.point
        with patch.object(self.game, "citizen_ready", return_value=True):
            self.cmd("door", citizen=citizen.id)
        self.assertNotIn(citizen, self.session.citizens)
        self.session.point = (100000, 100000)
        self.session.next_citizen = 0
        self.game.advance_city(self.session, 0)
        self.session.point = original_point
        self.session.next_citizen = 0
        self.game.advance_city(self.session, 0)
        self.assertNotIn(citizen.id, {c.id for c in self.session.citizens})
        self.assertTrue(any(c.cell == cell for c in self.session.citizens))

    def test_popular_cell_preserves_other_citizen_and_replaces_collected_one(self):
        cell = next(cell for cell in self.session.active_citizen_cells
                    if cell in self.game.sidewalks.popular_citizen_cells)
        original, collected, *others = self.session.citizen_cells[cell]
        self.assertIsNotNone(original)
        self.assertIsNotNone(collected)
        original_distance, direction = original.distance, original.direction
        collected.hailing = True
        self.session.paused = False
        self.session.next_offer = math.inf
        original_point = self.session.point
        with patch.object(self.game, "citizen_ready", return_value=True):
            self.cmd("door", citizen=collected.id)
        self.assertNotIn(collected, self.session.citizens)
        self.session.point = (100000, 100000)
        self.game.sync_citizens(self.session)
        self.session.elapsed = 100
        self.session.point = original_point
        self.game.sync_citizens(self.session)
        residents = self.session.citizen_cells[cell]
        self.assertIs(residents[0], original)
        self.assertNotEqual(residents[1].id, collected.id)
        expected, expected_direction = advance_walk(
            original_distance, direction, 100 * original.speed, original.path_length)
        self.assertAlmostEqual(original.distance, expected)
        self.assertEqual(original.direction, expected_direction)
        self.assertIn(original, self.session.citizens)
        self.assertIn(residents[1], self.session.citizens)
        self.assertEqual(residents[2:], others)
        self.assertTrue(all(citizen in self.session.citizens for citizen in others))

    def test_population_is_increased_by_half_with_more_citizens_in_popular_cells(self):
        sidewalks = self.game.sidewalks
        self.assertTrue(self.session.active_citizen_cells & sidewalks.popular_citizen_cells.keys())
        self.assertTrue(self.session.active_citizen_cells - sidewalks.popular_citizen_cells.keys())
        ordinary_counts = set()
        for cell in self.session.active_citizen_cells:
            residents = self.session.citizen_cells[cell]
            popular = cell in sidewalks.popular_citizen_cells
            self.assertEqual(len(residents), 9 if popular else 4 + sum(cell) % 2)
            if not popular:
                ordinary_counts.add(len(residents))
            self.assertTrue(all(citizen in self.session.citizens for citizen in residents))
            self.assertEqual(len({citizen.id for citizen in residents}), len(residents))
            for citizen in residents:
                self.assertTrue(all(sidewalks.safe(a, b)
                                    for a, b in zip(citizen.path, citizen.path[1:])))
            if cell in sidewalks.popular_citizen_cells:
                popular_paths = [path for _, _, path, _, _ in sidewalks.popular_citizen_cells[cell]]
                self.assertTrue(all(any(project(citizen.walk_home, *path)[1] < 1e-6
                                        for path in popular_paths) for citizen in residents[1::2]))
        self.assertEqual(ordinary_counts, {4, 5})

    def test_stand_passengers_do_not_consume_ambient_population_slots(self):
        bay = self.at_taxi_bay()
        self.game.sync_citizens(self.session)
        queue = self.session.stand_queues[bay["id"]]
        member_ids = {member.id for group in queue.groups for member in group.members}
        self.assertTrue(member_ids)
        state = self.game.snapshot(self.session)
        self.assertEqual({person["id"] for person in state["stand_passengers"]
                          if person["stand"] == bay["id"]}, member_ids)
        ambient_ids = {person["id"] for person in state["citizens"]}
        self.assertTrue(ambient_ids.isdisjoint(member_ids))
        expected = sum(9 if cell in self.game.sidewalks.popular_citizen_cells else 4 + sum(cell) % 2
                       for cell in self.session.active_citizen_cells)
        self.assertEqual(len(ambient_ids), expected)
        queue.groups.clear()
        self.game.sync_citizens(self.session)
        state = self.game.snapshot(self.session)
        self.assertEqual({person["id"] for person in state["citizens"]}, ambient_ids)
        self.assertFalse(any(person["stand"] == bay["id"] for person in state["stand_passengers"]))

    def test_citizens_load_before_reaching_visible_neighborhood(self):
        self.session.paused = False
        self.session.next_offer = math.inf
        for _ in range(10):
            before = {c.id for c in self.session.citizens}
            self.session.point = (self.session.point[0] + 20, self.session.point[1])
            self.session.elapsed += .5
            self.game.advance_city(self.session, .5)
            for citizen in self.session.citizens:
                if citizen.id not in before:
                    self.assertGreater(math.dist(self.session.point, self.game.citizen_point(citizen)), 320)

    def test_citizens_populate_different_neighborhoods_without_unbounded_active_set(self):
        self.session.paused = False
        for edge in self.game.street_edges:
            self.session.point = self.game.midpoint(edge)
            self.game.sync_citizens(self.session)
            nearby = [c for c in self.session.citizens
                      if math.dist(self.session.point, self.game.citizen_point(c)) <= 220]
            self.assertTrue(nearby, edge.id)
            self.assertLessEqual(len(self.session.citizens), 900)

    def test_offscreen_hail_returns_to_walking_after_timeout(self):
        citizen = self.session.citizens[0]
        original_path = citizen.path
        citizen.resume_walk = (citizen.path, citizen.distance, citizen.direction)
        point = self.game.citizen_point(citizen)
        citizen.path = (point, (point[0] + 2, point[1]))
        citizen.distance, citizen.speed, citizen.path_length = 0, 1, 2
        citizen.seeking_curb = True
        self.session.elapsed = 200
        with patch.object(self.session.rng, "uniform", return_value=50):
            self.game.advance_citizen(self.session, citizen, 200, catch_up=True)
        self.assertFalse(citizen.hailing)
        self.assertFalse(citizen.seeking_curb)
        self.assertFalse(citizen.returning_to_walk)
        self.assertEqual(citizen.path, original_path)
        self.assertEqual(citizen.next_hail, 52 + CITIZEN_HAIL_COOLDOWN)

    def test_citizen_spawning_has_no_distant_fallback(self):
        self.session.point = (100000, 100000)
        self.session.next_citizen = 0
        self.session.next_offer = math.inf
        self.session.elapsed = 151
        self.advance(0)
        self.assertEqual(self.session.citizens, [])

    def test_spawns_use_safe_paths_both_curbs_and_no_initial_hails(self):
        self.session.citizens = []
        for _ in range(100):
            self.game.spawn_citizen(self.session)
        self.assertEqual({c.side for c in self.session.citizens}, {-1, 1})
        self.assertGreater(len({c.stop for c in self.session.citizens}), 5)
        for citizen in self.session.citizens:
            self.assertFalse(citizen.hailing)
            self.assertTrue(all(self.game.sidewalks.safe(a, b) for a, b in zip(citizen.path, citizen.path[1:])))
            self.assertLessEqual(math.dist(self.session.point, self.game.citizen_point(citizen)), CITIZEN_RADIUS + 1e-9)

    def test_spawns_near_mapped_flyovers_stay_clear_of_their_footprints(self):
        self.session.point = self.game.midpoint(self.game.flyover_edges[0])
        self.session.citizens = []
        for _ in range(30):
            self.game.spawn_citizen(self.session)
        self.assertEqual(len(self.session.citizens), 30)
        for citizen in self.session.citizens:
            edge = self.game.roads.edges[self.game.stops[citizen.stop].edge]
            self.assertNotIn(edge.kind, {"motorway", "trunk"})
            for flyover in self.game.flyover_edges:
                for a, b in zip(citizen.path, citizen.path[1:]):
                    self.assertGreaterEqual(
                        segment_distance(a, b, self.game.roads.nodes[flyover.a], self.game.roads.nodes[flyover.b]),
                        self.game.roads.radius(flyover) + .35 - 1e-8,
                    )

    def nearby_walker(self, require_legal=False):
        citizens = self.session.citizens
        if require_legal:
            eligible = []
            for candidate in citizens:
                edge = self.game.roads.edges[self.game.stops[candidate.stop].edge]
                point = self.game.citizen_point(candidate)
                centre = project(point, self.game.roads.nodes[edge.a], self.game.roads.nodes[edge.b])[0]
                angle = self.game.roads.angle(edge)
                offset = (edge.width or 10) / 2 + .8
                curb = (centre[0] - math.sin(angle) * offset * candidate.side,
                        centre[1] + math.cos(angle) * offset * candidate.side)
                if self.game.street_pickup_allowed(edge, centre) and self.game.sidewalks.safe(point, curb):
                    eligible.append(candidate)
            self.assertTrue(eligible, "No legal local curb approach")
            citizens = eligible
        citizen = citizens[0]
        self.session.citizens = [citizen]
        self.session.point = self.game.citizen_point(citizen)
        self.session.paused = False
        self.session.next_citizen = self.session.next_offer = math.inf
        return citizen

    def test_hailing_citizen_cannot_be_collected_on_mapped_no_stopping_road(self):
        citizen = self.citizen()
        way = self.game.roads.edges[self.game.stops[citizen.stop].edge].way
        with patch.object(self.game.roads, "no_stopping_ways", {way}):
            self.assertFalse(self.game.citizen_ready(self.session, citizen))
            with self.assertRaisesRegex(RuleError, "hailing citizen"):
                self.cmd("door", citizen=citizen.id)

    def test_only_visible_empty_taxi_rolls_hail_and_respects_cooldown(self):
        citizen = self.nearby_walker()
        citizen.traits = PassengerTraits(luggage=2)
        with patch.object(self.session.rng, "random", return_value=.9) as roll:
            self.game.advance_city(self.session, 0)
            roll.assert_not_called()
            self.game.advance_city(self.session, 0, [citizen.id])
            self.assertEqual(roll.call_count, 1)
            self.assertEqual(citizen.next_hail, 300)
            self.session.elapsed = 299
            self.game.advance_city(self.session, 0, [citizen.id])
            self.assertEqual(roll.call_count, 1)
            self.session.elapsed = 300
            self.game.advance_city(self.session, 0, [citizen.id])
            self.assertEqual(roll.call_count, 2)
            self.session.elapsed = 600
            self.session.phase = "onboard"
            self.game.advance_city(self.session, 0, [citizen.id])
            self.assertEqual(roll.call_count, 2)

    def test_only_citizens_with_two_suitcases_have_a_twenty_percent_hail_chance(self):
        original = self.nearby_walker(require_legal=True)
        for luggage, roll_value, expected in [
            (0, .039, True), (1, .039, True), (2, .039, True),
            (0, .04, False), (1, .04, False), (2, .04, True),
            (0, .05, False), (1, .05, False), (2, .05, True),
            (2, .199999, True), (2, .20, False),
        ]:
            with self.subTest(luggage=luggage, roll=roll_value):
                citizen = copy.deepcopy(original)
                citizen.traits = PassengerTraits(luggage=luggage)
                self.session.citizens = [citizen]
                with patch.object(self.session.rng, "random", return_value=roll_value) as roll:
                    self.game.advance_city(self.session, 0, [citizen.id])
                roll.assert_called_once()
                self.assertEqual(citizen.seeking_curb, expected)
                self.assertEqual(citizen.next_hail, CITIZEN_HAIL_COOLDOWN)

    def test_accepted_phone_order_blocks_new_hails_but_keeps_existing_hails(self):
        self.cmd("accept", order=self.session.offers[0].id)
        citizen = self.nearby_walker()
        with patch.object(self.session.rng, "random", return_value=0) as roll:
            self.game.advance_city(self.session, 0, [citizen.id])
        roll.assert_not_called()
        self.assertFalse(citizen.seeking_curb)
        citizen.hailing = True
        self.game.advance_city(self.session, 0, [citizen.id])
        self.assertTrue(citizen.hailing)

    def test_waiting_phone_order_also_blocks_new_hails(self):
        order = self.session.offers.pop()
        self.session.queue = [order]
        citizen = self.nearby_walker()
        with patch.object(self.session.rng, "random", return_value=0) as roll:
            self.game.advance_city(self.session, 0, [citizen.id])
        roll.assert_not_called()
        self.assertFalse(citizen.seeking_curb)

    def test_hail_timeout_starts_at_curb_then_cools_down_and_returns_to_original_walk(self):
        citizen = self.nearby_walker(require_legal=True)
        path, distance, direction = citizen.path, citizen.distance, citizen.direction
        with patch.object(self.session.rng, "random", return_value=0):
            self.game.advance_city(self.session, 0, [citizen.id])
        self.assertTrue(citizen.seeking_curb)
        self.session.elapsed = 4
        self.game.advance_city(self.session, 4)
        self.assertTrue(citizen.hailing)
        self.assertTrue(45 <= citizen.hail_until - self.session.elapsed <= 120)
        end = citizen.hail_until
        self.session.elapsed = end - .01
        self.game.advance_city(self.session, 0)
        self.assertTrue(citizen.hailing)
        self.session.elapsed = end
        point = self.game.citizen_point(citizen)
        self.game.advance_city(self.session, 0, [citizen.id])
        self.assertFalse(citizen.hailing)
        self.assertEqual(self.game.citizen_point(citizen), point)
        self.assertEqual(citizen.next_hail, end + CITIZEN_HAIL_COOLDOWN)
        self.game.advance_city(self.session, 4, [citizen.id])
        self.assertEqual(citizen.path, path)
        self.assertEqual(citizen.direction, direction)
        self.assertAlmostEqual(citizen.distance, distance)
        self.assertFalse(citizen.seeking_curb)
        with patch.object(self.session.rng, "random", return_value=0) as roll:
            self.session.elapsed = citizen.next_hail - .01
            self.game.advance_city(self.session, 0, [citizen.id])
            roll.assert_not_called()
            self.session.elapsed = citizen.next_hail
            self.game.advance_city(self.session, 0, [citizen.id])
            roll.assert_called_once()
        self.assertTrue(citizen.seeking_curb)

    def test_successful_hail_walks_to_safe_curb_before_waving(self):
        citizen = self.nearby_walker(require_legal=True)
        with patch.object(self.session.rng, "random", return_value=0):
            self.game.advance_city(self.session, 0, [citizen.id])
        self.assertTrue(citizen.seeking_curb)
        self.assertFalse(citizen.hailing)
        self.assertTrue(self.game.sidewalks.safe(*citizen.path))
        self.game.advance_city(self.session, 4)
        self.assertTrue(citizen.hailing)
        self.assertFalse(citizen.seeking_curb)

    def test_hail_is_rejected_outside_80_metres_and_while_paused(self):
        citizen = self.nearby_walker()
        self.session.point = (self.session.point[0] + 81, self.session.point[1])
        with patch.object(self.session.rng, "random") as roll:
            self.game.advance_city(self.session, 0, [citizen.id, "unknown"])
            roll.assert_not_called()
            self.session.point = self.game.citizen_point(citizen)
            self.session.paused = True
            self.game.advance_city(self.session, 0, [citizen.id])
            roll.assert_not_called()

    def test_snapshot_clock_matches_citizen_motion_without_rounding(self):
        self.session.elapsed = 19 / 60
        state = self.game.snapshot(self.session)
        self.assertEqual(state["elapsed"], self.session.elapsed)
        self.assertEqual(state["elapsed"], state["citizens_at"])


class OrderApiTests(unittest.TestCase):
    def test_player_hit_slows_without_fine_and_is_not_replayed(self):
        with TestClient(app) as client:
            initial = client.post("/api/sessions").json()
            session = api_game.sessions[initial["id"]]
            for index, link in enumerate(api_game.walking.links):
                if link["kind"] != "crossing":
                    continue
                edge = api_game.roads.edges[link["edge"]]
                centre = project(api_game.walking.crossings[link["crossing"]]["point"],
                                 api_game.roads.nodes[edge.a], api_game.roads.nodes[edge.b])[0]
                heading = api_game.roads.angle(edge)
                ux, uy = math.cos(heading), math.sin(heading)
                start = (centre[0] - ux * 3, centre[1] - uy * 3)
                end = (centre[0] + ux * 3, centre[1] + uy * 3)
                if all(api_game.roads.body_fits(point, heading, edge) for point in (start, end)):
                    break
            else:
                self.fail("No drivable mapped crossing fixture")
            citizen = Citizen("crossing-walker", "", .5, 1, generate_passenger(random.Random(1)),
                              math.inf, False)
            citizen.walk_home = tuple(api_game.walking.nodes[link["a"]])
            points = api_game.walking.route(index, link["a"], 0, api_game.sidewalks)
            api_game.set_walking_link(citizen, index, link["a"], points)
            citizen.distance = citizen.path_length / 2 - citizen.speed / 2
            session.point, session.heading, session.edge = start, heading, edge.id
            session.history, session.paused = (edge.way,), False
            session.citizens = [citizen]
            session.next_citizen = session.next_offer = math.inf
            url = f"/api/sessions/{session.id}/commands"
            request = {"seq": 1, "command": {
                "action": "move", "x": end[0], "y": end[1], "heading": heading, "speed": 6, "dt": 1,
            }}
            response = client.post(url, json=request)
            self.assertEqual(response.status_code, 200, response.text)
            state = response.json()
            self.assertTrue(state["pedestrian_collision"])
            self.assertAlmostEqual(state["speed"], 3.6)
            self.assertEqual(state["money"], initial["money"])
            self.assertEqual(state["citizens"][0]["id"], citizen.id)
            self.assertEqual(state["citizens"][0]["hit"], {"at": 1, "until": 4})
            self.assertEqual(client.post(url, json=request).json(), state)

    def test_station_groups_are_serialized_and_consumed_once_by_the_pickup_api(self):
        with TestClient(app) as client:
            initial = client.post("/api/sessions").json()
            session = api_game.sessions[initial["id"]]
            bay = api_game.taxi_bays["osm-node-3230280737"]
            session.point = tuple(bay["point"])
            session.edge = bay["edge"]
            session.heading = bay["heading"]
            session.history = (api_game.roads.edges[bay["edge"]].way,)
            session.paused = False
            taxis = session.taxi_queues[bay["id"]]
            taxis.taxis.clear()
            url = f"/api/sessions/{session.id}/commands"
            moved = client.post(url, json={"seq": 1, "command": {
                "action": "move", "x": session.point[0], "y": session.point[1],
                "heading": session.heading, "speed": 0, "dt": 0,
            }})
            self.assertEqual(moved.status_code, 200, moved.text)
            waiting = moved.json()
            self.assertTrue(waiting["service_ready"])
            self.assertTrue(waiting["stand_passengers"])
            passengers = session.stand_queues[bay["id"]]
            group = passengers.groups[0]
            members = {member.id for member in group.members}
            before = len(passengers.groups)
            request = {"seq": 2, "command": {"action": "service"}}
            response = client.post(url, json=request)
            self.assertEqual(response.status_code, 200, response.text)
            state = response.json()
            self.assertEqual(state["phase"], "boarding")
            self.assertEqual({member["id"] for member in state["passengers"]}, members)
            self.assertEqual({member["id"] for member in state["boarding"]["members"]}, members)
            self.assertFalse(members & {member["id"] for member in state["stand_passengers"]})
            self.assertEqual(len(passengers.groups), before - 1)
            self.assertEqual(state["fare_breakdown"]["booking"], 0)
            self.assertEqual(client.post(url, json=request).json(), state)
            self.assertEqual(len(passengers.groups), before - 1)

    def test_taxi_collision_is_a_successful_stopped_move(self):
        with TestClient(app) as client:
            initial = client.post("/api/sessions").json()
            session = api_game.sessions[initial["id"]]
            bay = api_game.taxi_bays["osm-node-3230280737"]
            session.point = tuple(bay["slots"][-1])
            session.edge = bay["edge"]
            session.heading = bay["heading"]
            session.history = (api_game.roads.edges[bay["edge"]].way,)
            session.paused = False
            queue = session.taxi_queues[bay["id"]]
            queue.taxis[1]["distance"] += .6
            before = api_game.taxi_queue_poses(session)
            session.elapsed += .2
            api_game.advance_taxi_queues(session, .2)
            self.assertNotEqual(before, api_game.taxi_queue_poses(session))
            point = bay["slots"][0]
            url = f"/api/sessions/{session.id}/commands"
            request = {"seq": 1, "command": {
                "action": "move", "x": point[0], "y": point[1],
                "heading": bay["heading"], "speed": 1, "dt": 1,
            }}
            response = client.post(url, json=request)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["taxi_collision"])
            self.assertEqual(response.json()["speed"], 0)
            self.assertEqual(client.post(url, json=request).json(), response.json())

    def test_unreachable_phone_pickup_is_declined_without_interrupting_trip(self):
        with TestClient(app) as client:
            initial = client.post("/api/sessions").json()
            session = api_game.sessions[initial["id"]]
            api_game.offer(session)
            session.edge = "151226328:7:1172757994"
            session.point = (-779.387294143514, -965.3947039211315)
            session.history = (api_game.roads.edges[session.edge].way,)
            session.closed = {30151133}
            session.phase = "onboard"
            session.order = session.offers.pop()
            offer = session.offers[-1]
            offer.pickup = "street-101183499:1:6386068430"
            current_order = session.order
            url = f"/api/sessions/{session.id}/commands"
            request = {"seq": 1, "command": {"action": "accept", "order": offer.id}}
            result = client.post(url, json=request)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["command_error"], "pickup_unreachable")
            self.assertEqual(result.json()["phase"], "onboard")
            self.assertIs(session.order, current_order)
            self.assertIn(offer, session.offers)
            self.assertEqual(session.queue, [])
            self.assertEqual(client.post(url, json=request).json(), result.json())
            session.closed = set()
            self.assertIsNone(api_game.roads.route(
                api_game.roads.edges[session.edge],
                api_game.roads.edges[api_game.stops[offer.pickup].edge],
                session.history, session.closed,
            ))
            pickup = api_game.roads.edges[api_game.stops[offer.pickup].edge]
            session.edge = pickup.id
            session.point = api_game.roads.nodes[pickup.a]
            session.history = (pickup.way,)
            request["seq"] = 2
            accepted = client.post(url, json=request)
            self.assertEqual(accepted.status_code, 200)
            self.assertNotIn("command_error", accepted.json())
            self.assertEqual(session.queue, [offer])

    def test_live_waterloo_dead_end_does_not_fail_scheduled_offer_move(self):
        with TestClient(app) as client:
            initial = client.post("/api/sessions").json()
            session = api_game.sessions[initial["id"]]
            session.edge = "1079194348:0:1152660823"
            session.point = (764.8523060264388, -734.7486001717523)
            session.heading = -2.5490806065887543
            session.history = (api_game.roads.edges[session.edge].way,)
            session.closed = {30150244}
            session.elapsed = 165.01666666666722
            session.next_offer = 0
            session.next_citizen = math.inf
            session.paused = False
            with self.assertRaisesRegex(RuleError, "No reachable passenger trip"):
                api_game.make_order(session)
            url = f"/api/sessions/{session.id}/commands"
            request = {"seq": 1, "command": {
                "action": "move", "x": session.point[0], "y": session.point[1],
                "heading": session.heading, "speed": 0, "dt": .3,
            }}
            with self.assertLogs("game", level="WARNING"):
                moved = client.post(url, json=request)
            self.assertEqual(moved.status_code, 200)
            self.assertEqual(moved.json()["seq"], 1)
            self.assertAlmostEqual(moved.json()["elapsed"], 165.31666666666722)
            self.assertEqual(client.post(url, json=request).json(), moved.json())
            request["seq"] = 2
            continued = client.post(url, json=request)
            self.assertEqual(continued.status_code, 200)
            self.assertAlmostEqual(continued.json()["elapsed"], moved.json()["elapsed"] + .3)

    def test_move_visibility_reaches_hailing_logic_and_curb_arrival(self):
        with TestClient(app) as client:
            state = client.post("/api/sessions").json()
            url = f"/api/sessions/{state['id']}/commands"
            visible = [c["id"] for c in state["citizens"]
                       if math.dist(c["point"], (state["x"], state["y"])) <= 80]
            self.assertTrue(visible)
            resumed = client.post(url, json={
                "seq": 1, "command": {"action": "pause", "paused": False},
            })
            self.assertEqual(resumed.status_code, 200)
            move = {"action": "move", "x": state["x"], "y": state["y"],
                    "heading": state["heading"], "speed": 0, "dt": 19 / 60,
                    "visible_citizens": visible}
            with patch.object(api_game.sessions[state["id"]].rng, "random", return_value=0):
                approach = client.post(url, json={"seq": 2, "command": move})
            self.assertEqual(approach.status_code, 200)
            approaching = [c["id"] for c in approach.json()["citizens"] if c["motion"]["seeking_curb"]]
            self.assertTrue(approaching)
            self.assertFalse(any(c["hailing"] for c in approach.json()["citizens"]))
            self.assertEqual(approach.json()["elapsed"], approach.json()["citizens_at"])
            arrival_time = max(
                sum(math.dist(a, b) for a, b in zip(c["motion"]["points"], c["motion"]["points"][1:]))
                / c["motion"]["speed"]
                for c in approach.json()["citizens"] if c["id"] in approaching
            ) + .01
            arrived = client.post(url, json={
                "seq": 3, "command": {**move, "dt": arrival_time, "visible_citizens": []},
            })
            self.assertEqual(arrived.status_code, 200)
            hailing = [c for c in arrived.json()["citizens"] if c["id"] in approaching]
            self.assertTrue(all(c["hailing"] and c["motion"]["speed"] == 0 for c in hailing))

    def test_explicit_offer_id_and_new_door_schema(self):
        with TestClient(app) as client:
            response = client.post("/api/sessions")
            self.assertEqual(response.status_code, 200)
            state = response.json()
            url = f"/api/sessions/{state['id']}/commands"
            command = {"seq": 1, "command": {"action": "accept", "order": state["offers"][0]["id"]}}
            accepted = client.post(url, json=command)
            self.assertEqual(accepted.status_code, 200)
            self.assertEqual(accepted.json()["phase"], "pickup")
            self.assertEqual(client.post(url, json=command).json(), accepted.json())
            self.assertEqual(client.post(url, json={"seq": 2, "command": {"action": "door"}}).status_code, 422)
            invalid = client.post(url, json={"seq": 2, "command": {"action": "door", "citizen": "missing"}})
            self.assertEqual(invalid.status_code, 409)
            self.assertIn("Resume", invalid.json()["detail"])


if __name__ == "__main__":
    unittest.main()
