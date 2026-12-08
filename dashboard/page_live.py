"""The dashboard page: what is happening on the network, how well it runs, and what to do about it.

Top to bottom: headline, four live numbers, map + event stream, scorecard against targets,
ranked actions. The detail sits in 'Dig deeper' sections that are only built while open.
"""

from __future__ import annotations

import html

import altair as alt
import numpy as np
import pandas as pd
import pydeck as pdk
import streamlit as st

import business as B
import insights as I
import realtime as R
from ui import ACCENT, CONTEXT, HALO, HIGHLIGHT, MUTED, STATUS_COLOR, TOOLTIP_STYLE, rgb, story

BADGE = {
    "good": ("On target", "green", ":material/check_circle:"),
    "watch": ("Watch", "orange", ":material/visibility:"),
    "action": ("Action needed", "red", ":material/error:"),
    "unknown": ("Not enough data", "gray", ":material/hourglass_empty:"),
}
STORY = story(
    "This dashboard follows every MBTA bus, train and ferry in Boston as it moves. Every few seconds it reads their GPS "
    "positions, measures how well the service is running for riders, and suggests what to fix. "
    "The page answers four questions, from top to bottom:",
    [
        ("What is wrong right now?", "The headline names the biggest problem, and the numbers below it show the network at a glance."),
        ("Where is everything?", "The map shows every vehicle and its recent path. The list next to it shows what just happened."),
        ("How well is it running?", "Six measures of what riders feel, each checked against a target."),
        ("What should we do?", "The fixes with the biggest impact, most urgent first."),
    ],
)
METHOD = f"""
- **Snapshot, not history.** Every number is one moment of the live feed. The small trend lines only cover the time this server has been running.
- **Mode** comes from the route id (Red, Orange and Blue are subway; Green and Mattapan are light rail; `CR-` is commuter rail; `Boat-` is ferry; everything else is bus), because the record carries no route type.
- **Moving** means the status is not `STOPPED_AT`.
- **Speed** is estimated from GPS: distance between two reports of the same vehicle ÷ time between them. Jumps over 120 km/h are ignored. The MBTA sends no speed for buses or subway trains.
- **Held at a stop** = buses and trains seen arriving at a stop (moving, then stopped) that are still there more than 3 minutes later, as a share of all buses and trains. A vehicle that starts a new trip while standing (a layover at the end of the line) was not seen arriving, so it is left out, and so is one that was already standing when the dashboard started. Commuter rail and ferries are left out, because long station stops are normal for them.
- **Excess wait** (uneven spacing) = CV², where CV = standard deviation ÷ mean of the gaps (in stops) between consecutive vehicles on a route direction. It comes from the standard waiting-time formula E[W] = H/2 × (1 + CV²), and needs 3 or more vehicles. Vehicles at the first stop (on layover) are left out. Lines with branches (Red Line, some bus routes) number stops per branch, so their score is overstated.
- **Bunching** = moving vehicles on the same route and direction under {I.BUNCH_METERS} m apart. Stopped vehicles, commuter rail and ferries are left out. Straight-line distance can pair vehicles on parallel streets.
- **Slow zones** = 500 m cells with 2 or more moving buses, ranked by median speed. *Minutes per km* = 60 ÷ speed.
- **Crowded** = MBTA `occupancy_status` of standing room only or worse. Almost only buses report it.
- **Fresh** = the vehicle's last GPS report is less than 60 s old.
- **Status:** *on target*; *watch* = up to 25% off target; *action* = further off. The targets are working assumptions for this demo and live in `dashboard/business.py`.
"""
# The four numbers under the headline: (label, plain-language meaning).
NUMBERS = {
    "vehicles": ("Vehicles on the road", "Buses, trains and ferries sending their GPS position right now."),
    "routes": ("Routes running", "Routes with at least one vehicle on them."),
    "moving": ("Moving now", "Share of vehicles travelling between stops, not standing at one."),
    "newest": ("Newest position", "How long ago the latest GPS report came in. If this keeps growing, the feed has stopped."),
}
SEVERITY = {"action": 2, "watch": 1, "good": 0, "unknown": -1}
ARROW = {0: "→", 1: "←"}
BOSTON_VIEW = {"latitude": 42.335, "longitude": -71.075, "zoom": 10.7}


def render_live(view: dict, status: dict, refresh: int) -> None:
    df = view["df"]  # prepared by the engine: mode, moving, route, short name, GPS speed (est_kmh)
    sp = B.spacing(df)
    zones = B.slow_zones(df)
    kpi = B.scorecard(df, view["pairs"], sp, view["watched_s"])
    st_ = {k: B.status(k, v) for k, v in kpi.items()}
    held = B.held(df)
    now = pd.Timestamp.now(tz="UTC")
    period, _ = I.service_period(now)

    st.markdown(STORY, unsafe_allow_html=True)

    st.subheader("1 · What is wrong right now?")
    _hero(kpi, st_, held, zones, now, period, status, refresh)
    _numbers(view, now)

    st.subheader("2 · Where is everything?")
    map_col, feed_col = st.columns([7, 4])
    with map_col:
        _map(view)
    with feed_col:
        _events(view)

    st.subheader("3 · How well is it running?")
    st.caption("Each card says what the measure means and whether it meets its target. The line shows the last few minutes. "
               "Hover the ? for exactly how it is calculated.")
    _scorecard(kpi, st_, view["stats"])

    st.subheader("4 · What should we do?")
    if status["state"] == "STALE":
        st.caption("No suggestions while the data is old. Restore the feed first.")
    else:
        st.caption("Built from the measures above, most urgent first.")
        _action_cards(_actions(kpi, st_, sp, zones, held, df, period))

    st.subheader("Dig deeper")
    st.caption("The detail behind the measures. Open a section when you need it.")
    _section("🕒 Where riders lose time: uneven spacing and bunching", "more_spacing", _spacing, sp, df, view["pairs"])
    _section("🐢 Where buses crawl: slow zones", "more_speed", _slow_zones, zones)
    _section("🚌 Who is on the road: fleet, busiest routes and crowding", "more_fleet", _fleet, df, period)
    _section("📋 Every vehicle", "more_table", _vehicle_table, df)
    _section("📐 How every number is calculated, and its limits", "more_method", st.markdown, METHOD)


def _section(label: str, key: str, render, *args) -> None:
    """A closed-by-default section whose content is only built while it is open."""
    box = st.expander(label, key=key, on_change="rerun")
    if box.open:
        with box:
            render(*args)


# ---------- top of the page ----------


def _headline(kpi, st_, held, zones) -> tuple[str, str, bool]:
    """The worst rider-facing problem on the scorecard right now, in one sentence."""
    worst = max(["held", "bus_speed", "bunch_rate", "crowded"], key=lambda k: SEVERITY[st_[k]])
    if SEVERITY[st_[worst]] <= 0:
        return "ON TARGET", "The network is running on target right now", True
    if worst == "held":
        n = len(held)
        return (
            "HELD AT STOPS",
            f"{n} vehicle{'s have' if n != 1 else ' has'} been standing at the same stop for over "
            f"{B.HELD_SECONDS // 60} minutes, with riders on board",
            False,
        )
    if worst == "bus_speed":
        slow = zones[zones["kmh"] < B.TARGETS["bus_speed"]["target"]]
        return "BUS SPEED", f"Buses run at only {kpi['bus_speed']:.0f} km/h between stops, and {len(slow)} zones are slower still", False
    if worst == "bunch_rate":
        return "BUNCHING", f"{kpi['bunch_rate']:.0%} of moving vehicles are travelling in bunches", False
    return "CROWDING", f"{kpi['crowded']:.0%} of buses are crowded right now", False


def _hero(kpi, st_, held, zones, now, period, status, refresh) -> None:
    kicker, headline, ok = _headline(kpi, st_, held, zones)
    state = status["state"]  # LIVE, RECONNECTING or STALE
    n_action = sum(st_[k] == "action" for k in B.SCORECARD)
    verdict = f"{n_action} of {len(B.SCORECARD)} measures need action · "
    if state == "STALE":  # old numbers say nothing about the network now
        kicker, headline, ok, verdict = "NO CURRENT DATA", "How the network is running right now is unknown", False, ""
    feed = f' · <span style="color:#ff7070">feed problem: {html.escape(str(status["error"]))}</span>' if status["error"] else ""
    st.markdown(
        f'<div class="hero{" ok" if ok else ""}"><span class="live{"" if state == "LIVE" else " off"}">'
        f'<span class="dot"></span>{state}</span>'
        f'<span class="k">{html.escape(kicker)}</span><h2>{html.escape(headline)}</h2>'
        f'<div class="s">{now.tz_convert(I.BOSTON):%H:%M} Boston time ({period}) · '
        f"{verdict}the page updates every {refresh} s{feed}</div></div>",
        unsafe_allow_html=True,
    )


def _numbers(view: dict, now: pd.Timestamp) -> None:
    df, s = view["df"], view["stats"].tail(60)
    newest = (now - df["updated_at"].max()).total_seconds()
    values = {
        "vehicles": (len(df), s["vehicles"].tolist()),
        "routes": (df["route_id"].nunique(), None),
        "moving": (f"{df['moving'].mean():.0%}", (s["moving"] * 100).round(1).tolist()),
        "newest": (f"{newest:.0f} s old", None),
    }
    for col, (key, (label, meaning)) in zip(st.columns(4), NUMBERS.items()):
        value, spark = values[key]
        with col.container(border=True):
            st.metric(label, value, chart_data=spark, chart_type="area")
            st.caption(meaning)


def _map(view: dict) -> None:
    df, pairs, trails = view["df"], view["pairs"], view["trails"]
    v = df.assign(
        color=df["route_id"].map(R.line_color),
        status=df["current_status"].str.replace("_", " ").str.lower().fillna(""),
        stop=df["stop_name"].fillna("—"),
        speed=df["est_kmh"].map(lambda k: f"{k:.0f} km/h (GPS)" if pd.notna(k) else "speed n/a"),
        name=df["label"].fillna(df["vehicle_id"]),
    )[["longitude", "latitude", "color", "name", "route", "status", "stop", "speed"]]
    layers = []
    if len(trails):
        layers.append(pdk.Layer("PathLayer", trails, get_path="path", get_color="color", get_width=3,
                                width_min_pixels=2, rounded=True, cap_rounded=True, joint_rounded=True))
    if len(pairs):
        layers.append(pdk.Layer("ScatterplotLayer", pairs, get_position="[longitude, latitude]", get_radius=260,
                                get_fill_color=HALO + [45], get_line_color=HALO + [230], stroked=True, line_width_min_pixels=2))
    layers.append(pdk.Layer(
        "ScatterplotLayer", v, get_position="[longitude, latitude]", get_fill_color="color", get_radius=55,
        radius_min_pixels=3, radius_max_pixels=10, stroked=True, get_line_color=[8, 14, 26], line_width_min_pixels=1, pickable=True,
    ))
    deck = pdk.Deck(
        layers=layers,
        initial_view_state=pdk.ViewState(**BOSTON_VIEW),
        map_provider="carto",
        map_style=pdk.map_styles.CARTO_DARK,
        tooltip={"html": "<b>{name}</b> · {route}<br/>{status} {stop}<br/>{speed}", "style": TOOLTIP_STYLE},
    )
    st.pydeck_chart(deck, height=500, key="live_map")
    st.markdown(
        '<div class="legend">' + "".join(f'<span style="--c:{rgb(R.LINE_COLORS[k])}">{k}</span>' for k in R.LEGEND)
        + f'<span style="--c:{rgb(HALO)}">Bunched pair</span></div>'
        + '<div style="font-size:.78rem;color:#8aa0bd">Each line is a vehicle\'s path over the last few minutes. '
        "Hover a dot for details.</div>",
        unsafe_allow_html=True,
    )


def _events(view: dict) -> None:
    st.markdown("##### ⚡ What just happened")
    events = list(reversed(view["events"]))[:150]
    latest = view["stats"].iloc[-1]["time"].strftime("%H:%M:%S")
    with st.container(height=500, border=True):
        if not events:
            st.caption("Watching for changes. Events appear from the second snapshot onward (a few seconds).")
        else:
            st.markdown(
                "".join(
                    f'<div class="ev{" new" if e["time"] == latest else ""}" style="--c:{rgb(e["color"])}">'
                    f'<span class="t">{e["time"]}</span>{e["icon"]} {html.escape(e["text"])}</div>'
                    for e in events
                ),
                unsafe_allow_html=True,
            )
    st.caption("Found by comparing each snapshot with the one before it.")


# ---------- scorecard and actions ----------


def _fmt(key: str, v: float) -> str:
    return "n/a" if pd.isna(v) else B.TARGETS[key]["fmt"].format(v)


def _target_text(key: str) -> str:
    t = B.TARGETS[key]
    return f"target {'≤' if t['better'] == 'lower' else '≥'} {t['fmt'].format(t['target']).lstrip('+')}"


def _scorecard(kpi, st_, stats) -> None:
    keys = B.SCORECARD
    for row in (keys[:3], keys[3:]):
        for col, key in zip(st.columns(3), row):
            t = B.TARGETS[key]
            with col.container(border=True):
                series = stats.get(f"kpi_{key}")
                spark = series.dropna().tail(120).round(3).tolist() if series is not None else None
                st.metric(t["label"], _fmt(key, kpi[key]), chart_data=spark or None, chart_type="area", help=t["how"])
                st.caption(t["what"] + (f" **No value yet:** {t['na']}" if st_[key] == "unknown" else ""))
                label, color, icon = BADGE[st_[key]]
                c1, c2 = st.columns([1, 1], vertical_alignment="center")
                c1.badge(label, color=color, icon=icon)
                c2.caption(_target_text(key))


def _wait_cut(excess: float) -> float:
    """Share of average wait removed by bringing a route's excess wait down to target."""
    return max(0.0, 1 - (1 + B.TARGETS["excess_wait"]["target"]) / (1 + excess))


def _names(items: list[str], n: int = 3) -> str:
    items = list(dict.fromkeys(items))[:n]
    return ", ".join(items[:-1]) + f" and {items[-1]}" if len(items) > 1 else (items[0] if items else "")


def _actions(kpi, st_, sp, zones, held, df, period) -> list[dict]:
    acts = []
    if len(held) and st_["held"] in ("watch", "action"):
        where = [f"{r.short} at {I.text(r.stop_name) or 'a stop'} ({r.dwell_s / 60:.0f} min)" for r in held.head(3).itertuples()]
        acts.append({
            "sev": st_["held"], "score": kpi["held"] * 10,
            "title": f"Find out what is holding {len(held)} vehicle{'s' if len(held) != 1 else ''} at stops",
            "why": f"{_names(where)} {'have' if len(held) != 1 else 'has'} been standing still for over "
                   f"{B.HELD_SECONDS // 60} minutes. Riders on board are going nowhere.",
            "impact": "Each held vehicle delays everyone on board and opens a growing gap behind it. "
                      "A call from dispatch finds the cause: a breakdown, a ramp, a driver change.",
        })
    bad = sp[sp["excess_wait"] > B.TARGETS["excess_wait"]["target"]]
    if len(bad):
        top = bad.head(3)
        acts.append({
            "sev": st_["excess_wait"], "score": float(top["excess_wait"].sum()),
            "title": f"Even out spacing on {_names([f'{r.short} {ARROW[r.direction_id]}' for r in top.itertuples()])}",
            "why": f"{len(bad)} route directions run unevenly spaced, so riders wait longer than the service level would suggest. "
                   f"On these three it is {_names([f'{x:+.0%}' for x in top['excess_wait']])} longer.",
            "impact": f"Holding early vehicles at timepoints to bring them to target cuts their average wait by up to "
                      f"{_wait_cut(float(top['excess_wait'].iloc[0])):.0%}.",
        })
    slow = zones[zones["kmh"] < B.TARGETS["bus_speed"]["target"]]
    if len(slow):
        top = slow.head(3)
        saved = B.minutes_per_km(float(top["kmh"].iloc[0])) - B.minutes_per_km(B.TARGETS["bus_speed"]["target"])
        acts.append({
            "sev": st_["bus_speed"], "score": float(len(slow)),
            "title": f"Give buses priority near {_names(top['place'].tolist())}",
            "why": f"Buses crawl at {_names([f'{k:.0f} km/h' for k in top['kmh']])} there, between stops, not at them. "
                   f"{len(slow)} zones run below {B.TARGETS['bus_speed']['target']:.0f} km/h.",
            "impact": f"Bus lanes or signal priority to reach {B.TARGETS['bus_speed']['target']:.0f} km/h save about {saved:.0f} min "
                      "per km in the slowest zone, for every bus and every rider on it.",
        })
    if st_["crowded"] in ("watch", "action"):
        _, _, crowded = I.occupancy(df)
        acts.append({
            "sev": st_["crowded"], "score": kpi["crowded"] * 10,
            "title": f"Add capacity on {_names(crowded['route'].tolist())}",
            "why": f"{kpi['crowded']:.0%} of buses reporting load are at standing room or worse.",
            "impact": "Riders left behind at stops are lost trips. One extra vehicle per crowded route relieves the peak.",
        })
    elif not pd.isna(kpi["crowded"]) and period in ("overnight", "evening", "midday"):
        acts.append({
            "sev": "watch", "score": 0.5,
            "title": "Right-size service: there are seats to spare",
            "why": f"{1 - kpi['crowded']:.0%} of buses reporting load have room, and almost all have many seats free, at this hour ({period}).",
            "impact": "Candidate trips to thin out or redeploy to busier routes. That saves operating hours without hurting riders.",
        })
    if st_["fresh"] in ("watch", "action"):
        acts.append({
            "sev": st_["fresh"], "score": 1 - kpi["fresh"],
            "title": "Fix vehicles with stale GPS",
            "why": f"Only {kpi['fresh']:.0%} of positions are under 60 s old. Stale positions mislead trip-planner apps and this dashboard.",
            "impact": "Every vehicle with a stale position shows riders the wrong arrival time. Check its GPS unit or log it as parked.",
        })
    if st_["fragile"] in ("watch", "action"):
        acts.append({
            "sev": "watch" if period == "overnight" else st_["fragile"], "score": kpi["fragile"],
            "title": "Protect single-vehicle routes",
            "why": f"{kpi['fragile']:.0%} of active routes run one vehicle. If it breaks down, the route has no service at all."
                   + (" Normal overnight, but worth watching." if period == "overnight" else ""),
            "impact": "Keep a standby vehicle at the main garages, so a breakdown costs minutes, not the rest of the evening.",
        })
    return sorted(acts, key=lambda a: (SEVERITY[a["sev"]], a["score"]), reverse=True)


def _action_cards(acts: list[dict]) -> None:
    if not acts:
        st.success("Nothing needs action right now.")
        return
    for i, (col, a) in enumerate(zip(st.columns(min(3, len(acts))), acts[:3]), 1):
        col.markdown(
            f'<div class="act" style="--c:{STATUS_COLOR[a["sev"]]}"><div class="n">{i}</div>'
            f'<div class="t">{html.escape(a["title"])}</div><div class="d">{html.escape(a["why"])}</div>'
            f'<div class="i">💡 {html.escape(a["impact"])}</div></div>',
            unsafe_allow_html=True,
        )


# ---------- dig deeper ----------


def _direction_names(df: pd.DataFrame, sp: pd.DataFrame) -> list[str]:
    """'bus 111 to Haymarket' for each measured route direction (an arrow if the destination is unknown)."""
    heads = {}
    known = df.dropna(subset=["trip_headsign", "direction_id"])
    for (route, d), s in known.groupby(["route", "direction_id"])["trip_headsign"]:
        heads[(route, int(d))] = s.mode().iloc[0]
    names: list[str] = []
    for r in sp.itertuples():
        head = heads.get((r.route, r.direction_id))
        name = f"{r.short} to {head[:30]}" if head else f"{r.short} {ARROW[r.direction_id]}"
        names.append(name if name not in names else f"{name} {ARROW[r.direction_id]}")
    return names


def _join(items) -> str:
    items = [str(i) for i in items]
    return ", ".join(items[:-1]) + f" and {items[-1]}" if len(items) > 1 else "".join(items)


def _spacing_bars(sp: pd.DataFrame, names: list[str]) -> alt.LayerChart:
    target = B.TARGETS["excess_wait"]["target"]
    top = sp.assign(name=names).head(12).assign(bad=lambda d: d["excess_wait"] > target)
    bars = (
        alt.Chart(top)
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            x=alt.X("excess_wait:Q", title="How much longer riders wait than with even spacing", axis=alt.Axis(format="%")),
            y=alt.Y("name:N", sort="-x", title=None, axis=alt.Axis(labelLimit=220)),
            color=alt.condition("datum.bad", alt.value(HIGHLIGHT), alt.value(ACCENT)),
            tooltip=[alt.Tooltip("name:N", title="route"), alt.Tooltip("vehicles:Q"),
                     alt.Tooltip("excess_wait:Q", format=".0%", title="longer wait")],
        )
    )
    line = alt.Chart(pd.DataFrame({"t": [target]}))
    rule = line.mark_rule(strokeDash=[5, 4], color=MUTED).encode(x="t:Q")
    note = line.mark_text(align="left", baseline="top", dx=4, color=MUTED, fontSize=11).encode(x="t:Q", y=alt.value(0), text=alt.value("target"))
    return (bars + rule + note).properties(height=max(120, 46 * len(top)))


def _gap_picture(stops: list[int]) -> alt.LayerChart:
    """Where a route's vehicles are now, above the same vehicles evenly spaced, with each gap labelled in stops."""
    even = [float(x) for x in np.linspace(stops[0], stops[-1], len(stops))]
    dots, gaps, lines = [], [], []
    for row, pos in (("Now", stops), ("Evenly spaced", even)):
        dots += [{"row": row, "x": p} for p in pos]
        gaps += [{"row": row, "x": (a + b) / 2, "label": f"{b - a:g}"} for a, b in zip(pos[:-1], pos[1:])]
        lines.append({"row": row, "x": pos[0], "end": pos[-1]})
    y = alt.Y("row:N", title=None, sort=["Now", "Evenly spaced"], axis=alt.Axis(labelFontSize=12, labelPadding=8))
    x = alt.X("x:Q", title="Stop number along the route", axis=alt.Axis(format="d", tickMinStep=1),
              scale=alt.Scale(domain=[stops[0] - 1, stops[-1] + 1], nice=False))
    line = alt.Chart(pd.DataFrame(lines)).mark_rule(color=CONTEXT, strokeWidth=2).encode(x=x, x2="end:Q", y=y)
    pts = (
        alt.Chart(pd.DataFrame(dots))
        .mark_circle(size=240, opacity=1)
        .encode(x="x:Q", y=y, color=alt.Color("row:N", scale=alt.Scale(domain=["Now", "Evenly spaced"], range=[HIGHLIGHT, ACCENT]), legend=None))
    )
    labels = alt.Chart(pd.DataFrame(gaps)).mark_text(dy=-17, fontSize=12, fontWeight="bold", color="#e6edf7").encode(x="x:Q", y=y, text="label:N")
    return (line + pts + labels).properties(height=170)


def _spacing(sp: pd.DataFrame, df: pd.DataFrame, pairs: pd.DataFrame) -> None:
    st.markdown(
        "**What this shows.** When a route's vehicles are evenly spaced, riders wait the least. When they bunch up, "
        "there is a long gap and a short one. Most riders turn up during the long gap, because it is longer, "
        "so on average they wait longer. Each bar is how much longer, for one route and direction."
    )
    if sp.empty:
        st.info("No route has 3 or more vehicles in one direction right now (normal overnight), so there is nothing to measure.")
    else:
        names = _direction_names(df, sp)
        target = B.TARGETS["excess_wait"]["target"]
        worst = sp.iloc[0]
        g = df[(df["route"] == worst["route"]) & (df["direction_id"] == worst["direction_id"]) & (df["stop_sequence"] > 1)]
        stops = sorted(int(s) for s in g["stop_sequence"])
        gaps = [b - a for a, b in zip(stops[:-1], stops[1:])]
        even_gap = round((stops[-1] - stops[0]) / (len(stops) - 1), 1)
        noun = "buses" if worst["mode"] == "Bus" else "trains"

        left, right = st.columns([1, 1], gap="large")
        with left:
            st.altair_chart(_spacing_bars(sp, names), width="stretch")
            st.caption(
                f"Across these {len(sp)} route directions, riders wait **{B.network_excess_wait(sp):.0%} longer** than with even spacing. "
                f"Bars past the dashed line (the {target:.0%} target) are orange. Only directions with 3 or more vehicles can be measured."
            )
        with right:
            st.markdown(
                f"**Example: {names[0]}.** Its {len(stops)} {noun} are at stops {_join(stops)}, so the gaps between them are "
                f"{_join(gaps)} stops. Evenly spaced, every gap would be about {even_gap:g} stops. A rider who turns up at a "
                f"random time is more likely to land in a long gap, so they wait **{worst['excess_wait']:.0%} longer** than they need to."
            )
            st.altair_chart(_gap_picture(stops), width="stretch")
            st.caption("Dots are vehicles. The numbers are the gaps between them, in stops.")

    st.markdown(f"**Bunched right now:** moving vehicles on the same route and direction, under {I.BUNCH_METERS} m apart. "
                "Riders wait twice as long, then two arrive together. They are ringed in orange on the map.")
    if len(pairs):
        st.dataframe(pairs[["route", "vehicle_a", "vehicle_b", "distance_m"]].rename(columns={"distance_m": "apart (m)"}),
                     hide_index=True, width="stretch")
    else:
        st.caption("No bunched pairs right now.")


def _slow_zones(zones: pd.DataFrame) -> None:
    if zones.empty:
        st.info("Speed comes from GPS movement, so slow zones appear after about 30 s of live data.")
        return
    left, right = st.columns([3, 2])
    z = zones.copy()
    target = B.TARGETS["bus_speed"]["target"]
    t = 1 - (z["kmh"].clip(upper=target * 2) / (target * 2))  # slower = brighter and bigger
    z["color"] = [[int(80 + 151 * x), int(90 + 12 * x), int(110 - 74 * x), int(90 + 150 * x)] for x in t]
    z["radius"] = 120 + 260 * t
    z["kmh_txt"] = z["kmh"].map(lambda k: f"{k:.1f} km/h")
    z["lost_txt"] = z["min_per_km"].map(lambda m: f"{m:.0f} min per km")
    deck = pdk.Deck(
        layers=[pdk.Layer("ScatterplotLayer", z, get_position="[longitude, latitude]", get_fill_color="color", get_radius="radius",
                          stroked=True, get_line_color=[255, 255, 255, 60], line_width_min_pixels=1, pickable=True)],
        initial_view_state=pdk.ViewState(**{**BOSTON_VIEW, "zoom": 10.8}),
        map_provider="carto",
        map_style=pdk.map_styles.CARTO_DARK,
        tooltip={"html": "<b>near {place}</b><br/>{kmh_txt} · {vehicles} buses<br/>{lost_txt}", "style": TOOLTIP_STYLE},
    )
    with left:
        st.pydeck_chart(deck, height=380, key="slow_map")
        st.caption("Bigger, brighter circles are slower. Only buses moving between stops count, so terminals and layovers are left out.")
    with right:
        slow = z[z["kmh"] < target].head(8)
        table = slow.assign(saved=slow["kmh"].map(lambda k: B.minutes_per_km(k) - B.minutes_per_km(target)))[["place", "kmh", "vehicles", "saved"]]
        st.markdown(f"**Slowest zones** (below {target:.0f} km/h)")
        st.dataframe(
            table, hide_index=True, width="stretch", height=310,
            column_config={
                "place": st.column_config.TextColumn("Near"),
                "kmh": st.column_config.ProgressColumn("km/h", min_value=0, max_value=target, format="%.1f"),
                "vehicles": st.column_config.NumberColumn("buses"),
                "saved": st.column_config.NumberColumn(f"min/km saved at {target:.0f} km/h", format="%.0f"),
            },
        )


def _fleet(df: pd.DataFrame, period: str) -> None:
    left, mid, right = st.columns(3)
    with left:
        st.markdown("**Moving or stopped, by mode**")
        g = df.groupby("mode").agg(n=("vehicle_id", "size"), moving=("moving", "mean")).reset_index()
        g["mode"] = g["mode"] + " (" + g["n"].astype(str) + ")"
        use = pd.concat([g.assign(state="Moving", share=g["moving"]), g.assign(state="Stopped", share=1 - g["moving"])])
        st.altair_chart(
            alt.Chart(use)
            .mark_bar()
            .encode(
                x=alt.X("share:Q", stack="normalize", axis=alt.Axis(format="%"), title=None),
                y=alt.Y("mode:N", title=None, sort=alt.EncodingSortField("n", op="max", order="descending")),
                color=alt.Color("state:N", scale=alt.Scale(domain=["Moving", "Stopped"], range=[ACCENT, CONTEXT]),
                                legend=alt.Legend(orient="bottom", title=None)),
                tooltip=["mode:N", "state:N", alt.Tooltip("share:Q", format=".0%")],
            )
            .properties(height=240),
            width="stretch",
        )
        st.caption(f"{df['moving'].mean():.0%} of vehicles are moving. The number after each mode is how many are on the road.")
    with mid:
        st.markdown("**Busiest routes**")
        top, share, single = I.route_concentration(df)
        st.altair_chart(
            alt.Chart(top)
            .mark_bar(color=ACCENT, cornerRadiusEnd=4)
            .encode(x=alt.X("vehicles:Q", title=None), y=alt.Y("route:N", sort="-x", title=None), tooltip=["route", "mode", "vehicles"])
            .properties(height=240),
            width="stretch",
        )
        st.caption(f"The top 10 routes hold {share:.0%} of vehicles. {single} routes run a single vehicle, so one breakdown means no service.")
    with right:
        st.markdown("**How full are they?**")
        levels, coverage, _ = I.occupancy(df)
        st.altair_chart(
            alt.Chart(levels.assign(crowded=levels["level"].isin(I.CROWDED)))
            .mark_bar(cornerRadiusEnd=4)
            .encode(
                x=alt.X("vehicles:Q", title=None),
                y=alt.Y("label:N", sort=levels["label"].tolist(), title=None),
                color=alt.condition("datum.crowded", alt.value(HIGHLIGHT), alt.value(ACCENT)),
                tooltip=["label", "vehicles"],
            )
            .properties(height=240),
            width="stretch",
        )
        st.caption(f"Orange is crowded. Only {coverage:.0%} of vehicles report load, almost all of them buses. It is {period} in Boston.")


def _vehicle_table(df: pd.DataFrame) -> None:
    # Keep the current selection valid even if a route disappears from the feed.
    routes = sorted(set(df["route"].dropna()) | set(st.session_state.get("routes", [])))
    picked = st.multiselect("Routes (empty = all)", routes, key="routes")
    if picked:
        df = df[df["route"].isin(picked)]
    cols = ["label", "route", "mode", "current_status", "stop_name", "dwell_min", "trip_headsign", "est_kmh", "occupancy_status", "updated_at"]
    st.dataframe(
        df.assign(dwell_min=df["dwell_s"] / 60)[cols].sort_values("updated_at", ascending=False),
        hide_index=True, width="stretch",
        column_config={
            "label": "vehicle", "current_status": "status", "stop_name": "stop", "trip_headsign": "heading to",
            "dwell_min": st.column_config.NumberColumn("standing for (min)", format="%.1f",
                                                       help="Since it was seen arriving at this stop. Empty if moving or on a layover."),
            "est_kmh": st.column_config.NumberColumn("km/h (GPS)", format="%.0f"), "occupancy_status": "load", "updated_at": "last report",
        },
    )
