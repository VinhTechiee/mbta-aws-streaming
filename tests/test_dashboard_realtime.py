"""Real-time engine: events from snapshot diffs, GPS speed, trails. Skipped without pandas."""

import importlib.util
import sys
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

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
        first = [v("a", 42.350, "STOPPED_AT"), v("b", 42.360), v("gone", 42.30)]
        self.assertTrue(e.ingest(self.snap(first, "05:00:05")))
        self.assertFalse(
            e.ingest(self.snap(first, "05:00:05")),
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


def item(vid, minute=0, **payload):
    """A row of the `latest` table as boto3 returns it."""
    stamp = f"2026-12-08T00:{minute:02d}:00.000Z"
    base = {
        "id": vid,
        "label": vid,
        "latitude": Decimal("42.3"),
        "longitude": Decimal("-71.0"),
        "route_id": "Red",
        "route_name": "Red Line",
    }
    return {
        "payload": {**base, **payload},
        "effective_updated_at": stamp,
        "collected_at": stamp,
    }


@unittest.skipUnless(HAS_PANDAS, "pandas not installed")
class LiveFeedTests(unittest.TestCase):
    """What the pipeline can really put in the table, from the feed to the engine."""

    def feed(self, *snapshots):
        from data_sources import records_from_dynamodb_items
        from feed import LiveFeed
        from realtime import Engine

        feed = LiveFeed(Engine())
        for rows in snapshots:
            feed._ingest(records_from_dynamodb_items(rows))
        return feed

    def shown(self, feed):
        return sorted(feed.engine.view()["df"]["vehicle_id"])

    def test_vehicles_with_missing_text_do_not_break_the_engine(self):
        import business as B
        import realtime as R

        nowhere = {"route_id": None, "route_name": None, "label": None}
        feed = self.feed(
            [
                item("a", current_status="IN_TRANSIT_TO", stop_name="Park"),
                item("b", **nowhere),
            ],
            [
                item("a", 1, current_status="STOPPED_AT"),
                item("b", 1, **nowhere),
                item("c", 1, **nowhere),
            ],
        )
        view = feed.engine.view()
        texts = [event["text"] for event in view["events"]]
        self.assertIn("a (Red Line) arrived at a stop", texts)
        self.assertIn("c entered service on (no route)", texts)
        self.assertFalse([t for t in texts if "nan" in t])
        self.assertEqual(
            [R.line_key(route) for route in view["df"]["route_id"]],
            ["Red", "Bus", "Bus"],
        )
        B.scorecard(view["df"], view["pairs"], B.spacing(view["df"]))

    def test_bad_values_hide_one_row_or_field_not_the_whole_refresh(self):
        feed = self.feed(
            [
                item("good"),
                item("text-position", latitude="wrong"),
                item("off-the-map", longitude=Decimal("999")),
                item("bad-extras", speed="fast", direction_id="x", stop_name=7),
                {"payload": "not an object", "collected_at": "2026-12-08T00:00:00Z"},
                {**item("no-time"), "collected_at": "yesterday"},
            ]
        )
        self.assertEqual(self.shown(feed), ["bad-extras", "good"])
        self.assertEqual(feed.status()["hidden"], 4)
        row = feed.engine.view()["df"].set_index("vehicle_id").loc["bad-extras"]
        self.assertTrue(row[["speed", "direction_id", "stop_name"]].isna().all())

    def test_empty_response_removes_the_vehicles(self):
        feed = self.feed([item("a")], [])
        self.assertIsNone(feed.engine.view())
        self.assertIsNotNone(feed.status()["age"], "the source did answer")
        feed = self.feed([item("a")], [item("a", 1, latitude=None)])
        self.assertIsNone(feed.engine.view(), "nothing left that has a position")

    def test_vehicle_ageing_out_is_removed_while_newest_time_is_unchanged(self):
        feed = self.feed(
            [item("old", 0), item("new", 5)],
            [item("new", 5)],
        )
        self.assertEqual(self.shown(feed), ["new"])

    def test_only_recent_data_from_a_connected_source_is_live(self):
        import insights as I
        import pandas as pd

        captured = pd.Timestamp("2026-12-08T00:00:00Z")

        def state(seconds, connected=True):
            now = captured + pd.Timedelta(seconds=seconds)
            return I.feed_state(captured, now, connected)

        self.assertEqual(state(70), "LIVE")
        self.assertEqual(state(70, connected=False), "RECONNECTING")
        self.assertEqual(state(181), "STALE")
        self.assertEqual(state(181, connected=False), "STALE")
        self.assertEqual(self.feed([item("a")]).engine.view()["captured_at"], captured)


HAS_STREAMLIT = importlib.util.find_spec("streamlit") is not None


@unittest.skipUnless(HAS_PANDAS and HAS_STREAMLIT, "streamlit not installed")
class PageStateTests(unittest.TestCase):
    """dashboard/app.py itself, with the background feed replaced by fixed rows."""

    def page(self, *snapshots):
        import streamlit as st
        from data_sources import records_from_dynamodb_items
        from feed import LiveFeed
        from streamlit.testing.v1 import AppTest

        def start(feed):
            feed.connected = True
            for rows in snapshots:
                feed._ingest(records_from_dynamodb_items(rows))
            return feed

        app_file = Path(__file__).resolve().parents[1] / "dashboard" / "app.py"
        with patch.object(LiveFeed, "start", start):
            st.cache_resource.clear()
            app = AppTest.from_file(str(app_file), default_timeout=90).run()
        self.assertEqual([e.message for e in app.exception], [])
        text = " ".join(
            element.value
            for kind in (app.markdown, app.caption, app.info, app.warning)
            for element in kind
        )
        return app, text

    def rows(self, seconds_ago):
        stamp = datetime.now(UTC) - timedelta(seconds=seconds_ago)
        row = item("a", current_status="IN_TRANSIT_TO")
        row["collected_at"] = row["effective_updated_at"] = stamp.isoformat()
        return [row]

    def test_each_data_state_is_labelled(self):
        _, text = self.page()
        self.assertIn("Connecting", text)

        app, text = self.page(self.rows(30))
        self.assertIn("</span>LIVE</span>", text)
        self.assertIn("measures need action", text)

        app, text = self.page(self.rows(600))
        self.assertIn("</span>STALE</span>", text)
        self.assertIn("Not live", text)
        self.assertIn("No suggestions while the data is old", text)
        self.assertNotIn("measures need action", text)

        app, text = self.page(self.rows(30), [])
        self.assertIn("No vehicles right now", text)
        self.assertEqual(len(app.metric), 0, "the old vehicles are gone")


if __name__ == "__main__":
    unittest.main()
