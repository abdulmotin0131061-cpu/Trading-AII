import unittest

from guardian.market_truth import classify_market_direction


class MarketTruthTests(unittest.TestCase):
    def test_up_down_flat(self):
        self.assertEqual(classify_market_direction(100, 101), "UP")
        self.assertEqual(classify_market_direction(100, 99), "DOWN")
        self.assertEqual(classify_market_direction(100, 100), "FLAT")

    def test_neutral_threshold_is_in_basis_points(self):
        self.assertEqual(
            classify_market_direction(100, 100.01, neutral_threshold_bps=1),
            "FLAT",
        )
        self.assertEqual(
            classify_market_direction(100, 100.02, neutral_threshold_bps=1),
            "UP",
        )

    def test_invalid_inputs_rejected(self):
        for entry, exit_price, threshold in [
            (0, 1, 0), (1, -1, 0), (float("nan"), 1, 0),
            (1, 2, float("inf")), (1, 2, -1),
        ]:
            with self.subTest(entry=entry, exit=exit_price, threshold=threshold):
                with self.assertRaises(ValueError):
                    classify_market_direction(
                        entry, exit_price, neutral_threshold_bps=threshold
                    )


if __name__ == "__main__":
    unittest.main()
