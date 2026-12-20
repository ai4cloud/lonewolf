"""Web projections. Each request reads one published market generation."""

import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlmodel import select

from backend.adapters.duck_worker import read
from backend.adapters.market import read_market
from backend.pipeline.technical import dec, pct
from backend.positions import portfolio
from backend.store import (
    Decision,
    Event,
    Health,
    Observation,
    Settlement,
    Snapshot,
    SourceDay,
    dump,
    rules,
)


def prices(data, tickers):
    if data.path("market.duckdb.wal").exists():
        raise ValueError
    if not data.path("market.duckdb").exists() or not tickers:
        return {"v_daily_qfq": [], "v_daily": []}
    try:
        import duckdb
    except ImportError:
        return read_market(data, tickers)
    with duckdb.connect(
        str(data.path("market.duckdb")),
        read_only=True,
        config={
            "enable_external_access": "false",
            "threads": "2",
            "temp_directory": "",
        },
    ) as db:
        return json.loads(json.dumps(read(db, tickers), default=str, allow_nan=False))


def project(s, run):
    events = []
    for event in s.exec(
        select(Event)
        .where(Event.run_id == run.run_id)
        .order_by(Event.priority.desc(), Event.signal_score.desc())
    ):
        events.append(
            {
                k.removesuffix("_json"): json.loads(v)
                if k.endswith("_json") or k == "falsification_conditions"
                else v
                for k, v in event.model_dump().items()
            }
        )
    decisions = [
        dict(reason=r.reason, refs=json.loads(r.refs_json))
        for r in s.exec(select(Decision).where(Decision.run_id == run.run_id))
    ]
    return dict(
        brief=run.brief,
        events=events,
        decisions=decisions,
        gaps=json.loads(run.gaps_json),
        coverage=json.loads(run.coverage_json),
    )


def signal(obs, bars):
    reference = next((b for b in bars if b["trade_date"] == obs.day), None)
    ratio = dec(reference["close"]) / dec(obs.signal_close) if reference else None
    return dict(
        day=obs.day,
        state=obs.state,
        event_id=obs.event_id,
        **{
            key: float(dec(value) * ratio) if ratio and value is not None else None
            for key, value in [
                ("atr_stop", obs.atr_stop),
                ("structural_stop", obs.structural_stop),
            ]
        },
    )


def chart(s, data, ticker, run):
    bars = prices(data, [ticker])["v_daily_qfq"]
    selected = list(
        s.exec(
            select(Observation).where(
                Observation.ticker == ticker,
                Observation.arm == "A",
                Observation.run_id == run.run_id,
            )
        )
    )
    cfg = rules()["technical_gate"]
    setup = cfg["ma888_setup"]
    sums = [Decimal(0)]
    points = []
    for b in bars:
        sums.append(sums[-1] + dec(b["close"]))

        def avg(n, sums=sums):
            return (sums[-1] - sums[-1 - n]) / n if len(sums) > n else None

        ma = avg(setup["period"])
        points.append(
            dict(
                time=b["trade_date"],
                **{key: b[key] for key in ("open", "high", "low", "close")},
                ma20=avg(cfg["ma20_period"]),
                ma888=ma,
                lower=ma * (1 - pct(setup["shallow_break_max_below_pct"]))
                if ma
                else None,
                upper=ma / (1 - pct(setup["approaching_drop_pct_max"])) if ma else None,
            )
        )
    return dict(
        points=json.loads(json.dumps(points, default=float)),
        signals=[signal(o, bars) for o in selected],
    )


def book(s, run):
    pairs = {}
    settled = defaultdict(list)
    for row in s.exec(
        select(Settlement)
        .where(Settlement.run_id == run.run_id)
        .order_by(Settlement.horizon)
    ):
        settled[row.event_id, row.arm].append(
            dict(
                horizon=row.horizon,
                as_of=row.as_of,
                status=row.status,
                valuation="VALUED"
                if json.loads(row.close_metrics) is not None
                else "STALE"
                if row.status == "SUSPENDED"
                else row.status,
                close_metrics=json.loads(row.close_metrics),
                open_metrics=json.loads(row.open_metrics),
            )
        )
    for obs in s.exec(
        select(Observation)
        .where(Observation.run_id == run.run_id)
        .order_by(Observation.ticker, Observation.event_id)
    ):
        pair = pairs.setdefault(
            obs.event_id, dict(ticker=obs.ticker, event_id=obs.event_id)
        )
        pair[obs.arm] = obs.model_dump() | dict(
            reasons=json.loads(obs.reasons), windows=settled[obs.event_id, obs.arm]
        )
    for pair in pairs.values():
        arms = "".join(a for a in "AB" if pair[a]["pool"] == "PICK")
        pair["group"] = {"AB": "共同", "A": "仅A", "B": "仅B", "": "反事实"}[arms]
    totals = {}
    for arm in "AB":
        all_rows = [pair[arm] for pair in pairs.values()]
        picks = [row for row in all_rows if row["pool"] == "PICK"]
        for scope, rows in [("all", all_rows), ("picks", picks)]:
            missed = sum(row["execution"] not in ("OPEN", "WAITING") for row in rows)
            totals[arm + "_" + scope] = dict(
                total=len(rows),
                missed=missed,
                waiting=sum(row["execution"] == "WAITING" for row in rows),
                ratio=missed / len(rows) if rows else None,
            )
    snap = s.get(Snapshot, run.run_id)
    return dict(
        pairs=list(pairs.values()),
        totals=totals,
        snapshot=json.loads(snap.inputs) if snap else None,
    )


def checkup(s, data, run):
    saved = s.get(Health, run.run_id)
    if saved:
        return json.loads(saved.result)
    cfg = rules()
    gate = cfg["technical_gate"]
    rule = cfg["event_filter"]
    day = run.run_date
    holdings = [p for p in portfolio(s, day)["positions"] if p["quantity"]]
    market = prices(data, [p["ticker"] for p in holdings])
    risk_day = s.exec(
        select(SourceDay)
        .where(SourceDay.day <= day, SourceDay.risks.is_not(None))
        .order_by(SourceDay.day.desc())
    ).first()
    risks = json.loads(risk_day.risks) if risk_day else {}
    negatives = defaultdict(list)
    for event in s.exec(
        select(Event).where(
            Event.run_id == run.run_id, Event.event_direction == "NEGATIVE_UPDATE"
        )
    ):
        for t in json.loads(event.tickers_json):
            negatives[t].append(dict(event_id=event.event_id, text=event.fact_summary))
    result = []
    for p in holdings:
        t = p["ticker"]
        alerts = ["NEGATIVE_UPDATE"] if negatives[t] else []
        bars = [
            x
            for x in market["v_daily_qfq"]
            if x["ticker"] == t
            and (
                x["trade_date"] < day
                or x["trade_date"] == day
                and run.session_type == "close"
            )
        ]
        current = bars[-1] if bars else {}
        close = current.get("close")
        event = s.get(Event, p["event_id"]) if p["event_id"] else None
        obs = s.get(Observation, (event.run_id, "A", event.event_id)) if event else None
        stops = signal(obs, bars) if obs else {}
        if (
            close is None
            or run.session_type == "close"
            and current["trade_date"] != day
        ):
            alerts.append("行情待核")
        if stops.get("atr_stop") is None:
            alerts.append("无可比信号止损")
        for key in ("atr_stop", "structural_stop"):
            if (
                close is not None
                and stops.get(key) is not None
                and dec(close) <= dec(stops[key])
            ):
                alerts.append(key)
        risk = risks.get(t)
        if not risk or risk_day.day < day:
            alerts.append("风险数据待核")
        raw = [
            r
            for r in market["v_daily"]
            if r["ticker"] == t
            and (
                r["trade_date"] < day
                or run.session_type == "close"
                and r["trade_date"] == day
            )
        ]
        if (
            raw
            and raw[-1]["status"] in ("SUSPENDED", "DELISTED")
            or risk
            and risk["trading"] == "SUSPENDED"
        ):
            alerts.append("停牌或退市")
        if risk:
            if risk["st"] != "NORMAL":
                alerts.append(risk["st"])
            until = (
                date.fromisoformat(day) + timedelta(days=rule["risk_window_days"])
            ).isoformat()
            if sum(
                dec(x["pct"]) for x in risk["unlocks"] if day < x["day"] <= until
            ) > dec(rule["max_unlock_ratio_30d_pct"]):
                alerts.append("解禁超限")
        age = (date.fromisoformat(day) - date.fromisoformat(p["since"])).days
        if age > gate["time_invalidation_days"]:
            alerts.append("持仓超期")
        result.append(
            dict(
                **p,
                alerts=alerts,
                negative=negatives[t],
                stops=stops,
                age=age,
                close=close,
                price_day=current.get("trade_date"),
                risk_day=risk_day.day if risk_day else None,
            )
        )
    result.sort(key=lambda p: not p["negative"])
    report = dict(run_id=run.run_id, rules_version=cfg["version"], items=result)
    s.add(Health(run_id=run.run_id, result=dump(report)))
    s.commit()
    return report
