"""Background feed: keeps the real-time engine supplied, independent of who is viewing.

Modes, chosen automatically:
- stream   MBTA_API_KEY set: MBTA's server-sent-event stream. The MBTA pushes each vehicle
           change as it happens; we hand a fresh snapshot to the engine every TICK_SECONDS.
- poll     no key: GET /vehicles every POLL_SECONDS (anonymous limit is 20 calls/min).
- dynamodb SOURCE=dynamodb: scan the M2 latest table every DYNAMO_SECONDS. The AWS path
           only changes when M1's collector runs, which is once a minute.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import pandas as pd

import data_sources as D
from realtime import Engine

TICK_SECONDS = 2
POLL_SECONDS = 4  # 15 calls/min, under the anonymous limit of 20
DYNAMO_SECONDS = 10
RETRY_SECONDS = 15


def to_frame(records: list[dict[str, Any]]) -> pd.DataFrame:
    df = pd.DataFrame([r for r in records if r["latitude"] is not None and r["longitude"] is not None])
    if not df.empty:
        df["updated_at"] = pd.to_datetime(df["updated_at"], utc=True, errors="coerce")
    return df


class LiveFeed:
    def __init__(self, engine: Engine):
        self.engine = engine
        self.source = D.source_name()
        self.mode = "dynamodb" if self.source == "dynamodb" else ("stream" if D.mbta_headers() else "poll")
        self.interval = {"stream": TICK_SECONDS, "poll": POLL_SECONDS, "dynamodb": DYNAMO_SECONDS}[self.mode]
        self.connected = False
        self.last_ok: float | None = None
        self.last_error: str | None = None
        self.messages = 0  # stream messages or poll responses received
        # stream state
        self._vehicles: dict[str, dict] = {}
        self._included: dict[tuple[str, str], dict] = {}
        self._dirty = False
        self._state_lock = threading.Lock()

    def start(self) -> "LiveFeed":
        threading.Thread(target=self._run, name="mbta-feed", daemon=True).start()
        return self

    # ---------- helpers ----------
    def _ingest(self, records: list[dict[str, Any]]) -> None:
        df = to_frame(records)
        if not df.empty:
            self.engine.ingest(df)
            self.last_ok = time.time()
            self.last_error = None

    def status(self) -> dict[str, Any]:
        age = None if self.last_ok is None else time.time() - self.last_ok
        return {"mode": self.mode, "interval": self.interval, "connected": self.connected,
                "age": age, "error": self.last_error, "messages": self.messages}

    # ---------- loops ----------
    def _run(self) -> None:
        while True:
            try:
                if self.mode == "stream":
                    self._stream()
                else:
                    self._poll_loop()
            except Exception as exc:  # keep the feed alive; show the error on the page
                self.connected = False
                self.last_error = f"{type(exc).__name__}: {exc}"
                time.sleep(RETRY_SECONDS)

    def _poll_loop(self) -> None:
        while True:
            t0 = time.time()
            try:
                records = D.from_dynamodb() if self.mode == "dynamodb" else D.from_mbta()
                self.messages += 1
                self.connected = True
                self._ingest(records)
                wait = self.interval
            except Exception as exc:
                self.connected = False
                self.last_error = f"{type(exc).__name__}: {exc}"
                wait = 60 if "429" in str(exc) else RETRY_SECONDS  # back off hard on rate limiting
            time.sleep(max(0.0, wait - (time.time() - t0)))

    def _stream(self) -> None:
        import requests

        headers = {**D.mbta_headers(), "Accept": "text/event-stream"}
        with requests.get(D.MBTA_URL, params={"include": "route,trip,stop"}, headers=headers, stream=True, timeout=(10, 60)) as resp:
            if resp.status_code != 200:
                raise RuntimeError(f"stream refused: HTTP {resp.status_code}")
            self.connected = True
            ticker = threading.Thread(target=self._tick_loop, args=(resp,), daemon=True)
            ticker.start()
            event = None
            for line in resp.iter_lines(decode_unicode=True):
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:") and event:
                    self._apply(event, json.loads(line[5:]))
                    self.messages += 1
        self.connected = False
        raise RuntimeError("stream closed by server")

    def _apply(self, event: str, data: Any) -> None:
        with self._state_lock:
            if event == "reset":
                self._vehicles, self._included = {}, {}
                for res in data:
                    self._put(res)
            elif event in ("add", "update"):
                self._put(data)
            elif event == "remove":
                if data.get("type") == "vehicle":
                    self._vehicles.pop(data["id"], None)
                else:
                    self._included.pop((data.get("type"), data.get("id")), None)
            self._dirty = True

    def _put(self, res: dict) -> None:
        if res.get("type") == "vehicle":
            self._vehicles[res["id"]] = res
        else:
            self._included[(res.get("type"), res.get("id"))] = res.get("attributes", {})

    def _tick_loop(self, resp) -> None:
        """Every TICK_SECONDS, turn the current stream state into a snapshot for the engine."""
        while self.connected and not resp.raw.closed:
            time.sleep(TICK_SECONDS)
            with self._state_lock:
                if not self._dirty:
                    continue
                vehicles, included = list(self._vehicles.values()), dict(self._included)
                self._dirty = False
            self._ingest(D.parse_vehicles(vehicles, included, D.now_iso()))
