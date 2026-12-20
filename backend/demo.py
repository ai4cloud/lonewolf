"""Deterministic synthetic prices, signed posts and paginated risks."""

import os
from datetime import date, datetime, timedelta
from pathlib import Path

from backend.adapters.ports import Ports, Settings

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


def demo():
    from backend.pipeline import execute

    if not os.getenv("LONEWOLF_DATA_DIR"):
        raise ValueError("演示需要显式指定独立数据目录")
    root = Path(os.environ["LONEWOLF_DATA_DIR"])
    if root.exists() and any(root.iterdir()):
        raise ValueError("演示仅接受全新空目录")
    now = datetime.fromisoformat(DAY + "T17:30:00+08:00")
    topics = [
        dict(
            topic_id=str(i) + t,
            text=f"{team} {t} 模拟项目甲中标",
            create_time=now.isoformat(),
        )
        for t in ["000001", "000002"]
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
