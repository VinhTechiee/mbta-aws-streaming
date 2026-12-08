"""MBTA live vehicles dashboard (Member 3): what is happening on the network, how well it runs, and what to do.

Run from the repo root:  streamlit run dashboard/app.py

A background feed (feed.py) keeps pulling vehicles into the real-time engine (realtime.py).
The page (page_live.py) only reads the engine's latest state, every SCREEN_SECONDS.
"""

import pandas as pd
import streamlit as st

from data_sources import FRESH_MINUTES, region, source_name, table_name
from feed import LiveFeed
from insights import feed_state
from page_live import render_live
from realtime import Engine
from ui import CSS

SCREEN_SECONDS = 2

st.set_page_config(page_title="MBTA Live Vehicles", page_icon="🚇", layout="wide")
st.markdown(CSS, unsafe_allow_html=True)


@st.cache_resource
def live_feed() -> LiveFeed:
    """One engine and one background feed per server, shared by every viewer."""
    return LiveFeed(Engine()).start()


feed = live_feed()

st.title("🚇 MBTA Live Vehicles")
if source_name() == "dynamodb":
    st.caption(f"Source: DynamoDB `{table_name()}` ({region()}) · vehicles seen in the last {FRESH_MINUTES} min")
else:
    st.caption("Source: MBTA V3 API (direct)")
    st.warning(
        "Direct MBTA mode does not read the AWS pipeline, so it is not evidence that the pipeline works. "
        "Set `SOURCE=dynamodb` to show data that went through the collector, Kinesis, the processor and DynamoDB."
    )


@st.fragment(run_every=SCREEN_SECONDS)
def live() -> None:
    view = feed.engine.view()
    status = feed.status()
    if status["hidden"]:
        st.caption(f"{status['hidden']} row(s) not shown: no usable vehicle id, position or capture time.")
    if view is None:
        if status["error"]:
            st.error(f"Could not load vehicles: {status['error']}")
        elif status["age"] is not None:  # the source answered, with nothing to show
            st.warning("No vehicles right now. Is the collector schedule enabled?")
        else:
            st.info("Connecting to the live feed…")
        return
    now = pd.Timestamp.now(tz="UTC")
    state = feed_state(view["captured_at"], now, status["connected"])
    if state == "STALE":
        minutes = (now - view["captured_at"]).total_seconds() / 60
        st.warning(
            f"Not live: this data was collected {minutes:.0f} min ago. Everything below describes that moment, "
            "not now. Check that the collector schedule is enabled and the feed can reach its source."
        )
    render_live(view, {**status, "state": state}, SCREEN_SECONDS)


live()
