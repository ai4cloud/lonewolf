import json
from datetime import datetime, timedelta
from unittest.mock import Mock, call

import pytest
from conftest import page, rows

from backend.adapters.market import fetch, read_market, reject, risk_batch, thermometer
from backend.adapters.ports import Ports, Settings
from backend.demo import DAY, bar, market, risk
from backend.pipeline import execute
from backend.pipeline.report import DISCLAIMER
from backend.pipeline.technical import shape
from backend.store import Event, Observation, Snapshot, SourceDay, rules

CLOCK = datetime.fromisoformat(DAY + "T17:30:00+08:00")
CFG = rules()
URL = "https://synthetic.invalid/?sig=test-only"


def inputs(raw):
    posts = [
        dict(
            topic_id=t + str(i),
            create_time=CLOCK.isoformat(),
            text=f"{org} {t} 项目甲中标 ",
        )
        for t in raw["universe"]
        for i, org in enumerate(["东吴电新", "浙商新兴产业"])
    ]
    return Ports(
        market=Mock(return_value={"code": 0, "data": raw, "url": URL}),
        page=Mock(
            return_value=page(
                *posts,
                dict(
                    topic_id="old", create_time=(CLOCK - timedelta(days=4)).isoformat()
                ),
            )
        ),
        risk_page=Mock(
            side_effect=lambda start, end, i: (
                {t: risk() for t in raw["universe"]} if i == 1 else {}
            )
        ),
        sleep=Mock(),
    )


def close(ports, **kwargs):
    return execute(
        now=CLOCK, ports=ports, settings=Settings(zsxq=True), technical=True, **kwargs
    )


@pytest.mark.parametrize(
    "failure,reason",
    [
        ("validate", "validate"),
        ("old", "最新交易日"),
        ("coverage", "覆盖不足"),
        ("breadth", "核心字段"),
    ],
)
def test_m1b01_not_ready(data, failure, reason):
    raw = market(DAY, n=25)
    if failure == "validate":
        raw["validate"] = False
    elif failure == "old":
        raw["bars"] = [x for x in raw["bars"] if x["trade_date"] < DAY]
    elif failure == "coverage":
        raw["bars"].pop()
    else:
        raw["breadth"]["limit_down"] = None
    run = close(inputs(raw))
    assert (
        reason in run.brief
        and "暂停技术精选和结算" in run.brief
        and "今日精选 0 只" in run.brief
    )
    assert "项目甲中标" in run.html and len(rows(Event)) == 2
    assert "事件摘要（未做技术筛选）" in run.brief and "项目甲中标" in run.brief
    assert (
        not rows(Observation)
        and not rows(Snapshot)
        and not data.path("market.duckdb").exists()
    )


def test_m1b01_views(data):
    raw = market(DAY, ("000001",), n=2620)
    raw["bars"][-2]["status"] = "SUSPENDED"
    raw["bars"][-1]["factor"] = 2
    close(inputs(raw))
    db = read_market(data)
    assert data.path("market.duckdb").is_file()
    assert db["v_symbol"] == [dict(ticker="000001", exchange_code="SZ")]
    assert db["v_daily"][0]["trade_date"] > "2016-12-18" and len(db["v_daily"]) > 2500
    assert len(db["v_daily_qfq"]) == len(db["v_daily"]) - 1
    assert db["v_daily_qfq"][0]["close"] == 50 and db["v_daily"][0]["close"] == 100
    assert db["wb_market_breadth_daily"][0]["regime"] == "OFFENSE"
    assert all(db[k] for k in ("wb_index_daily", "wb_macro_series", "wb_futures_daily"))


def test_m1b02_limits(caplog):
    raw = market(DAY, n=25)
    ports = inputs(raw)
    ports.market.side_effect = [dict(code=4001, reason="rate_limited", url=URL)] * 2 + [
        dict(code=0, data=raw)
    ]
    assert fetch(ports, DAY, CFG["market"], False) == (raw, False, "主源")
    assert ports.sleep.call_args_list == [call(1), call(2)]
    ports.market = Mock(return_value=dict(code=4001, reason="daily_limited", url=URL))
    ports.backup = Mock(return_value=raw)
    run = close(ports)
    assert (
        "备源" in run.brief
        and URL not in caplog.text + run.brief + run.html
        and "test-only" not in run.html
    )
    close(ports, report_version=2)
    assert (
        ports.market.call_count == 1
        and ports.backup.call_count == 2
        and rows(SourceDay)[0].daily_limited
    )
    assert ports.risk_page.call_count == 4


def test_m1b02_private_rejected(caplog):
    ports = inputs(market(DAY, n=25))
    ports.page.return_value["topics"][0]["text"] += URL
    ports.market.return_value = dict(code=2004, url=URL)
    ports.backup = Mock()
    run = close(ports)
    assert "拒绝 2004" in run.brief and not ports.backup.called
    assert "test-only" not in caplog.text + run.brief + run.html


@pytest.mark.parametrize(
    "field,value",
    [
        ("st", None),
        ("st", True),
        ("trading", "UNKNOWN"),
        ("forecast", ""),
        ("unlocks", None),
        ("unlocks", [dict(day="2027-01-18", pct=1)]),
        ("unlocks", [dict(day="2027-01-17", pct=-1)]),
        ("unlocks", [dict(day="bad", pct=5)]),
    ],
)
def test_m1b03_unknown(field, value):
    ports = Ports(
        risk_page=lambda s, e, i: {"000001": risk() | {field: value}} if i == 1 else {}
    )
    cache = risk_batch(ports, DAY, CFG)
    assert reject(cache["000001"], [bar(DAY, "000001")] * 20, "NORMAL", CFG) == [
        "UNKNOWN_PENDING"
    ]


def test_m1b03_batch_and_thresholds():
    raw = market(DAY, tuple(f"{i:06}" for i in range(1, 9)), n=25)
    for b in raw["bars"]:
        if b["ticker"] == "000006":
            b["amount_wan"] = 9999.999
    ports = inputs(raw)
    unlocks = [dict(day="2026-12-19", pct=2), dict(day="2027-01-17", pct=3)]
    changes = [
        dict(unlocks=unlocks, trading="RESUMED"),
        dict(st="ST"),
        dict(st="*ST"),
        dict(trading="SUSPENDED"),
        dict(unlocks=[*unlocks, dict(day="2027-01-16", pct=0.0001)]),
        {},
        dict(forecast=None),
    ]
    ports.risk_page.side_effect = lambda start, end, i: {
        f"{j:06}": risk() | delta
        for j, delta in enumerate(changes, 1)
        if (j - 1) % 4 + 1 == i
    }
    run = close(ports)
    assert ports.risk_page.call_args_list == [
        call(DAY, "2027-01-17", i) for i in range(1, 5)
    ]
    assert ports.sleep.call_args_list == [call(1.2)] * 3
    assert json.loads(rows(SourceDay)[0].risks)["000001"]["unlocks"] == unlocks
    assert len(rows(Event)) == 8 and {o.ticker for o in rows(Observation)} == {"000001"}
    assert all(
        x in run.html
        for x in ["ST", "*ST", "停牌", "30日解禁超限", "均额不足", "UNKNOWN_PENDING"]
    )


@pytest.mark.parametrize(
    "index,changes,expected",
    [
        (100, {}, "OFFENSE"),
        (100, dict(limit_up=8), "DEFENSE"),
        (99, dict(seal_rate=0.5), "DEFENSE"),
        (99, dict(seal_rate=0.50001), "NEUTRAL"),
        (100, dict(turnover_billion=650), "NEUTRAL"),
        (100, dict(turnover_billion=949.999), "NEUTRAL"),
        (100, dict(limit_up=19), "NEUTRAL"),
        (100, dict(seal_rate=0.649999), "NEUTRAL"),
        (100, dict(turnover_billion=900, avg20=900), "OFFENSE"),
    ],
)
def test_m1b04_regime(index, changes, expected):
    raw = market(DAY, n=20)
    raw["index_daily"][-1]["close"] = index
    result = thermometer(
        DAY, raw["index_daily"], raw["breadth"] | changes, CFG["regime"]
    )
    assert result["regime"] == expected


@pytest.mark.parametrize(
    "amount,display,low,regime",
    [
        (650, "6500", True, "NEUTRAL"),
        (650.001, "6500.01", False, "NEUTRAL"),
        (900, "9000", False, "OFFENSE"),
    ],
)
def test_m1b04_turnover_units(data, amount, display, low, regime):
    raw = market(DAY, n=25)
    raw["breadth"].update(turnover_billion=amount, avg20=900)
    run = close(inputs(raw))
    stored = read_market(data, [])["wb_market_breadth_daily"][0]
    assert stored["turnover_billion"] == amount
    assert stored["turnover_ratio"] == amount / 900
    assert stored["low_turnover"] is low
    assert stored["regime"] == regime
    assert json.loads(rows(Snapshot)[0].inputs)["breadth"] == stored
    for report in (run.brief, run.html):
        assert f"全A成交 {display} 亿元" in report
        assert ("低成交提示" in report) is low


def test_m1b09_freeze_and_rank(data):
    raw = market(DAY, tuple(f"{i:06}" for i in range(1, 9)), n=990)
    for b in raw["bars"]:
        if b["trade_date"] == DAY:
            ticker = b["ticker"]
            price = {"000006": 104, "000007": 89, "000008": 88}.get(ticker, 100)
            b.update(bar(DAY, ticker, price))
    raw["macro_series"][0]["value"] = -500
    raw["breadth"]["limit_up"] = 8
    run = close(inputs(raw))
    snapshot = rows(Snapshot)[0].inputs
    frozen = json.loads(snapshot)
    assert (
        frozen["rules_version"] == run.rules_version and len(frozen["candidates"]) == 8
    )
    assert all(
        x["risk"]
        and x["evidence"]
        and x["features"]["count"] == 990
        and "state" not in x
        for x in frozen["candidates"]
    )
    obs = rows(Observation)
    assert len(obs) == 16 and all(
        o.total_score == o.signal_score + o.ma888_bonus for o in obs
    )
    assert all(
        not x.ma888_bonus and x.state == "DISABLED" and x.structural_stop is None
        for x in obs
        if x.arm == "B"
    )
    a, b = [
        {o.ticker for o in obs if o.arm == arm and o.pool == "PICK"} for arm in "AB"
    ]
    assert a - b == {"000006"} and b - a == {"000005"}
    assert {o.ticker for o in obs if o.pool == "EDGE" and o.arm == "A"} == {"000005"}
    assert "今日精选 5 只" in run.brief and run.brief.count("REJECT_BELOW_MA888") == 2
    assert DAY + " 000007" in run.brief and all(
        x in run.html
        for x in [
            "MA888_APPROACHING",
            "结构止损",
            "常规止损",
            "DEFENSE",
            "-500",
            DISCLAIMER,
        ]
    )
    assert read_market(data, [])["wb_market_breadth_daily"][0]["regime"] == "DEFENSE"
    assert run.brief.endswith(DISCLAIMER) and rows(Snapshot)[0].inputs == snapshot


def test_m1b09_zero_and_risk_before_bounce():
    raw = market(DAY, n=900)
    raw["bars"][898].update(close=90, low=89)
    raw["bars"][899]["open"] = 101
    assert shape(raw["bars"][:900], CFG["technical_gate"])[0] == "MA888_INSTANT_BOUNCE"
    ports = inputs(raw)
    ports.risk_page.side_effect = lambda s, e, i: (
        {"000001": risk() | dict(st="*ST")} if i == 1 else {}
    )
    run = close(ports)
    assert "今日精选 0 只" in run.brief and "排雷" in run.brief
    assert "UNKNOWN_PENDING" in run.html and "*ST" in run.html and not rows(Observation)


def test_m1b03_amount_missing():
    raw = market(DAY, n=25)
    raw["bars"][-1].pop("amount_wan")
    run = close(inputs(raw))
    assert "000002 排雷 · UNKNOWN_PENDING" in run.brief
    assert {x.ticker for x in rows(Observation)} == {"000001"}


def test_m1b07_ab_bypass_live():
    raw = market(DAY, ("000001", "000002"), n=920)
    for i, b in enumerate(raw["bars"]):
        if i < 920:
            price = (
                108 if 900 <= i <= 917 else 90 if i == 918 else 102 if i == 919 else 100
            )
        else:
            price = 90 if i >= 1820 else 100
        b.update(bar(b["trade_date"], b["ticker"], price))
    # The default bar opens at its close. A doji cannot reclaim the line.
    assert shape(raw["bars"][:920], CFG["technical_gate"])[0] == "MA888_APPROACHING"
    raw["bars"][919]["open"] = 101
    run = close(inputs(raw))
    picked = {(x.arm, x.ticker) for x in rows(Observation) if x.pool == "PICK"}
    assert picked == {("A", "000001"), ("B", "000002")}
    assert "MA888_INSTANT_BOUNCE" in run.html and "REJECT_BELOW_MA888" in run.brief
