"""Web projections. Each request reads one published market generation."""

import hashlib
import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, localcontext

from sqlalchemy import text
from sqlmodel import select

from backend.adapters.duck_worker import read
from backend.adapters.market import read_market
from backend.pipeline.technical import dec, pct
from backend.positions import portfolio
from backend.research_view import (
    decisions as decision_views,
)
from backend.research_view import (
    event_feedback,
    event_view,
    named,
    observations,
    structured,
    summary,
    ticker_codes,
)
from backend.stock_names import resolve
from backend.store import (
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
        return {"v_daily_qfq": [], "v_daily": [], "wb_index_daily": [], "missing": True}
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


def run_events(s, run):
    return [
        event_view(event)
        for event in s.exec(
            select(Event)
            .where(Event.run_id == run.run_id)
            .order_by(Event.priority.desc(), Event.signal_score.desc(), Event.event_id)
        )
    ]


def run_names(s, run):
    tickers = s.exec(select(Event.tickers_json).where(Event.run_id == run.run_id))
    return resolve(
        s, {ticker for value in tickers for ticker in json.loads(value)}, run
    )


def project(s, run):
    events = run_events(s, run)
    decisions = decision_views(s, run, events)
    gaps = json.loads(run.gaps_json)
    coverage = json.loads(run.coverage_json)
    return dict(
        brief=run.brief,
        events=events,
        decisions=decisions,
        gaps=gaps,
        coverage=coverage,
        summary=summary(s, run, coverage, events, decisions, gaps),
        structured_brief=structured(s, run, events, gaps, coverage),
        ticker_names=named(s, run, events),
        feedback=event_feedback(s, run),
    )


def chart_context(s, run, ticker=None):
    events = run_events(s, run)
    positions = {p["ticker"] for p in portfolio(s)["positions"] if p["quantity"]}
    mentions = ticker_codes(events)
    rows = observations(s, run)
    states = {o.ticker: o.state for o in reversed(rows)}
    picks = list(dict.fromkeys(o.ticker for o in rows if o.pool == "PICK"))
    codes = positions | mentions | set(picks) | ({ticker} if ticker else set())
    names = resolve(s, codes, run)

    def items(codes):
        return [
            dict(
                ticker=code,
                name=names.get(code),
                state=states.get(code),
                event_count=sum(code in event["tickers"] for event in events),
            )
            for code in codes
        ]

    return (
        events,
        names,
        dict(
            picks=items(picks),
            mentioned=items(sorted(mentions)),
            holdings=items(sorted(positions)),
        ),
    )


STOP_KEYS = ("atr_stop", "structural_stop")


def signal(obs, bars):
    reference = next((b for b in bars if b["trade_date"] == obs["day"]), None)
    result = dict(day=obs["day"], state=obs["state"], event_id=obs["event_id"])
    # Multiply before dividing. Keep more precision than two binary64 inputs
    # together so an exact boundary isn't rounded to the displayed price.
    with localcontext() as ctx:
        ctx.prec = 50
        for key in STOP_KEYS:
            result[key] = (
                dec(obs[key]) * dec(reference["close"]) / dec(obs["signal_close"])
                if reference and obs[key] is not None
                else None
            )
    return result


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
    cfg = rules(run.rules_version)["technical_gate"]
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
                volume=b.get("volume"),
                amount_wan=b.get("amount_wan"),
                ma20=avg(cfg["ma20_period"]),
                ma888=ma,
                lower=ma * (1 - pct(setup["shallow_break_max_below_pct"]))
                if ma
                else None,
                upper=ma / (1 - pct(setup["approaching_drop_pct_max"])) if ma else None,
            )
        )
    events, names, candidates = chart_context(s, run, ticker)
    return dict(
        ticker_name=names.get(ticker),
        events=[event for event in events if ticker in event["tickers"]],
        candidates=candidates,
        ticker_names=names,
        feedback=event_feedback(s, run),
        points=json.loads(json.dumps(points, default=float)),
        signals=json.loads(
            json.dumps([signal(o.model_dump(), bars) for o in selected], default=float)
        ),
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
    pending_settlements = {}
    for arm in "AB":
        all_rows = [pair[arm] for pair in pairs.values()]
        picks = [row for row in all_rows if row["pool"] == "PICK"]
        for scope, rows in [("all", all_rows), ("picks", picks)]:
            missed = sum(row["execution"] not in ("OPEN", "WAITING") for row in rows)
            key = arm + "_" + scope
            totals[key] = dict(
                total=len(rows),
                missed=missed,
                waiting=sum(row["execution"] == "WAITING" for row in rows),
                ratio=missed / len(rows) if rows else None,
            )
            pending_settlements[key] = sum(
                not set(json.loads(row["terms"]).get("horizons", []))
                <= {window["horizon"] for window in row["windows"]}
                for row in rows
            )
    snap = s.get(Snapshot, run.run_id)
    return dict(
        pairs=list(pairs.values()),
        ticker_names=resolve(s, {p["ticker"] for p in pairs.values()}, run),
        totals=totals,
        pending_settlements=pending_settlements,
        snapshot=json.loads(snap.inputs) if snap else None,
    )


def health_inputs(s, data, run):
    """Read once under the request's SQLite transaction and one market connection."""
    cfg = rules()
    day = run.run_date
    book = portfolio(s, day)
    for trade in book["trades"]:
        for field in ("price", "fee"):
            trade[field] = format((dec(trade[field]) or Decimal(0)).normalize(), "f")
    holdings = [p for p in book["positions"] if p["quantity"]]
    tickers = {p["ticker"] for p in holdings}
    market = prices(data, sorted(tickers))
    benchmark = cfg["regime"]["benchmark_index"]
    calendar = sorted(
        {
            row["trade_date"]
            for row in market.get("wb_index_daily", [])
            if row["ticker"] == benchmark
        }
    )
    # A later publication can establish coverage, never add future sessions.
    covers_end = bool(calendar and calendar[-1] >= day)
    trading_days = [
        d for d in calendar if d < day or d == day and run.session_type == "close"
    ]
    calendar_start = calendar[0] if calendar and calendar[0] <= day else None
    bars = defaultdict(list)
    latest = {}

    def eligible(row):
        d = row["trade_date"]
        return row["ticker"] in tickers and (
            d < day or d == day and run.session_type == "close"
        )

    # Both read paths return rows ordered by date and ticker.
    for row in market["v_daily_qfq"]:
        if eligible(row):
            bars[row["ticker"]].append(
                {k: row.get(k) for k in ("trade_date", "close", "factor")}
            )
    for row in market["v_daily"]:
        if eligible(row):
            latest[row["ticker"]] = {
                k: row.get(k) for k in ("trade_date", "status", "factor", "close")
            }

    risk_day = s.exec(
        select(SourceDay)
        .where(SourceDay.day <= day, SourceDay.risks.is_not(None))
        .order_by(SourceDay.day.desc())
    ).first()
    risks = json.loads(risk_day.risks) if risk_day else {}
    negatives = defaultdict(list)
    for event in s.exec(
        select(Event)
        .where(Event.run_id == run.run_id, Event.event_direction == "NEGATIVE_UPDATE")
        .order_by(Event.event_id)
    ):
        for ticker in json.loads(event.tickers_json):
            negatives[ticker].append(
                dict(event_id=event.event_id, text=event.fact_summary)
            )
    items = []
    for position in holdings:
        t = position["ticker"]
        event = s.get(Event, position["event_id"]) if position["event_id"] else None
        obs = s.get(Observation, (event.run_id, "A", event.event_id)) if event else None
        items.append(
            dict(
                position=position,
                negative=negatives[t],
                risk=risks.get(t),
                bars=bars[t],
                raw=latest.get(t),
                observation=obs.model_dump(
                    include={"day", "state", "event_id", "signal_close", *STOP_KEYS}
                )
                if obs
                else None,
            )
        )
    return dict(
        schema=1,
        run_id=run.run_id,
        day=day,
        session=run.session_type,
        trades=book["trades"],
        items=items,
        risk_day=risk_day.day if risk_day else None,
        market_missing=market.get("missing", False),
        benchmark=benchmark,
        calendar=trading_days,
        calendar_start=calendar_start,
        covers_end=covers_end,
        rules_version=cfg["version"],
        max_age=cfg["technical_gate"]["time_invalidation_days"],
        risk_window=cfg["event_filter"]["risk_window_days"],
        unlock_limit=cfg["event_filter"]["max_unlock_ratio_30d_pct"],
    )


def examine(inputs, item):
    day = inputs["day"]
    close_session = inputs["session"] == "close"
    position = item["position"]
    since = position["since"]
    start = inputs["calendar_start"]
    age = None
    if inputs["covers_end"] and start and start <= since:
        age = sum(d > since for d in inputs["calendar"])
    alerts = ["NEGATIVE_UPDATE"] if item["negative"] else []
    bars = item["bars"]
    current = bars[-1] if bars else {}
    close = current.get("close")
    obs = item["observation"]
    stops = signal(obs, bars) if obs else {}
    if age is None or close is None or close_session and current["trade_date"] != day:
        alerts.append("行情待核")
    if stops.get("atr_stop") is None:
        alerts.append("无可比信号止损")
    for key in STOP_KEYS:
        if (
            close is not None
            and stops.get(key) is not None
            and dec(close) <= stops[key]
        ):
            alerts.append(key)
    risk = item["risk"]
    if not risk or inputs["risk_day"] < day:
        alerts.append("风险数据待核")
    raw = item["raw"]
    if (
        raw
        and raw["status"] in ("SUSPENDED", "DELISTED")
        or risk
        and risk["trading"] == "SUSPENDED"
    ):
        alerts.append("停牌或退市")
    if risk:
        if risk["st"] != "NORMAL":
            alerts.append(risk["st"])
        until = (
            date.fromisoformat(day) + timedelta(days=inputs["risk_window"])
        ).isoformat()
        if sum(dec(x["pct"]) for x in risk["unlocks"] if day < x["day"] <= until) > dec(
            inputs["unlock_limit"]
        ):
            alerts.append("解禁超限")
    if age is not None and age > inputs["max_age"]:
        alerts.append("持仓超期")
    return dict(
        **position,
        alerts=alerts,
        negative=item["negative"],
        stops=stops,
        age=age,
        close=close,
        price_day=current.get("trade_date"),
        risk_day=inputs["risk_day"],
    )


def stored_checkup(s, data, run):
    columns = {r[1] for r in s.exec(text("pragma table_info(health)"))}
    if "input_fingerprint" not in columns:
        return None
    saved = s.get(Health, run.run_id)
    if not saved or not saved.input_fingerprint:
        return None
    inputs = health_inputs(s, data, run)
    return (
        json.loads(saved.result)
        if saved.input_fingerprint == fingerprint(inputs)
        else None
    )


def fingerprint(inputs):
    return hashlib.sha256(dump(inputs).encode()).hexdigest()


def checkup(s, data, run):
    inputs = health_inputs(s, data, run)
    digest = fingerprint(inputs)
    columns = {r[1] for r in s.exec(text("pragma table_info(health)"))}
    legacy = "input_fingerprint" not in columns
    saved = None if legacy else s.get(Health, run.run_id)
    if saved and saved.input_fingerprint == digest:
        return json.loads(saved.result)
    result = [examine(inputs, item) for item in inputs["items"]]
    result.sort(key=lambda p: not p["negative"])
    report = dict(
        run_id=run.run_id, rules_version=inputs["rules_version"], items=result
    )
    payload = json.dumps(
        report, ensure_ascii=False, sort_keys=True, default=float, allow_nan=False
    )
    if legacy:
        s.execute(
            text(
                "insert into health (run_id, result) values (:run_id, :result) "
                "on conflict(run_id) do update set result = excluded.result"
            ),
            {"run_id": run.run_id, "result": payload},
        )
        s.commit()
        return json.loads(payload)
    saved = saved or Health(run_id=run.run_id)
    saved.result = payload
    saved.input_fingerprint = digest
    s.add(saved)
    s.commit()
    return json.loads(payload)
