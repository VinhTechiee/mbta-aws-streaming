"""Analysis behind the dashboard (bunching, crowding, data quality). Pure pandas: no Streamlit, so it can be tested."""

from __future__ import annotations

import numpy as np
import pandas as pd

BOSTON = "America/New_York"
BUNCH_METERS = 250  # two vehicles closer than this, same route and direction, both moving
STALE_SECONDS = 120  # a position older than this when collected is "stale"
FEED_STALE_SECONDS = 180  # data captured longer ago than this is not live (three missed one-minute collections)

OCCUPANCY_ORDER = [
    "MANY_SEATS_AVAILABLE",
    "FEW_SEATS_AVAILABLE",
    "STANDING_ROOM_ONLY",
    "CRUSHED_STANDING_ROOM_ONLY",
    "FULL",
    "NOT_ACCEPTING_PASSENGERS",
]
CROWDED = set(OCCUPANCY_ORDER[2:])


def text(value) -> str | None:
    """A non-empty string, or None. pandas can mark missing text as NaN, which is truthy."""
    return value if isinstance(value, str) and value else None


def feed_state(captured_at: pd.Timestamp, now: pd.Timestamp, connected: bool) -> str:
    """Whether the data on screen may be read as current: LIVE, RECONNECTING or STALE."""
    if pd.isna(captured_at) or (now - captured_at).total_seconds() > FEED_STALE_SECONDS:
        return "STALE"
    return "LIVE" if connected else "RECONNECTING"


def mode(route_id: str | None) -> str:
    """Kind of service from the MBTA route id (the record carries no route type)."""
    r = text(route_id) or ""
    if not r:
        return "No route"
    if r.startswith("CR-"):
        return "Commuter rail"
    if r.startswith("Boat-"):
        return "Ferry"
    if r.startswith(("Green", "Mattapan")):
        return "Light rail"
    if r.startswith(("Red", "Orange", "Blue")):
        return "Subway"
    return "Bus"


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    """Add the columns every finding uses."""
    out = df.copy()
    out["mode"] = out["route_id"].map(mode)
    out["moving"] = out["current_status"] != "STOPPED_AT"
    out["route"] = out["route_name"].fillna("(no route)")
    collected = pd.to_datetime(out["collected_at"], utc=True, errors="coerce")
    out["lag_s"] = (collected - out["updated_at"]).dt.total_seconds()
    return out


def service_period(now: pd.Timestamp) -> tuple[str, str]:
    """Name the part of the transit day, in Boston time."""
    h = now.tz_convert(BOSTON).hour
    if h < 5:
        return "overnight", "most lines have stopped for the night, so the fleet is at its smallest"
    if h < 7:
        return "early morning", "service is ramping up before the morning rush"
    if h < 10:
        return "morning rush", "the fleet should be near its daily peak"
    if h < 16:
        return "midday", "service runs at a steady off-peak level"
    if h < 19:
        return "evening rush", "the fleet should be near its daily peak"
    return "evening", "service is winding down after the evening rush"


def mode_mix(df: pd.DataFrame) -> pd.DataFrame:
    g = df.groupby("mode").agg(vehicles=("vehicle_id", "size"), moving=("moving", "mean"))
    g["share"] = g["vehicles"] / len(df)
    return g.sort_values("vehicles", ascending=False).reset_index()


def route_concentration(df: pd.DataFrame, top: int = 10) -> tuple[pd.DataFrame, float, int]:
    """Top routes, the share of the fleet they hold, and how many routes run a single vehicle."""
    counts = df.groupby(["route", "mode"]).size().reset_index(name="vehicles")
    counts = counts.sort_values("vehicles", ascending=False)
    top_df = counts.head(top)
    return top_df, top_df["vehicles"].sum() / len(df), int((counts["vehicles"] == 1).sum())


def _haversine_m(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 6_371_000 * 2 * np.arcsin(np.sqrt(a))


def bunching(df: pd.DataFrame, meters: float = BUNCH_METERS) -> pd.DataFrame:
    """Pairs of moving vehicles on the same route and direction closer than `meters`.

    Commuter rail and ferries are left out (few vehicles, long gaps). Stopped vehicles are
    left out so trains waiting together at a terminal are not counted.
    """
    cols = ["route", "mode", "direction_id", "vehicle_a", "vehicle_b", "distance_m", "latitude", "longitude"]
    cand = df[df["moving"] & df["mode"].isin(["Bus", "Light rail", "Subway"]) & df["direction_id"].notna()]
    rows = []
    for (route, direction), g in cand.groupby(["route", "direction_id"]):
        if len(g) < 2:
            continue
        lat, lon = g["latitude"].to_numpy(), g["longitude"].to_numpy()
        i, j = np.triu_indices(len(g), k=1)
        d = _haversine_m(lat[i], lon[i], lat[j], lon[j])
        for a, b, dist in zip(i[d < meters], j[d < meters], d[d < meters]):
            rows.append({
                "route": route,
                "mode": g["mode"].iloc[a],
                "direction_id": int(direction),
                "vehicle_a": text(g["label"].iloc[a]) or g["vehicle_id"].iloc[a],
                "vehicle_b": text(g["label"].iloc[b]) or g["vehicle_id"].iloc[b],
                "distance_m": round(float(dist)),
                "latitude": (lat[a] + lat[b]) / 2,
                "longitude": (lon[a] + lon[b]) / 2,
            })
    return pd.DataFrame(rows, columns=cols).sort_values("distance_m").reset_index(drop=True)


def occupancy(df: pd.DataFrame) -> tuple[pd.DataFrame, float, pd.DataFrame]:
    """Crowding levels among vehicles that report them, coverage, and the most crowded routes."""
    reporting = df[df["occupancy_status"].isin(OCCUPANCY_ORDER)]
    levels = (
        reporting["occupancy_status"].value_counts().reindex(OCCUPANCY_ORDER, fill_value=0).rename_axis("level").reset_index(name="vehicles")
    )
    levels["label"] = levels["level"].str.replace("_", " ").str.capitalize()
    coverage = len(reporting) / len(df) if len(df) else 0.0
    crowded = (
        reporting[reporting["occupancy_status"].isin(CROWDED)].groupby("route").size().sort_values(ascending=False).reset_index(name="crowded vehicles")
    )
    return levels, coverage, crowded


QUALITY_FIELDS = {
    "speed": "Speed",
    "occupancy_status": "Occupancy",
    "stop_name": "Stop name",
    "direction_id": "Direction",
    "trip_headsign": "Destination",
}


def data_quality(df: pd.DataFrame) -> pd.DataFrame:
    """Share of vehicles reporting each field, by mode (1.0 = every vehicle reports it)."""
    rep = df.groupby("mode")[list(QUALITY_FIELDS)].agg(lambda s: s.notna().mean())
    return rep.rename(columns=QUALITY_FIELDS)


def lag_stats(df: pd.DataFrame) -> dict[str, float]:
    lag = df["lag_s"].dropna()
    if lag.empty:
        return {"median": float("nan"), "p95": float("nan"), "stale": 0}
    return {"median": float(lag.median()), "p95": float(lag.quantile(0.95)), "stale": int((lag > STALE_SECONDS).sum())}
