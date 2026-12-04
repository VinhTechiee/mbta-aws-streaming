"""Real-time engine: events from snapshot diffs, GPS speed, trails. Skipped without pandas (CI)."""

import importlib.util
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

HAS_PANDAS = importlib.util.find_spec("pandas") is not None


def v(
    vid,
    lat,
    status="IN_TRANSIT_TO",
    stop="Stop A",
    updated="05:00:00",
    occupancy="MANY_SEATS_AVAILABLE",
):
    return {
        "vehicle_id": vid,
        "label": vid,
        "route_id": "66",
        "route_name": "Harvard - Nubian",
        "current_status": status,
        "stop_name": stop,
        "latitude": lat,
        "longitude": -71.1,
        "direction_id": 0,
        "occupancy_status": occupancy,
        "speed": None,
        "trip_headsign": None,
        "updated_at": f"2026-12-02T{updated}Z",
    }


@unittest.skipUnless(HAS_PANDAS, "pandas not installed")
class EngineTests(unittest.TestCase):
    def snap(self, rows, collected):
        import pandas as pd

        df = pd.DataFrame(rows)
        df["updated_at"] = pd.to_datetime(df["updated_at"], utc=True)
        df["collected_at"] = f"2026-12-02T{collected}.000Z"
        return df

    def test_events_speed_and_trails(self):
        from realtime import Engine

        e = Engine()
        self.assertTrue(
            e.ingest(
                self.snap(
                    [v("a", 42.350, "STOPPED_AT"), v("b", 42.360), v("gone", 42.30)],
                    "05:00:05",
                )
            )
        )
        self.assertFalse(
            e.ingest(self.snap([v("a", 42.350)], "05:00:05")),
            "same snapshot is processed once",
        )
        self.assertEqual(len(e.events), 0, "no events from the first snapshot")

        e.ingest(
            self.snap(
                [
                    v(
                        "a", 42.351, updated="05:00:10"
                    ),  # departed, moved ~111 m in 10 s
                    v(
                        "b",
                        42.360,
                        "STOPPED_AT",
                        stop="Stop B",
                        occupancy="STANDING_ROOM_ONLY",
                    ),  # arrived, fuller
                    v("new", 42.40),  # entered
                ],
                "05:00:15",
            )
        )
        kinds = sorted(ev["kind"] for ev in e.events)
        self.assertEqual(kinds, ["arrived", "crowding", "departed", "entered", "left"])
        self.assertIn(
            "bus 66", next(ev["text"] for ev in e.events if ev["kind"] == "arrived")
        )
        self.assertAlmostEqual(e.speeds["a"], 40.0, delta=1.0)  # 111 m / 10 s = 40 km/h
        self.assertEqual(list(e.trails()["vehicle_id"]), ["a"])
        self.assertEqual(e.stats[-1]["events"], 5)

    def test_held_counts_only_vehicles_seen_arriving(self):
        import business as B
        from realtime import Engine

        def turn(
            status, seq
        ):  # reaches the end of the line, then starts a new trip there
            return {**v("turn", 42.37, status, stop="End"), "stop_sequence": seq}

        e = Engine()
        e.ingest(
            self.snap(
                [
                    v("a", 42.35),
                    v("lay", 42.36, "STOPPED_AT"),
                    turn("IN_TRANSIT_TO", 19),
                ],
                "05:00:00",
            )
        )
        e.ingest(
            self.snap(
                [
                    v("a", 42.35, "STOPPED_AT", stop="Stop B"),  # seen arriving
                    v("lay", 42.36, "STOPPED_AT"),  # already standing when we started
                    turn("STOPPED_AT", 20),  # seen arriving at the last stop
                ],
                "05:00:05",
            )
        )
        e.ingest(
            self.snap(
                [
                    v("a", 42.35, "STOPPED_AT", stop="Stop B"),
                    v("lay", 42.36, "STOPPED_AT"),
                    turn("STOPPED_AT", 1),  # new trip while standing: a layover
                ],
                "05:04:05",
            )
        )
        df = e.view()["df"].set_index("vehicle_id")
        self.assertEqual(list(B.held(df).index), ["a"])
        self.assertAlmostEqual(df.at["a", "dwell_s"], 240.0)
        self.assertAlmostEqual(e.stats[-1]["kpi_held"], 1 / 3)

    def test_held_needs_three_minutes_of_watching(self):
        import business as B
        from realtime import Engine

        e = Engine()
        e.ingest(self.snap([v("a", 42.35)], "05:00:00"))
        e.ingest(self.snap([v("a", 42.35, "STOPPED_AT")], "05:00:05"))
        self.assertEqual(B.status("held", e.stats[-1]["kpi_held"]), "unknown")

    def test_stream_events_update_state(self):
        """MBTA server-sent events (reset/add/update/remove) keep an up-to-date vehicle set."""
        import data_sources as D
        from feed import LiveFeed
        from realtime import Engine

        def res(vid, lat, stop="s1"):
            return {
                "type": "vehicle",
                "id": vid,
                "attributes": {
                    "label": vid,
                    "latitude": lat,
                    "longitude": -71.1,
                    "current_status": "STOPPED_AT",
                    "updated_at": "2026-12-02T05:00:00Z",
                },
                "relationships": {
                    "route": {"data": {"id": "Red"}},
                    "stop": {"data": {"id": stop}},
                    "trip": {"data": None},
                },
            }

        f = LiveFeed(Engine())
        f._apply(
            "reset",
            [
                res("a", 42.35),
                res("b", 42.36),
                {"type": "route", "id": "Red", "attributes": {"long_name": "Red Line"}},
                {"type": "stop", "id": "s1", "attributes": {"name": "Park Street"}},
            ],
        )
        f._apply("update", res("a", 42.40))
        f._apply("add", res("c", 42.37))
        f._apply("remove", {"type": "vehicle", "id": "b"})
        records = {
            r["vehicle_id"]: r
            for r in D.parse_vehicles(
                list(f._vehicles.values()), f._included, D.now_iso()
            )
        }
        self.assertEqual(sorted(records), ["a", "c"])
        self.assertEqual(records["a"]["latitude"], 42.40)
        self.assertEqual(
            (records["a"]["route_name"], records["a"]["stop_name"]),
            ("Red Line", "Park Street"),
        )
        self.assertTrue(f._dirty)


if __name__ == "__main__":
    unittest.main()
