"""Business metrics: excess wait, slow zones, status. Skipped without pandas (CI)."""

import importlib.util
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

HAS_PANDAS = importlib.util.find_spec("pandas") is not None


def frame(rows):
    import pandas as pd

    df = pd.DataFrame(rows)
    df["mode"] = "Bus"
    df["route"] = df.get("route", "66")
    df["short"] = "bus 66"
    df["direction_id"] = 0
    return df


@unittest.skipUnless(HAS_PANDAS, "pandas not installed")
class BusinessTests(unittest.TestCase):
    def test_even_spacing_has_no_excess_wait(self):
        import business as B

        sp = B.spacing(frame([{"stop_sequence": s} for s in (5, 10, 15, 20)]))
        self.assertEqual(len(sp), 1)
        self.assertAlmostEqual(sp.iloc[0]["excess_wait"], 0.0)

    def test_bunched_spacing_has_excess_wait(self):
        import business as B

        # gaps 1 and 9: mean 5, std 4 -> CV 0.8 -> riders wait 64% longer than with even spacing
        sp = B.spacing(frame([{"stop_sequence": s} for s in (2, 3, 12)]))
        self.assertAlmostEqual(sp.iloc[0]["excess_wait"], 0.64)

    def test_layover_and_small_routes_are_left_out(self):
        import business as B

        self.assertTrue(
            B.spacing(frame([{"stop_sequence": s} for s in (1, 5, 9)])).empty
        )  # one is on layover -> only 2 left

    def test_slow_zones_ignore_stopped_buses(self):
        import business as B

        rows = [
            {
                "vehicle_id": "a",
                "latitude": 42.35,
                "longitude": -71.06,
                "est_kmh": 4.0,
                "moving": True,
                "stop_name": "Mass Ave",
            },
            {
                "vehicle_id": "b",
                "latitude": 42.3501,
                "longitude": -71.0601,
                "est_kmh": 6.0,
                "moving": True,
                "stop_name": "Mass Ave",
            },
            {
                "vehicle_id": "c",
                "latitude": 42.3502,
                "longitude": -71.0602,
                "est_kmh": 0.0,
                "moving": False,
                "stop_name": "Terminal",
            },
        ]
        z = B.slow_zones(frame(rows))
        self.assertEqual(len(z), 1)
        self.assertEqual(
            (z.iloc[0]["vehicles"], z.iloc[0]["kmh"], z.iloc[0]["place"]),
            (2, 5.0, "Mass Ave"),
        )
        self.assertAlmostEqual(z.iloc[0]["min_per_km"], 12.0)

    def test_status_against_targets(self):
        import business as B

        self.assertEqual(B.status("excess_wait", 0.20), "good")
        self.assertEqual(B.status("excess_wait", 0.30), "watch")
        self.assertEqual(B.status("excess_wait", 0.60), "action")
        self.assertEqual(B.status("bus_speed", 13.0), "good")
        self.assertEqual(B.status("bus_speed", 6.0), "action")
        self.assertEqual(B.status("bus_speed", float("nan")), "unknown")


if __name__ == "__main__":
    unittest.main()
