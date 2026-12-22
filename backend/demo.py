"""Deterministic synthetic prices, signed posts and paginated risks."""

import os
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlmodel import Session

from backend.adapters.ports import Ports, Settings
from backend.store import (
    Data,
    Event,
    Feedback,
    Observation,
    Run,
    Settlement,
    Snapshot,
    Topic,
    dump,
    rules,
    safe_path,
)

DAY = "2026-12-18"


def dates(day, n):
    d = date.fromisoformat(day)
    result = []
    while len(result) < n:
        if d.weekday() < 5:
            result.append(d.isoformat())
        d -= timedelta(days=1)
    return result[::-1]


def bar(day, ticker, close=100, **changes):
    row = dict(
        trade_date=day,
        ticker=ticker,
        open=close,
        high=close + 1,
        low=close - 1,
        close=close,
        volume=1000,
        amount_wan=10000,
        factor=1,
        status="NORMAL",
    )
    return row | changes


def market(day, tickers=("000001", "000002"), n=2610):
    calendar = dates(day, n)
    bars = []
    for t in tickers:
        bars.extend(bar(d, t) for d in calendar[:-1])
        bars.append(bar(day, t, 102 if t == "000001" else 90))
    return dict(
        validate=True,
        universe=list(tickers),
        bars=bars,
        index_daily=[
            dict(trade_date=d, ticker="000300.SH", open=100, close=100)
            for d in calendar
        ],
        breadth=dict(
            turnover_billion=950, avg20=1000, seal_rate=0.65, limit_up=20, limit_down=10
        ),
        macro_series=[dict(trade_date=day, ticker="PMI", value=50)],
        futures_daily=[dict(trade_date=day, ticker="CU", open=100, close=101)],
    )


def risk():
    return dict(st="NORMAL", trading="NORMAL", forecast="当期预告无变化", unlocks=[])


def check_demo_root():
    if not os.getenv("LONEWOLF_DATA_DIR"):
        raise ValueError("演示需要显式指定独立数据目录")
    root = safe_path(Path(os.environ["LONEWOLF_DATA_DIR"]))
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError("演示仅接受全新空目录")
    try:
        Settings.environment()
    except ValueError:
        raise ValueError("请启用离线模拟并核对演示配置") from None


def demo():
    from backend.pipeline import execute

    check_demo_root()
    now = datetime.fromisoformat(DAY + "T17:30:00+08:00")
    topics = [
        dict(
            topic_id=str(i) + t,
            text=f"{team} {name}（{t}） 模拟项目甲中标",
            create_time=now.isoformat(),
        )
        for t, name in [("000001", "平安银行"), ("000002", "万科A")]
        for i, team in enumerate(["东吴电新", "浙商新兴产业"])
    ]
    topics.append(
        dict(
            topic_id="floor", text="", create_time=(now - timedelta(days=5)).isoformat()
        )
    )
    ports = Ports(
        page=lambda *_: dict(topics=topics),
        market=lambda day: dict(code=0, data=market(day)),
        risk_page=lambda start, end, i: {f"{i:06}": risk()},
    )
    return execute(now=now, ports=ports, settings=Settings(zsxq=True), technical=True)


SOURCE = "模拟证券::合成团队"
OTHER = "样例证券::乙团队"


def add_sample(s, cfg, i, j, source):
    """Freeze one opportunity. Repeated j values represent reposts."""
    text = f"合成事件{j} · 模拟项目中标"
    day = date(2022, 1, 1) + timedelta(days=i * 4)
    run = Run(
        run_date=str(day),
        cutoff=f"{day}T18:00:00+08:00",
        session_type="close",
        report_version=1,
        rules_version=cfg["version"],
        coverage_json=dump(
            dict(inputs=1, display=dict(mode="demo", zsxq=False, market=False))
        ),
        brief=f"{day} 合成盘后复盘 · 订单事件 {j + 1}",
    )
    s.add(run)
    s.flush()
    broker, team = source.split("::")
    topic = Topic(
        topic_id=str(i),
        content_version=1,
        group_id="synthetic",
        source_channel="mock",
        create_time=run.cutoff,
        first_seen_at=run.cutoff,
        raw_text=text,
        clean_text="合成",
        content_hash=str(i),
        hashtags_json="[]",
        credibility_tag="NORMAL",
        broker_org=broker,
        analyst_team=team,
        enrichment_status="DONE",
        raw_payload_json=dump(dict(text=text)),
    )
    s.add(topic)
    ticker = f"{j + 1:06d}"
    ref = dict(
        topic_id=str(i),
        source=source,
        tag="NORMAL",
        published_at=run.cutoff,
        text=f"合成事件{j}",
    )
    e = Event(
        run_id=run.run_id,
        rules_version=cfg["version"],
        created_at=run.cutoff,
        cluster_key=f"模拟{j if i % 2 else i}",
        event_direction="POSITIVE",
        category="major_order",
        tickers_json=dump([ticker]),
        fact_summary=text,
        verification_level="VERIFIED_FILING",
        independent_source_count=1,
        source_count=1,
        source_keys_json=dump([source]),
        topic_ids_json=dump([str(i)]),
        announcement_ids_json=dump([f"filing{j}"]),
        evidence_refs_json=dump([ref]),
        signal_score=90,
        status="RESEARCHED",
        counterarguments_json=dump(["模拟订单可能延迟交付"]),
    )
    s.add(e)
    s.flush()
    if i == 4:
        s.add(
            Feedback(
                run_id=run.run_id,
                item=e.event_id,
                action="noise",
                recorded_at=run.cutoff,
            )
        )
    # Replaying a tighter MA20 bias threshold removes two bands of
    # losing picks, including in both validation intervals.
    close = 114 if j % 3 == 1 else 113 if j % 3 == 2 else 101
    f = dict(
        close=close,
        open=close,
        ma20="100",
        ma5="101",
        gain_anchor=100,
        prev_close=close,
        atr14="2",
        volume=1,
        prev_vol_ma20="1",
    )
    item = dict(
        event_id=e.event_id,
        ticker=ticker,
        verification_level=e.verification_level,
        signal_score=90,
        features=f,
        bars=[],
    )
    s.add(
        Snapshot(
            run_id=run.run_id,
            inputs=dump(
                dict(
                    candidates=[item],
                    breadth=dict(regime="OFFENSE"),
                    day=str(day),
                    rules_version=cfg["version"],
                )
            ),
        )
    )
    observations, windows = [], []
    for arm in "AB":
        observations.append(
            Observation(
                run_id=run.run_id,
                event_id=e.event_id,
                arm=arm,
                ticker=ticker,
                day=str(day),
                pool="PICK",
                rank=1,
                reasons="[]",
                state="INSUFFICIENT_HISTORY",
                signal_score=90,
                ma888_bonus=0,
                total_score=90,
                atr_stop=90,
                signal_close=close,
                execution="OPEN",
                terms=dump(
                    cfg["ledger"]
                    | dict(
                        benchmark="000300.SH",
                        published_at=run.cutoff,
                        open_time="09:30",
                    )
                ),
            )
        )
        for h in [10, 20]:
            metrics = dump(
                dict(
                    excess=-0.08 if close > 110 else 0.06,
                    mae=-0.06,
                    settled_on=str(day + timedelta(days=h + 4)),
                )
            )
            windows.append(
                Settlement(
                    run_id=run.run_id,
                    event_id=e.event_id,
                    arm=arm,
                    horizon=h,
                    as_of=str(day + timedelta(days=h + 4)),
                    status="OPEN",
                    close_metrics=metrics,
                    open_metrics=metrics,
                )
            )
    s.add_all(observations + windows)
    return topic, e, observations, windows


def m3_demo():
    check_demo_root()
    cfg = rules()
    with Session(Data().engine) as s:
        for i in range(30):
            add_sample(s, cfg, i, i, SOURCE if i < 15 else OTHER)
        s.commit()
