"""Dashboard analysis (bunching, crowding, data age). Skipped where pandas is not installed (CI)."""

import importlib.util
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

HAS_PANDAS = importlib.util.find_spec("pandas") is not None


def vehicle(vid, route, lat, lon, status="IN_TRANSIT_TO", direction=0, occupancy=None):
    return {
        "vehicle_id": vid,
        "label": vid,
        "route_id": route,
        "route_name": route,
        "current_status": status,
        "latitude": lat,
        "longitude": lon,
        "direction_id": direction,
        "occupancy_status": occupancy,
        "speed": None,
        "stop_name": None,
        "trip_headsign": None,
        "updated_at": "2026-12-02T05:00:00Z",
        "collected_at": "2026-12-02T05:00:10.000Z",
    }


@unittest.skipUnless(HAS_PANDAS, "pandas not installed")
class InsightTests(unittest.TestCase):
    def frame(self, rows):
        import insights
        import pandas as pd

        df = pd.DataFrame(rows)
        df["updated_at"] = pd.to_datetime(df["updated_at"], utc=True)
        return insights, insights.prepare(df)

    def test_mode_from_route_id(self):
        import insights

        self.assertEqual(
            [
                insights.mode(r)
                for r in ["Red", "Green-C", "CR-Fitchburg", "Boat-F1", "66", None]
            ],
            ["Subway", "Light rail", "Commuter rail", "Ferry", "Bus", "No route"],
        )

    def test_bunching_needs_same_route_direction_and_both_moving(self):
        ins, df = self.frame(
            [
                vehicle("a", "66", 42.3500, -71.1000),
                vehicle("b", "66", 42.3505, -71.1000),  # ~55 m from a: bunched
                vehicle("c", "66", 42.3501, -71.1000, direction=1),  # other direction
                vehicle("d", "66", 42.3502, -71.1000, status="STOPPED_AT"),  # stopped
                vehicle("e", "1", 42.3500, -71.1000),  # other route
                vehicle("f", "66", 42.3600, -71.1000),  # ~1.1 km away
            ]
        )
        pairs = ins.bunching(df)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(
            {pairs.iloc[0]["vehicle_a"], pairs.iloc[0]["vehicle_b"]}, {"a", "b"}
        )
        self.assertTrue(50 < pairs.iloc[0]["distance_m"] < 60)

    def test_crowding_counts_only_reporting_vehicles(self):
        ins, df = self.frame(
            [
                vehicle("a", "66", 42.35, -71.1, occupancy="MANY_SEATS_AVAILABLE"),
                vehicle("b", "66", 42.36, -71.1, occupancy="STANDING_ROOM_ONLY"),
                vehicle("c", "Red", 42.37, -71.1),
            ]
        )
        levels, coverage, crowded = ins.occupancy(df)
        self.assertEqual(int(levels["vehicles"].sum()), 2)
        self.assertAlmostEqual(coverage, 2 / 3)
        self.assertEqual(crowded.iloc[0]["route"], "66")

    def test_data_age(self):
        ins, df = self.frame([vehicle("a", "66", 42.35, -71.1)])
        self.assertEqual(ins.lag_stats(df)["median"], 10.0)


if __name__ == "__main__":
    unittest.main()
