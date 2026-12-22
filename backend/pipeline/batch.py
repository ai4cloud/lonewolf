"""Join the closing dependencies and freeze one common input before either arm."""

import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from sqlmodel import select

from backend.adapters.eastmoney import CACHE_VERSION, RiskPages
from backend.adapters.market import (
    DumpInvalid,
    Gap,
    fetch,
    normalize,
    prepare_dump,
    publish,
    reject,
    risk_batch,
)
from backend.ledger import settle
from backend.pipeline.technical import features, rank
from backend.store import (
    Event,
    Observation,
    Run,
    Snapshot,
    SourceDay,
    StockName,
    dump,
    uid,
)


def recover(session, run, events):
    """Carry a delayed close forward without researching the same posts twice."""
    last = session.exec(
        select(Run)
        .where(
            Run.run_date == run.run_date,
            Run.session_type == "close",
            Run.report_version < run.report_version,
        )
        .order_by(Run.report_version.desc())
    ).first()
    if (
        not last
        or last.rules_version != run.rules_version
        or json.loads(last.coverage_json).get("market_ready") is not False
    ):
        return
    current = {e.cluster_key for e in events}
    revised = {
        r.get("topic_id")
        for e in events
        for r in json.loads(e.evidence_refs_json)
        if "topic_id" in r
    }
    for previous in session.exec(select(Event).where(Event.run_id == last.run_id)):
        if previous.cluster_key in current or revised.intersection(
            json.loads(previous.topic_ids_json)
        ):
            continue
        clone = Event(
            **(
                previous.model_dump()
                | dict(
                    event_id=uid(), run_id=run.run_id, parent_event_id=previous.event_id
                )
            )
        )
        session.add(clone)
        events.append(clone)
    session.flush()


def start(pool, session, ports, day, config):
    cache = session.get(SourceDay, day) or SourceDay(day=day)
    session.add(cache)
    prices = pool.submit(fetch, ports, day, config["market"], cache.daily_limited)
    if isinstance(ports.risk_page, RiskPages) and cache.risks:
        if json.loads(cache.risks).get(CACHE_VERSION) != ports.risk_page.cache_version:
            cache.risks = None
    risks = None if cache.risks else pool.submit(risk_batch, ports, day, config)
    return cache, prices, risks


def finish(data, session, run, events, config, gaps, jobs, financial=None, ports=None):
    if jobs is None:
        return dict(
            reason="盘前增量仅更新事件，未假设开盘成交", cards={}, picks=[], blocked=[]
        )
    cache, prices, risks = jobs
    if risks:
        rows = risks.result()
        if rows:
            if isinstance(ports.risk_page, RiskPages):
                rows[CACHE_VERSION] = ports.risk_page.cache_version
            cache.risks = dump(rows)
        if financial and ports:
            names = ports.risk_page.stock_names
            if names:
                existing = set(
                    session.exec(
                        select(StockName.ticker).where(StockName.day == run.run_date)
                    )
                )
                session.add_all(
                    StockName(ticker=ticker, day=run.run_date, name=names[ticker])
                    for ticker in names.keys() - existing
                )
    try:
        raw, cache.daily_limited, source = prices.result()
        if financial and financial.rejected:
            # A denial on the optional notice port also invalidates this batch.
            raise Gap("拒绝 2004")
        if raw is None:
            raise Gap(source)
        stage = raw.get("stage")
        daily_kind = "daily-k-10d" if raw.get("delta") else "daily-k"
        try:
            daily_dates = (
                prepare_dump(data, raw, run.run_date, config)
                if stage is not None
                else None
            )
            package = normalize(raw, run.run_date, config)
            if (
                daily_dates is not None
                and daily_dates
                != [x["trade_date"] for x in package["index_daily"]][-20:]
            ):
                raise DumpInvalid("incoming_invalid")
        except DumpInvalid as error:
            if financial:
                financial.forget_cached_dumps(
                    daily_kind
                    if str(error) == "incoming_invalid"
                    else "adjustment-factors"
                )
            raise
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            raise Gap("marketdb validate 字段异常") from None
        tickers = set(session.exec(select(Observation.ticker)))
        for event in events:
            tickers.update(json.loads(event.tickers_json))
        current = {
            x["ticker"] for x in package["bars"] if x["trade_date"] == run.run_date
        }
        if any(
            set(json.loads(e.tickers_json)) - current
            for e in events
            if e.status == "RESEARCHED"
        ):
            if financial:
                financial.forget_cached_dumps(daily_kind)
            raise Gap("候选标的覆盖不足")
        with publish(data, package, sorted(tickers), prepared=stage) as market:
            result = compare(
                session,
                run,
                events,
                config,
                gaps,
                market,
                json.loads(cache.risks or "{}"),
                source,
            )
            settle(session, market, run.run_date, recorded_on=run.cutoff[:10])
            session.flush()
        return result
    except Gap as error:
        reason = f"{error}，仅事件摘要，暂停技术精选和结算"
        gaps.append(reason)
        return dict(reason=reason, cards={}, picks=[], blocked=[])


def compare(session, run, events, config, gaps, market, risks, source):
    day = run.run_date
    breadth = next(
        row for row in market["wb_market_breadth_daily"] if row["trade_date"] == day
    )
    status = {
        x["ticker"]: x["status"] for x in market["v_daily"] if x["trade_date"] == day
    }
    series = defaultdict(list)
    for x in market["v_daily_qfq"]:
        series[x["ticker"]].append(x)
    items = []
    cards = {}
    rejected = {}
    revoked = {e.cluster_key for e in events if e.event_direction == "NEGATIVE_UPDATE"}
    for e in events:
        if e.status != "RESEARCHED" or e.verification_level not in (
            "VERIFIED_FILING",
            "CROSS_VERIFIED",
        ):
            continue
        ticker = json.loads(e.tickers_json)[0]
        risk = risks.get(ticker)
        bars = series[ticker]
        reasons = reject(risk, bars, status.get(ticker), config)
        if e.cluster_key in revoked:
            reasons.append("同批反证")
        f = features(bars, config["technical_gate"])
        if not reasons and not f:
            reasons = ["有效K线不足"]
        if reasons:
            rejected[e.event_id] = dict(risk=risk, reasons=reasons)
            cards[e.event_id] = "排雷 · " + "、".join(reasons)
            gaps.append(ticker + " " + cards[e.event_id])
            continue
        items.append(
            dict(
                ticker=ticker,
                event_id=e.event_id,
                verification_level=e.verification_level,
                evidence=json.loads(e.evidence_refs_json),
                signal_score=e.signal_score,
                features=f,
                bars=bars,
                risk=risk,
            )
        )
    snapshot = Snapshot(
        run_id=run.run_id,
        inputs=dump(
            dict(
                day=day,
                rules_version=run.rules_version,
                source=source,
                breadth=breadth,
                candidates=items,
                rejected=rejected,
            )
        ),
    )
    session.add(snapshot)
    session.flush()
    frozen = json.loads(snapshot.inputs)["candidates"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = [
            pool.submit(rank, frozen, breadth["regime"], config, arm) for arm in "AB"
        ]
        arms = [task.result() for task in future]
    terms = config["ledger"] | dict(
        published_at=run.cutoff,
        open_time=config["market"]["open_time"],
        benchmark=config["regime"]["benchmark_index"],
    )
    picks = []
    blocked = []
    lookup = {e.event_id: e for e in events}
    for arm, results in zip("AB", arms, strict=True):
        for row in results:
            event_id = row["event_id"]
            close = row["features"]["close"]
            session.add(
                Observation(
                    run_id=run.run_id,
                    arm=arm,
                    day=day,
                    signal_close=close,
                    terms=dump(terms),
                    reasons=dump(row["reasons"]),
                    **{
                        k: row[k]
                        for k in (
                            "ticker",
                            "event_id",
                            "rank",
                            "pool",
                            "state",
                            "ma888_bonus",
                            "signal_score",
                            "total_score",
                            "atr_stop",
                            "structural_stop",
                        )
                    },
                )
            )
            detail = f"{arm}组 {row['pool']} 名次 {row['rank'] or '—'} · {row['state']} +{row['ma888_bonus']} · 总分 {row['total_score']} · {'、'.join(row['reasons'])}"
            if arm == "A":
                cards[event_id] = (
                    f"{day} 收盘 {close} · MA20 {row['features']['ma20']} · MA888 {row['ma888'] or '—'} · 常规止损 {row['atr_stop']} · 结构止损 {row['structural_stop'] or '—'}\n"
                    + detail
                )
                if row["pool"] == "PICK":
                    picks.append(event_id)
                if row["pool"] == "BLOCKED":
                    blocked.append(
                        (
                            lookup[event_id],
                            f"{day} {row['ticker']} {'、'.join(row['reasons'])}",
                        )
                    )
            else:
                cards[event_id] += "\n" + detail
    macro = {
        r["ticker"]: r["value"]
        for r in market["wb_macro_series"]
        if r["trade_date"] <= day
    }
    # 1 billion CNY = 10 亿元. Keep the comparison and persisted values in billions.
    turnover_yi = Decimal(str(breadth["turnover_billion"])).scaleb(1)
    hint = "（低成交提示）" if breadth["low_turnover"] else ""
    limit_label = breadth["limit_ratio"]
    if limit_label is None:
        up = breadth["limit_up"]
        limit_label = f"{up}/0（无跌停）" if up else "0/0"
    background = f"{day} {source} · {breadth['regime']} · 沪深300 {breadth['index_close']} / MA20 {breadth['index_ma']} · 全A成交 {turnover_yi:f} 亿元{hint} · 均额比 {breadth['turnover_ratio']} · 封板率 {breadth['seal_rate']} · 涨跌停比 {limit_label} · 宏观背景 {dump(macro)}"
    reason = (
        "无通过来源核验和排雷的精研事件" if not items else "技术规则拦截或展示名额为零"
    )
    return dict(
        background=background,
        reason=reason,
        cards=cards,
        picks=picks,
        blocked=[
            v for _, v in sorted(blocked, key=lambda pair: blocked_order(pair[0]))
        ][: min(2, config["event_filter"]["brief_blocked_highlights_max"])],
    )


def blocked_order(event):
    return (
        not event.priority,
        event.verification_level != "VERIFIED_FILING",
        -event.signal_score,
        event.event_id,
    )
