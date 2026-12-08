"""Real-time processing of the vehicle feed.

Every refresh hands a new snapshot to `Engine.ingest`. The engine compares it with the
previous snapshot and turns the differences into events (arrived, departed, entered or
left service, bunching formed or cleared, crowding changed). It also estimates speed
from GPS movement, keeps short trails for the map, and records how long processing took.

Pure pandas, no Streamlit, so it can be tested.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field

import pandas as pd

import business as B
import insights as I

TRAIL_MINUTES = 5  # how much path each vehicle drags behind it on the map
MAX_SNAPSHOTS = 200  # enough for 5 minutes at a 2 s tick
MAX_EVENTS = 400
MAX_KMH = 120  # GPS jumps faster than this are ignored

# Event kinds in a fixed order: the chart colors follow this order, never the counts.
EVENT_KINDS = ["arrived", "departed", "entered", "left", "bunching", "crowding"]
EVENT_ICONS = {"arrived": "🛑", "departed": "🚀", "entered": "🟢", "left": "⚫", "bunching": "🧲", "crowding": "👥"}

# Line colors, brightened a little so they read on a dark map.
LINE_COLORS = {
    "Red": (230, 57, 70),
    "Mattapan": (230, 57, 70),
    "Orange": (255, 140, 0),
    "Blue": (64, 140, 255),
    "Green": (0, 184, 92),
    "Commuter rail": (186, 104, 200),
    "Ferry": (0, 188, 212),
    "Bus": (255, 199, 44),
}
LEGEND = ["Red", "Orange", "Blue", "Green", "Commuter rail", "Bus", "Ferry"]


def line_key(route_id: str | None) -> str:
    r = I.text(route_id) or ""
    for prefix in ("Red", "Mattapan", "Orange", "Blue", "Green"):
        if r.startswith(prefix):
            return prefix
    m = I.mode(r)
    return m if m in LINE_COLORS else "Bus"


def line_color(route_id: str | None) -> list[int]:
    return list(LINE_COLORS[line_key(route_id)])


def _name(row) -> str:
    return I.text(row["label"]) or str(row["vehicle_id"])


@dataclass
class Engine:
    snapshots: deque = field(default_factory=lambda: deque(maxlen=MAX_SNAPSHOTS))
    events: deque = field(default_factory=lambda: deque(maxlen=MAX_EVENTS))
    stats: list = field(default_factory=list)
    speeds: dict = field(default_factory=dict)  # vehicle_id -> last estimated km/h
    arrivals: dict = field(default_factory=dict)  # vehicle_id -> (stop key, time seen arriving there, or None)
    first_stamp: pd.Timestamp | None = None
    total_records: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    # ---------- ingest ----------
    def ingest(self, raw: pd.DataFrame) -> bool:
        """Process one snapshot. Returns False if it was already processed."""
        stamp = raw["collected_at"].max()
        # Compare every row, not only the newest time: vehicles can drop out while it stays the same.
        seen = frozenset(zip(raw["vehicle_id"], raw["collected_at"]))
        with self.lock:
            if self.snapshots and self.snapshots[-1]["seen"] == seen:
                return False
            t0 = time.perf_counter()
            curr = I.prepare(raw).drop_duplicates("vehicle_id").set_index("vehicle_id", drop=False)
            # Short route names read better in a feed: "bus 70" instead of the long bus route name.
            curr["short"] = curr["route"].where(curr["mode"] != "Bus", "bus " + curr["route_id"].fillna(""))
            now = pd.Timestamp(stamp)
            prev = self.snapshots[-1]["df"] if self.snapshots else None

            if self.first_stamp is None:
                self.first_stamp = now

            self._estimate_speeds(prev, curr)
            curr["est_kmh"] = curr["vehicle_id"].map(self.speeds)
            self._track_stops(prev, curr, now)
            pairs = I.bunching(curr.reset_index(drop=True))
            watched = (now - self.first_stamp).total_seconds()
            kpis = B.scorecard(curr.reset_index(drop=True), pairs, B.spacing(curr.reset_index(drop=True)), watched)
            new_events = self._diff(prev, curr, pairs, now) if prev is not None else []
            self.events.extend(new_events)

            ms = (time.perf_counter() - t0) * 1000
            self.total_records += len(curr)
            bus = curr.loc[curr["mode"] == "Bus", "est_kmh"].dropna()
            self.stats.append({
                "time": now.tz_convert(I.BOSTON).tz_localize(None),
                "records": len(curr),
                "events": len(new_events),
                "ms": ms,
                "vehicles": len(curr),
                "moving": float(curr["moving"].mean()),
                "bunched": len(pairs),
                "bus_kmh": float(bus.median()) if len(bus) else None,
                **{k: sum(e["kind"] == k for e in new_events) for k in EVENT_KINDS},
                **{f"kpi_{k}": v for k, v in kpis.items()},
            })
            del self.stats[:-1800]
            self.snapshots.append({"stamp": stamp, "seen": seen, "df": curr, "pairs": pairs})
            return True

    def reset(self) -> None:
        """Forget the current vehicles: the source answered and has none to show."""
        with self.lock:
            self.snapshots.clear()
            self.speeds.clear()
            self.arrivals.clear()
            self.first_stamp = None

    def _estimate_speeds(self, prev: pd.DataFrame | None, curr: pd.DataFrame) -> None:
        """km/h from the distance moved between two GPS reports of the same vehicle."""
        if prev is None:
            return
        # add_suffix matches the old rsuffix result; rsuffix is deprecated in pandas 3.
        both = curr.join(prev[["latitude", "longitude", "updated_at"]].add_suffix("_prev"), how="inner")
        dt = (both["updated_at"] - both["updated_at_prev"]).dt.total_seconds()
        moved = both[dt >= 5]
        if moved.empty:
            return
        dist = I._haversine_m(moved["latitude_prev"], moved["longitude_prev"], moved["latitude"], moved["longitude"])
        kmh = dist / dt[dt >= 5] * 3.6
        for vid, v in kmh[kmh <= MAX_KMH].items():
            self.speeds[vid] = round(float(v), 1)
        for vid in set(self.speeds) - set(curr.index):
            self.speeds.pop(vid, None)

    def _track_stops(self, prev: pd.DataFrame | None, curr: pd.DataFrame, now: pd.Timestamp) -> None:
        """Add `dwell_s`: seconds each vehicle has stood at its current stop, counted from when we saw it arrive.

        A vehicle only gets a time if it was moving in the previous snapshot and is stopped now. A vehicle that
        was already standing when we started watching, or that switched to a new trip while standing (a layover
        at the end of the line changes its stop sequence), gets NaN and never counts as held.
        """
        # Fill gaps first: missing values stay missing as text, and missing never equals itself.
        seq = curr["stop_sequence"].fillna(-1).astype(str) if "stop_sequence" in curr else ""
        keys = curr["stop_name"].fillna("").astype(str) + "#" + seq
        arrivals = {}
        for vid in curr.index[(curr["current_status"] == "STOPPED_AT").values]:
            key, old = keys[vid], self.arrivals.get(vid)
            if old is not None and old[0] == key:
                arrivals[vid] = old  # still at the same stop
            else:
                seen = prev is not None and vid in prev.index and prev.at[vid, "current_status"] != "STOPPED_AT"
                arrivals[vid] = (key, now if seen else None)
        self.arrivals = arrivals
        curr["dwell_s"] = [
            (now - arrivals[vid][1]).total_seconds() if vid in arrivals and arrivals[vid][1] is not None else float("nan")
            for vid in curr.index
        ]

    def _diff(self, prev: pd.DataFrame, curr: pd.DataFrame, pairs: pd.DataFrame, now: pd.Timestamp) -> list[dict]:
        out: list[dict] = []

        def add(kind, row, text):
            out.append({
                "time": now.tz_convert(I.BOSTON).strftime("%H:%M:%S"),
                "kind": kind,
                "icon": EVENT_ICONS[kind],
                "route": row["short"],
                "color": line_color(row["route_id"]),
                "text": text,
            })

        for vid in curr.index.difference(prev.index):
            r = curr.loc[vid]
            add("entered", r, f"{_name(r)} entered service on {r['short']}")
        for vid in prev.index.difference(curr.index):
            r = prev.loc[vid]
            add("left", r, f"{_name(r)} left service on {r['short']}")

        both = curr.index.intersection(prev.index)
        p, c = prev.loc[both], curr.loc[both]
        for vid in both[(p["current_status"] != "STOPPED_AT").values & (c["current_status"] == "STOPPED_AT").values]:
            r = c.loc[vid]
            add("arrived", r, f"{_name(r)} ({r['short']}) arrived at {I.text(r['stop_name']) or 'a stop'}")
        for vid in both[(p["current_status"] == "STOPPED_AT").values & (c["current_status"] != "STOPPED_AT").values]:
            r, was = c.loc[vid], p.loc[vid]
            add("departed", r, f"{_name(r)} ({r['short']}) departed {I.text(was['stop_name']) or 'its stop'}")

        order = {lvl: i for i, lvl in enumerate(I.OCCUPANCY_ORDER)}
        for vid in both:
            a, b = p.loc[vid, "occupancy_status"], c.loc[vid, "occupancy_status"]
            if a in order and b in order and a != b:
                r = c.loc[vid]
                trend = "fuller" if order[b] > order[a] else "emptier"
                add("crowding", r, f"{_name(r)} on {r['short']} is {trend}: {b.replace('_', ' ').lower()}")

        key = lambda d: {(x["route"], *sorted((x["vehicle_a"], x["vehicle_b"]))) for _, x in d.iterrows()}  # noqa: E731
        before = key(self.snapshots[-1]["pairs"])
        for _, x in pairs.iterrows():
            if (x["route"], *sorted((x["vehicle_a"], x["vehicle_b"]))) not in before:
                row = curr.loc[curr["route"] == x["route"]].iloc[0]
                add("bunching", row, f"Bunching: {x['vehicle_a']} and {x['vehicle_b']} on {row['short']}, {x['distance_m']} m apart")
        return out

    # ---------- views (called from the page while the feed thread writes) ----------
    def view(self) -> dict | None:
        """A consistent copy of everything the page needs, taken under the lock."""
        with self.lock:
            if not self.snapshots:
                return None
            s = self.snapshots[-1]
            return {
                "captured_at": pd.Timestamp(s["stamp"]),
                "df": s["df"].reset_index(drop=True),
                "pairs": s["pairs"],
                "stats": pd.DataFrame(self.stats),
                "events": list(self.events),
                "trails": self._trails(),
                "speeds": len(self.speeds),
                "total_records": self.total_records,
                "watched_s": (pd.Timestamp(s["stamp"]) - self.first_stamp).total_seconds(),
            }

    def _trails(self) -> pd.DataFrame:
        """One path per vehicle over the last TRAIL_MINUTES (only vehicles that moved)."""
        if len(self.snapshots) < 2:
            return pd.DataFrame(columns=["vehicle_id", "path", "color"])
        cutoff = pd.Timestamp(self.snapshots[-1]["stamp"]) - pd.Timedelta(minutes=TRAIL_MINUTES)
        recent = [s for s in self.snapshots if pd.Timestamp(s["stamp"]) >= cutoff]
        pts = pd.concat([s["df"][["vehicle_id", "longitude", "latitude", "route_id"]] for s in recent], ignore_index=True)
        rows = []
        for vid, g in pts.groupby("vehicle_id", sort=False):
            path = g[["longitude", "latitude"]].drop_duplicates().values.tolist()
            if len(path) >= 2:
                rows.append({"vehicle_id": vid, "path": path, "color": line_color(g["route_id"].iloc[-1]) + [170]})
        return pd.DataFrame(rows, columns=["vehicle_id", "path", "color"])

    def trails(self) -> pd.DataFrame:
        with self.lock:
            return self._trails()
