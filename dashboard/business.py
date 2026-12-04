"""Business metrics for the dashboard's scorecard and actions. Pure pandas, so it can be tested.

The three ideas:
- Excess wait. With vehicles every H minutes on average, a rider who turns up at random waits
  E[W] = H/2 * (1 + CV^2), where CV is how uneven the gaps are (std / mean). Perfectly even
  spacing gives H/2. So CV^2 is "how much longer riders wait than they would with even
  spacing". Gaps are measured in stops between consecutive vehicles on a route and direction.
- Slow zones. 500 m map cells where buses move slowest (GPS speed from the real-time engine),
  turned into minutes lost per km.
- Scorecard. Each metric against a target, with a status.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

import insights as I

SPACING_MODES = ["Bus", "Subway", "Light rail"]
MIN_VEHICLES = 3  # a route direction needs at least this many vehicles to measure spacing
CELL_M = 500
MIN_ZONE_VEHICLES = 2

# Targets are working assumptions for the demo; change them here.
# "what" is the plain-language meaning shown under each metric, "how" is the exact measure (shown on hover),
# and "na" says why there is no value yet.
TARGETS = {
    "held": {
        "target": 0.05, "better": "lower", "label": "Vehicles held at a stop", "fmt": "{:.1%}",
        "what": "Share of buses and trains standing at the same stop for over 3 minutes. Riders on board are going nowhere.",
        "how": "Vehicles seen arriving at a stop (moving, then stopped) that are still there more than 3 minutes later. "
               "Layovers at the end of a line are left out, because the vehicle starts a new trip there instead of arriving. "
               "Commuter rail and ferries are left out too: long station stops are normal for them.",
        "na": "Needs 3 minutes of watching after the dashboard starts.",
    },
    "excess_wait": {
        "target": 0.25, "better": "lower", "label": "Excess wait from uneven spacing", "fmt": "{:+.0%}",
        "what": "How much longer riders wait because vehicles on a route are unevenly spaced. 0% means perfectly even.",
        "how": "CV² of the gaps (in stops) between consecutive vehicles on a route direction, averaged over routes. "
               "Needs 3 or more vehicles on a route direction.",
        "na": "No route has 3 or more vehicles in one direction right now (normal overnight).",
    },
    "bunch_rate": {
        "target": 0.05, "better": "lower", "label": "Moving vehicles in a bunch", "fmt": "{:.1%}",
        "what": "Share of moving vehicles running right behind another on the same route. They arrive together, then leave a long gap.",
        "how": "Moving vehicles in a pair under 250 m apart, on the same route and direction.",
        "na": "No moving vehicles right now.",
    },
    "bus_speed": {
        "target": 12.0, "better": "higher", "label": "Bus running speed (GPS)", "fmt": "{:.1f} km/h",
        "what": "Typical speed of buses between stops. Low means traffic is holding them up.",
        "how": "Median speed of buses moving between stops: distance between two GPS reports ÷ time between them.",
        "na": "Needs two GPS reports from the same bus, about 10 s after start.",
    },
    "crowded": {
        "target": 0.10, "better": "lower", "label": "Vehicles crowded", "fmt": "{:.0%}",
        "what": "Share of vehicles so full that riders have to stand.",
        "how": "Vehicles at standing room only or worse, out of those that report how full they are (almost only buses).",
        "na": "No vehicle is reporting how full it is right now.",
    },
    "fragile": {
        "target": 0.30, "better": "lower", "label": "Routes running a single vehicle", "fmt": "{:.0%}",
        "what": "Share of routes with only one vehicle running. If it breaks down, that route has no service.",
        "how": "Routes with exactly one vehicle ÷ all routes with a vehicle on them.",
        "na": "No routes running right now.",
    },
    "fresh": {
        "target": 0.95, "better": "higher", "label": "Positions under 60 s old", "fmt": "{:.0%}",
        "what": "Share of vehicles whose position is up to date. Old positions show riders the wrong arrival time.",
        "how": "Vehicles whose last GPS report is less than 60 s old.",
        "na": "No positions right now.",
    },
}
WATCH_BAND = 0.25  # within 25% of the target on the wrong side is "watch"; beyond is "action"

# The six cards on the page, in order. Excess wait is not a card: it needs 3 or more vehicles on a route
# direction, which is rare outside the day, so it lives in the 'uneven spacing' section and its action.
SCORECARD = ["held", "bunch_rate", "bus_speed", "crowded", "fragile", "fresh"]

HELD_SECONDS = 180  # standing at the same stop for longer than this counts as held
HELD_MODES = ["Bus", "Subway", "Light rail"]


def held(df: pd.DataFrame) -> pd.DataFrame:
    """Vehicles standing at the same stop for over HELD_SECONDS since they were seen arriving, longest first.

    `dwell_s` comes from the real-time engine; it is NaN for moving vehicles and for vehicles not seen arriving.
    """
    if "dwell_s" not in df:
        return df.iloc[0:0]
    return df[df["mode"].isin(HELD_MODES) & (df["dwell_s"] > HELD_SECONDS)].sort_values("dwell_s", ascending=False)


def status(key: str, value: float | None) -> str:
    """'good', 'watch' or 'action' against TARGETS[key]."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "unknown"
    t = TARGETS[key]
    target, lower_is_better = t["target"], t["better"] == "lower"
    ok = value <= target if lower_is_better else value >= target
    if ok:
        return "good"
    off = (value - target) / target if lower_is_better else (target - value) / target
    return "watch" if off <= WATCH_BAND else "action"


def spacing(df: pd.DataFrame) -> pd.DataFrame:
    """Spacing regularity per route and direction, from the gaps in stop sequence between vehicles."""
    cols = ["route", "short", "mode", "direction_id", "vehicles", "cv", "excess_wait", "biggest_gap", "smallest_gap"]
    if "stop_sequence" not in df:
        return pd.DataFrame(columns=cols)
    # Vehicles waiting at the first stop are on layover, not in the flow of service: leave them out.
    cand =df[df["mode"].isin(SPACING_MODES) & df["direction_id"].notna() & (df["stop_sequence"] > 1)]
    rows = []
    for (route, direction), g in cand.groupby(["route", "direction_id"]):
        if len(g) < MIN_VEHICLES:
            continue
        gaps = np.diff(np.sort(g["stop_sequence"].to_numpy()))
        if gaps.mean() <= 0:
            continue
        cv = float(gaps.std() / gaps.mean())
        rows.append({
            "route": route,
            "short": g["short"].iloc[0] if "short" in g else route,
            "mode": g["mode"].iloc[0],
            "direction_id": int(direction),
            "vehicles": len(g),
            "cv": cv,
            "excess_wait": cv**2,
            "biggest_gap": float(gaps.max()),
            "smallest_gap": float(gaps.min()),
        })
    return pd.DataFrame(rows, columns=cols).sort_values("excess_wait", ascending=False).reset_index(drop=True)


def network_excess_wait(sp: pd.DataFrame) -> float:
    """Vehicle-weighted average excess wait across measured route directions."""
    if sp.empty:
        return float("nan")
    return float(np.average(sp["excess_wait"], weights=sp["vehicles"]))


def slow_zones(df: pd.DataFrame) -> pd.DataFrame:
    """500 m cells ranked by median running speed of buses between stops (slowest first).

    Only buses in motion between stops count, so terminals and layovers do not look like traffic jams.
    """
    cols = ["latitude", "longitude", "vehicles", "kmh", "place", "min_per_km"]
    bus = df[(df["mode"] == "Bus") & df["moving"] & df["est_kmh"].notna()] if "est_kmh" in df else df.iloc[0:0]
    if bus.empty:
        return pd.DataFrame(columns=cols)
    dlat = CELL_M / 111_000
    dlon = CELL_M / (111_000 * math.cos(math.radians(42.36)))
    cells = bus.assign(cy=(bus["latitude"] // dlat).astype(int), cx=(bus["longitude"] // dlon).astype(int))
    z = cells.groupby(["cy", "cx"]).agg(
        latitude=("latitude", "mean"),
        longitude=("longitude", "mean"),
        vehicles=("vehicle_id", "size"),
        kmh=("est_kmh", "median"),
        place=("stop_name", lambda s: s.dropna().mode().iloc[0] if s.notna().any() else "(unnamed)"),
    )
    z = z[z["vehicles"] >= MIN_ZONE_VEHICLES].reset_index(drop=True)
    z["min_per_km"] = 60 / z["kmh"].clip(lower=1)
    return z.sort_values("kmh").reset_index(drop=True)[cols]


def minutes_per_km(kmh: float) -> float:
    return 60 / max(kmh, 1)


def scorecard(df: pd.DataFrame, pairs: pd.DataFrame, sp: pd.DataFrame, watched_s: float = math.inf) -> dict[str, float]:
    """The business metrics for one snapshot. `watched_s` is how long the engine has been watching the feed."""
    moving = df[df["moving"]]
    in_service = df[df["mode"].isin(HELD_MODES)]
    can_hold = "dwell_s" in df and watched_s >= HELD_SECONDS and len(in_service)
    in_pairs = set(pairs["vehicle_a"]) | set(pairs["vehicle_b"]) if len(pairs) else set()
    labels = moving["label"].fillna(moving["vehicle_id"])
    bus = df.loc[(df["mode"] == "Bus") & df["moving"], "est_kmh"].dropna() if "est_kmh" in df else pd.Series(dtype=float)
    levels, _, _ = I.occupancy(df)
    reporting = levels["vehicles"].sum()
    per_route = df.groupby("route").size()
    age = (pd.Timestamp.now(tz="UTC") - df["updated_at"]).dt.total_seconds()
    return {
        "held": len(held(df)) / len(in_service) if can_hold else float("nan"),
        "excess_wait": network_excess_wait(sp),
        "bunch_rate": float(labels.isin(in_pairs).mean()) if len(moving) else 0.0,
        "bus_speed": float(bus.median()) if len(bus) else float("nan"),
        "crowded": float(levels.loc[levels["level"].isin(I.CROWDED), "vehicles"].sum() / reporting) if reporting else float("nan"),
        "fragile": float((per_route == 1).mean()) if len(per_route) else float("nan"),
        "fresh": float((age < 60).mean()),
    }
