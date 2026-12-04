"""MBTA live vehicles dashboard (Member 3): what is happening on the network, how well it runs, and what to do.

Run from the repo root:  streamlit run dashboard/app.py

A background feed (feed.py) keeps pulling vehicles into the real-time engine (realtime.py).
The page (page_live.py) only reads the engine's latest state, every SCREEN_SECONDS.
"""

import streamlit as st

from data_sources import DEFAULT_REGION, DEFAULT_TABLE, FRESH_MINUTES, source_name
from feed import LiveFeed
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
    st.caption(f"Source: DynamoDB `{DEFAULT_TABLE}` ({DEFAULT_REGION}) · vehicles seen in the last {FRESH_MINUTES} min")
else:
    st.caption("Source: MBTA V3 API (direct) · set `SOURCE=dynamodb` to read the AWS pipeline")


@st.fragment(run_every=SCREEN_SECONDS)
def live() -> None:
    view = feed.engine.view()
    status = feed.status()
    if view is None:
        if status["error"]:
            st.error(f"Could not load vehicles: {status['error']}")
        else:
            st.info("Connecting to the live feed…")
        return
    if view["df"].empty:
        st.warning("No vehicles right now. Is the collector schedule enabled?")
        return
    render_live(view, status, SCREEN_SECONDS)


live()
