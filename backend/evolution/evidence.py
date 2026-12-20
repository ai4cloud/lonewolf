"""One chronological observation per connected component of original evidence."""

import math
import re
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from hashlib import sha256
from json import loads
from statistics import mean

from backend.evolution.history import SOURCE, root
from backend.store import safe_path


def authorize(action, table, column, *_):
    if action == sqlite3.SQLITE_SELECT or (
        action == sqlite3.SQLITE_READ
        and table
        in {
            "pipeline_runs",
            "extracted_events",
            "observation",
            "settlement",
            "zsxq_raw_topics",
            "user_feedback",
            "snapshot",
        }
        and column not in {"raw_text", "raw_payload_json", "brief", "html", "detail"}
    ):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


@contextmanager
def reader():
    base = root()
    for suffix in ("-shm", "-wal", "-journal"):
        safe_path(base / ("workbench.sqlite" + suffix))
    path = safe_path(base / "workbench.sqlite")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("pragma trusted_schema=off")
        db.execute("pragma temp_store=memory")
        db.execute("pragma query_only=on")
        db.execute("begin")
        db.set_authorizer(authorize)
        yield db


def components(events):
    # A common disclosure or repost can bridge two different cluster labels.
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for e in events:
        key = ("cluster", e["cluster_key"])
        tokens = {
            (k, v)
            for k in ("topic_id", "announcement_id")
            for v in loads(e[k + "s_json"])
            if v
        }
        refs = loads(e["evidence_refs_json"])
        for r in refs:
            tokens.update(
                (k, r[k])
                for k in ("note_id", "attachment_id", "topic_id", "announcement_id")
                if r.get(k)
            )
            body = re.sub(r"\s+", "", r.get("text", ""))
            if body:
                tokens.add(("body", sha256(body.encode()).digest()))
        e["identified"] = bool(tokens and e["cluster_key"])
        e["topics"] = {v for k, v in tokens if k == "topic_id"}
        origins = sorted(
            (
                r
                for r in refs
                if r.get("topic_id")
                and r.get("tag") == "NORMAL"
                and not r.get("unread")
                and re.fullmatch(SOURCE, r.get("source", ""))
                and "UNKNOWN" not in r["source"]
            ),
            key=lambda r: (r.get("published_at", ""), r["topic_id"]),
        )
        e["sources"] = {r["source"] for r in origins}
        e["origin"] = origins[0]["source"] if origins else None
        for token in tokens:
            parent[find(token)] = find(key)
    groups = defaultdict(list)
    for e in events:
        groups[find(("cluster", e["cluster_key"]))].append(e)
    return groups.values()


def terminal(row, horizon, arm="A"):
    entry = row["windows" if arm == "A" else "control"].get(horizon)
    return bool(
        entry
        and entry["status"]
        in {"OPEN", "LIMIT_UP", "MISSED_OPEN", "SUSPENDED", "DELISTED"}
        and row["execution" if arm == "A" else "b_execution"] != "WAITING"
        and entry["close"]
        and entry["as_of"] > row["day"]
    )


def window(rows, horizon):
    values = [
        r["windows"][horizon]["close"]["excess"] for r in rows if terminal(r, horizon)
    ]
    n = len(values)
    if not n:
        return dict(n=0, win_rate=None, excess=None, wilson95=None)
    p = sum(v > 0 for v in values) / n
    z = 1.959963984540054
    center = p + z * z / (2 * n)
    radius = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)
    return dict(
        n=n,
        win_rate=p,
        excess=mean(values),
        wilson95=[
            max(0, (center - radius) / (1 + z * z / n)),
            min(1, (center + radius) / (1 + z * z / n)),
        ],
    )


# Synthetic comparison assumption only. Never applied to the frozen ledger.
ROUND_TRIP_BPS = 10


def net(row, arm="A"):
    # Per opportunity, no fill means zero exposure. No inferred opening price.
    value = row["windows" if arm == "A" else "control"][10]["open"]
    if row["execution" if arm == "A" else "b_execution"] != "OPEN":
        return 0.0
    return value["excess"] - ROUND_TRIP_BPS / 10000 if value else None


def comparison(rows):
    mature = [r for r in rows if terminal(r, 10)]
    paired = [
        r
        for r in mature
        if terminal(r, 10, "B") and net(r) is not None and net(r, "B") is not None
    ]
    arms = {}
    for arm in "AB":
        picks = [net(r, arm) for r in paired if r[arm] == "PICK"]
        arms[arm] = dict(
            picks=len(picks), net_excess=sum(picks) / len(paired) if paired else None
        )
    misses = [
        dict(ticker=r["ticker"], event_id=r["event_id"])
        for r in mature
        if r["A"] == "BLOCKED" and (net(r) or 0) > 0
    ]
    downside = [r["windows"][10]["close"]["mae"] for r in mature]
    a, b = [arms[k]["net_excess"] for k in "AB"]
    known = [r for r in rows if r["execution"] != "WAITING"]
    return dict(
        **arms,
        paired=len(paired),
        round_trip_bps=ROUND_TRIP_BPS,
        delta=a - b if a is not None and b is not None else None,
        fill_rate=sum(r["execution"] == "OPEN" for r in known) / len(known)
        if known
        else None,
        missed=misses,
        mae_bins=[
            sum(x > -0.05 for x in downside),
            sum(-0.1 < x <= -0.05 for x in downside),
            sum(x <= -0.1 for x in downside),
        ],
    )


def inspect(db, cfg):
    totals = defaultdict(set)
    for t in db.execute("select broker_org,analyst_team,topic_id from zsxq_raw_topics"):
        totals[t["broker_org"] + "::" + t["analyst_team"]].add(t["topic_id"])
    events = [
        dict(r)
        for r in db.execute("""
        select e.event_id,e.run_id,e.cluster_key,e.evidence_refs_json,e.topic_ids_json,e.announcement_ids_json,
          e.verification_level,e.category,a.ticker,a.day,a.pool as A,b.pool as B,a.execution,b.execution as b_execution,f.action
        from extracted_events e join pipeline_runs p on p.run_id=e.run_id
        left join observation a on a.event_id=e.event_id and a.run_id=e.run_id and a.arm='A'
        left join observation b on b.event_id=e.event_id and b.run_id=e.run_id and b.arm='B'
        left join user_feedback f on f.run_id=e.run_id and f.item=e.event_id
        where e.event_direction='POSITIVE' order by p.run_date,p.cutoff,e.event_id""")
    ]
    windows = defaultdict(dict)
    for s in db.execute(
        "select run_id,event_id,arm,horizon,as_of,status,close_metrics,open_metrics from settlement where horizon in (10,20)"
    ):
        windows[s["run_id"], s["event_id"], s["arm"]][s["horizon"]] = dict(
            status=s["status"],
            as_of=s["as_of"],
            close=loads(s["close_metrics"]),
            open=loads(s["open_metrics"]),
        )
    rows = []
    attributed = defaultdict(list)
    verified = defaultdict(set)
    clusters = defaultdict(int)
    duplicates = defaultdict(int)
    for group in components(events):
        origin = next((e["origin"] for e in group if e["origin"]), None)
        topics = set().union(*(e["topics"] for e in group))
        for key in set().union(*(e["sources"] for e in group)):
            ids = topics & totals[key]
            duplicates[key] += max(0, len(ids) - int(key == origin))
            clusters[key] += len({e["cluster_key"] for e in group}) > 1
            if any(
                e["verification_level"] in ("VERIFIED_FILING", "CROSS_VERIFIED")
                for e in group
            ):
                verified[key].update(ids)
        row = next((e for e in group if e["day"] and e["identified"]), None)
        if not row:
            continue
        row["windows"] = windows[row["run_id"], row["event_id"], "A"]
        row["control"] = windows[row["run_id"], row["event_id"], "B"]
        rows.append(row)
        if (
            origin
            and row["origin"] == origin
            and row["topics"] & totals.get(origin, set())
        ):
            attributed[origin].append(row)
        else:
            row["origin"] = None
    guard = cfg["evolution_guardrails"]
    sources = {}
    for key, topics in totals.items():
        subset = attributed[key]
        main = window(subset, 10)
        sources[key] = dict(
            total_topics=len(topics),
            verification_rate=len(verified[key]) / len(topics) if topics else None,
            t10=main,
            t20=window(subset, 20),
            immature=len(subset) - main["n"],
            duplicates=duplicates[key],
            cross_cluster=clusters[key],
            gap=max(0, guard["min_samples_l1_weight_update"] - main["n"]),
        )
    mature = [r for r in rows if terminal(r, 10)]
    available = sum(
        bool(r["windows"][10]["close"].get("settled_on")) and net(r) is not None
        for r in mature
    )
    return dict(
        sources=sources,
        ab=comparison(rows),
        l3=dict(
            n=len(mature),
            available=available,
            days=len({r["day"] for r in mature}),
            immature=len(rows) - len(mature),
            gap=max(0, guard["min_samples_l3_param_search"] - available),
        ),
    ), mature
