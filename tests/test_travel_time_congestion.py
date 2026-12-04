import unittest

from travel_time_congestion import TravelTimeCongestion


class TravelTimeCongestionTests(unittest.TestCase):
    def test_completed_traversals_are_smoothed_and_exclude_nontraffic_delay(self):
        model = TravelTimeCongestion(smoothing=.5)
        model.observe("east", 30, 0, excluded=10)
        model.observe("east", 40, 10)
        result = model.get("east", 20, 10)
        self.assertEqual((result.seconds, result.source, result.age), (30, "measured", 0))
        self.assertTrue(result.congested)
        self.assertIsNone(model.get("west", 20, 10))

    def test_ongoing_and_stopped_waits_accumulate_without_double_counting(self):
        model = TravelTimeCongestion(expiry=30)
        model.observe("road", 25, 0)
        model.start_wait("road", "car", 1)
        self.assertEqual(model.get("road", 20, 6).seconds, 25)
        ongoing = model.get("road", 20, 14)
        self.assertEqual((ongoing.seconds, ongoing.source, ongoing.age), (33, "wait", 0))
        self.assertTrue(ongoing.congested)
        model.stop_wait("road", "car", 14)
        stopped = model.get("road", 20, 19)
        self.assertEqual((stopped.seconds, stopped.source, stopped.age), (33, "wait", 5))
        self.assertAlmostEqual(stopped.confidence, .8 * 25 / 30)
        model.start_wait("road", "car", 19)
        self.assertEqual(model.get("road", 20, 24).seconds, 38)
        model.clear_wait("road", "car")
        self.assertEqual(model.get("road", 20, 24).seconds, 25)

    def test_waits_are_independent_and_expire_after_stopping(self):
        model = TravelTimeCongestion(expiry=10)
        model.start_wait("road", "a", 0)
        model.start_wait("road", "b", 1)
        model.stop_wait("road", "a", 4)
        model.stop_wait("road", "b", 6)
        self.assertEqual(model.get("road", 10, 7).seconds, 15)
        self.assertEqual(model.get("road", 10, 14).seconds, 15)
        self.assertIsNone(model.get("road", 10, 16))

    def test_resuming_an_expired_wait_starts_fresh(self):
        model = TravelTimeCongestion(expiry=10)
        model.start_wait("road", "car", 0)
        model.stop_wait("road", "car", 5)
        model.start_wait("road", "car", 15)
        self.assertEqual(model.get("road", 10, 16).seconds, 11)

    def test_expired_evidence_is_pruned_without_revisiting_each_road(self):
        model = TravelTimeCongestion(expiry=10)
        for road in range(50):
            model.observe(road, 20, 0)
            model.estimate(road, 15, 0, confidence=.5)
            model.start_wait(road, "stopped", 0)
            model.stop_wait(road, "stopped", 0)
            model.get(road, 10, 0)
        model.start_wait("active", "car", 0)
        model.estimate("fresh", 10, 10, confidence=.5)
        self.assertEqual(list(model._measured), [])
        self.assertEqual(list(model._estimated), ["fresh"])
        self.assertEqual(list(model._waits), [("active", "car")])
        self.assertEqual(model._congested, {})
        self.assertEqual(model.get("active", 10, 10).seconds, 20)

    def test_estimates_have_age_confidence_and_fallback_after_measurement_expires(self):
        model = TravelTimeCongestion(expiry=10)
        model.observe("road", 20, 0)
        model.estimate("road", 30, 5, confidence=.6)
        self.assertEqual(model.get("road", 10, 9).source, "measured")
        estimated = model.get("road", 10, 10)
        self.assertEqual((estimated.seconds, estimated.source, estimated.age), (30, "estimated", 5))
        self.assertAlmostEqual(estimated.confidence, .3)
        self.assertIsNone(model.get("road", 10, 15))

    def test_stale_samples_do_not_contaminate_new_observations(self):
        model = TravelTimeCongestion(expiry=10)
        model.observe("road", 100, 0)
        self.assertTrue(model.get("road", 10, 0).congested)
        model.observe("road", 13, 10)
        result = model.get("road", 10, 10)
        self.assertEqual(result.seconds, 13)
        self.assertFalse(result.congested)
        model.estimate("other", 100, 10, confidence=.5)
        model.estimate("other", 20, 20, confidence=.5)
        self.assertEqual(model.get("other", 10, 20).seconds, 20)

    def test_hysteresis_and_estimate_smoothing(self):
        model = TravelTimeCongestion(smoothing=.5)
        model.estimate("road", 14, 0, confidence=1)
        self.assertFalse(model.get("road", 10, 0).congested)
        model.estimate("road", 18, 1, confidence=1)
        self.assertEqual(model.get("road", 10, 1).seconds, 16)
        self.assertTrue(model.get("road", 10, 1).congested)
        model.estimate("road", 10, 2, confidence=1)
        self.assertTrue(model.get("road", 10, 2).congested)
        model.estimate("road", 11, 3, confidence=1)
        self.assertFalse(model.get("road", 10, 3).congested)

    def test_confidence_and_age_reduce_congestion_state_without_erasing_evidence(self):
        model = TravelTimeCongestion(expiry=100)
        model.estimate("road", 100, 0, confidence=.01)
        low_confidence = model.get("road", 10, 0)
        self.assertEqual(low_confidence.seconds, 100)
        self.assertEqual(low_confidence.confidence, .01)
        self.assertFalse(low_confidence.congested)

        model.estimate("road", 100, 1, confidence=1)
        self.assertTrue(model.get("road", 10, 1).congested)
        stale = model.get("road", 99, 99)
        self.assertEqual(stale.source, "estimated")
        self.assertFalse(stale.congested)

    def test_invalid_inputs_and_wait_lifecycle(self):
        model = TravelTimeCongestion()
        for value in (0, -1, float("nan"), float("inf"), True, 10 ** 400):
            with self.subTest(value=value), self.assertRaises(ValueError):
                model.observe("road", value, 0)
        with self.assertRaises(ValueError):
            model.observe("road", 10, 0, excluded=10)
        with self.assertRaises(ValueError):
            model.estimate("road", 10, 0, confidence=1.1)
        with self.assertRaises(ValueError):
            model.stop_wait("road", "car", 0)
        model.start_wait("road", "car", 5)
        with self.assertRaises(ValueError):
            model.start_wait("road", "car", 10)
        with self.assertRaises(ValueError):
            model.get("road", 10, 4)
        self.assertEqual(model.get("road", 10, 6).seconds, 11)


if __name__ == "__main__":
    unittest.main()
