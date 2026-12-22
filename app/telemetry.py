import json
import math
import queue
import threading
import time
from collections import defaultdict

from pydantic_core import to_json

from .store import connect


def setup():
    con = connect("telemetry")
    con.execute(
        "create table if not exists traces(id text primary key,ts real,body text)"
    )
    con.execute("create index if not exists recent on traces(ts)")
    return con


class Sink:
    def __init__(self):
        self.q = queue.Queue(10000)
        self.dropped = 0
        self.thread = threading.Thread(target=self.drain, daemon=True)
        self.thread.start()

    def emit(self, event):
        try:
            self.q.put_nowait(event)
        except queue.Full:
            self.dropped += 1

    def drain(self):
        con = setup()
        stopping = False
        while not stopping:
            item = self.q.get()
            if item is None:
                break
            batch = [item]
            # Allow one short window for adjacent completions. A burst then
            # needs one WAL commit instead of racing the next HTTP response.
            deadline = time.monotonic() + 0.010
            while len(batch) < 128:
                try:
                    next_item = self.q.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    break
                if next_item is None:
                    stopping = True
                    break
                batch.append(next_item)
            try:
                con.execute("begin")
                con.executemany(
                    "insert into traces values(?,?,?)",
                    [(t["id"], t["ts"], to_json(t).decode()) for t in batch],
                )
                con.commit()
            except Exception:
                con.rollback()
                self.dropped += len(batch)
        con.close()

    def stop(self):
        self.q.put(None)
        self.thread.join(5)


def summarize(items):
    latency = sorted(t["ms"] for t in items)
    n = len(items)
    eligible = sum(t["cache"] != "bypass" for t in items)

    def pct(p):
        return latency[math.ceil(p * n) - 1] if n else 0

    return dict(
        matches=sum(t.get("agrees", False) for t in items),
        compared=sum("agrees" in t for t in items),
        count=n,
        p50=pct(0.5),
        p95=pct(0.95),
        spend=sum(t["inr"] for t in items),
        errors=sum(t["status"] >= 400 for t in items),
        hits=sum(t["cache"] == "hit" for t in items),
        eligible=eligible,
        tokens=sum(t["tokens"] for t in items),
        fallbacks=sum(t["fallback"] for t in items),
    )


def report(con, start, end):
    items = [
        json.loads(r[0])
        for r in con.execute(
            "select body from traces where ts>=? and ts<? order by ts desc limit 20000",
            (start, end),
        )
    ]

    def group(key):
        buckets = defaultdict(list)
        for t in items:
            if t.get(key):
                buckets[t[key]].append(t)
        return [{"label": k, **summarize(v)} for k, v in buckets.items()]

    hourly = []
    for i in range(24):
        group_items = [
            t for t in items if end - (24 - i) * 3600 <= t["ts"] < end - (23 - i) * 3600
        ]
        hourly.append(summarize(group_items))
    return dict(
        summary=summarize(items),
        teams=group("team"),
        providers=group("provider"),
        experiments=group("arm"),
        recent=items[:80],
        hourly=hourly,
    )
