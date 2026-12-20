"""Independent-review reproductions for market breadth and MA888."""

import json
import subprocess
from datetime import timedelta
from unittest.mock import patch

import pytest
from conftest import rows
from test_market import CFG, CLOCK, close, inputs
from test_technical import check, series

from backend.adapters.market import Gap, normalize, read_market, thermometer
from backend.adapters.ports import Settings
from backend.demo import DAY, market
from backend.pipeline import execute
from backend.store import Observation, Settlement, Snapshot


@pytest.mark.parametrize(
    "up,index,seal,expected,label",
    [
        (50, 100, 0.65, "OFFENSE", "50/0（无跌停）"),
        (0, 100, 0.65, "NEUTRAL", "0/0"),
        (0, 99, 0.50, "DEFENSE", "0/0"),
        (50, 99, 0.50, "DEFENSE", "50/0（无跌停）"),
    ],
)
def test_m1b04_zero_down(data, up, index, seal, expected, label):
    raw = market(DAY, n=25)
    raw["breadth"].update(limit_up=up, limit_down=0, seal_rate=seal)
    raw["index_daily"][-1]["close"] = index
    run = close(inputs(raw))
    assert json.loads(run.coverage_json)["market_ready"]
    stored = read_market(data, [])["wb_market_breadth_daily"][0]
    assert stored["regime"] == expected and stored["limit_ratio"] is None
    assert (stored["limit_up"], stored["limit_down"]) == (up, 0)
    assert json.loads(rows(Snapshot)[0].inputs)["breadth"] == stored
    assert "Infinity" not in rows(Snapshot)[0].inputs
    for output in (run.html, run.brief):
        assert f"涨跌停比 {label} ·" in output and "Infinity" not in output
        assert "今日精选 1 只" in output and "暂停技术精选" not in output


def test_m1b04_zero_down_settles_existing_book(data):
    first = close(inputs(market(DAY, n=25)))
    old = rows(Observation)
    assert len(old) == 4 and not rows(Settlement)
    now = CLOCK + timedelta(days=3)
    day = now.date().isoformat()
    raw = market(day, n=26)
    raw["breadth"].update(limit_up=50, limit_down=0)
    ports = inputs(raw)
    for post in ports.page.return_value["topics"][:-1]:
        post.update(
            topic_id="new" + post["topic_id"],
            create_time=now.isoformat(),
            text=post["text"].replace("项目甲", "项目乙"),
        )
    run = execute(now=now, ports=ports, settings=Settings(zsxq=True), technical=True)
    assert "OFFENSE" in run.brief and "今日精选 1 只" in run.brief
    assert read_market(data, [])["wb_market_breadth_daily"][-1]["trade_date"] == day
    assert any(
        o.run_id == run.run_id and o.arm == "A" and o.pool == "PICK"
        for o in rows(Observation)
    )
    settled = rows(Settlement)
    assert len(settled) == 4 and all(
        s.run_id == first.run_id
        and s.horizon == 1
        and s.as_of == day
        and json.loads(s.open_metrics)
        for s in settled
    )


@pytest.mark.parametrize("field", ["limit_up", "limit_down"])
@pytest.mark.parametrize(
    "bad", [None, False, True, -1, 0.0, 1.5, float("nan"), float("inf")]
)
def test_m1b04_invalid_counts(field, bad):
    raw = market(DAY, n=20)
    with pytest.raises(Gap):
        thermometer(
            DAY, raw["index_daily"], raw["breadth"] | {field: bad}, CFG["regime"]
        )


@pytest.mark.parametrize(
    "field,bad",
    [
        ("limit_down", None),
        ("limit_up", -1),
        ("limit_down", -1),
        ("limit_up", False),
        ("avg20", 0),
        ("turnover_billion", -1),
        ("avg20", True),
        ("turnover_billion", float("inf")),
    ],
)
def test_m1b04_invalid_publication(data, field, bad):
    raw = market(DAY, n=25)
    raw["breadth"][field] = bad
    run = close(inputs(raw))
    assert "暂停技术精选和结算" in run.brief and "今日精选 0 只" in run.brief
    assert (
        not rows(Snapshot)
        and not rows(Observation)
        and not data.path("market.duckdb").exists()
    )


@pytest.mark.parametrize(
    "table,field",
    [
        ("index_daily", "close"),
        ("index_daily", "open"),
        ("macro_series", "value"),
        ("futures_daily", "open"),
        ("futures_daily", "close"),
    ],
)
def test_m1b04_bool_series(table, field):
    raw = market(DAY, n=20)
    raw[table][-1][field] = True
    with pytest.raises(Gap):
        normalize(raw, DAY, CFG)


@pytest.mark.parametrize(
    "amount,avg,expected",
    [(972.9235, 1024.13, "OFFENSE"), (950.0189999999999, 1000.02, "NEUTRAL")],
)
def test_m1b04_decimal_ratio(amount, avg, expected):
    raw = market(DAY, n=20)
    raw["breadth"].update(turnover_billion=amount, avg20=avg)
    assert (
        thermometer(DAY, raw["index_daily"], raw["breadth"], CFG["regime"])["regime"]
        == expected
    )


def test_m1b04_ratio_overflow():
    raw = market(DAY, n=20)
    raw["breadth"].update(turnover_billion=1e308, avg20=1e-308)
    with pytest.raises(Gap):
        thermometer(DAY, raw["index_daily"], raw["breadth"], CFG["regime"])


def test_m1b04_decimal_index():
    raw = market(DAY, n=20)
    raw["index_daily"][0]["close"] = 100.00000000000001
    raw["breadth"]["seal_rate"] = 0.5
    assert (
        thermometer(DAY, raw["index_daily"], raw["breadth"], CFG["regime"])["regime"]
        == "DEFENSE"
    )


def test_m1b04_zero_up():
    raw = market(DAY, n=20)
    raw["breadth"].update(limit_up=0)
    result = thermometer(DAY, raw["index_daily"], raw["breadth"], CFG["regime"])
    assert result["limit_ratio"] == 0 and result["regime"] == "DEFENSE"


def test_m1b11_duck_data_root(data):
    with patch("backend.adapters.market.subprocess.run", wraps=subprocess.run) as run:
        close(inputs(market(DAY, n=25)))
        read_market(data, [])
    assert len(run.call_args_list) == 3
    assert all(
        c.kwargs["env"]["LONEWOLF_DATA_DIR"] == str(data.root)
        for c in run.call_args_list
    )


def verify(bars, bounce):
    a, b = check(bars), check(bars, arm="B")
    assert a["state"] == ("MA888_INSTANT_BOUNCE" if bounce else "MA888_APPROACHING")
    assert a["ma888_bonus"] == (22 if bounce else 10)
    assert b["ma888_bonus"] == 0 and b["state"] == "DISABLED"
    assert a["reasons"] == ([] if bounce else b["reasons"])


@pytest.mark.parametrize(
    "opening,close_price,high,low,bounce",
    [
        pytest.param(101, 101, 101, 101, False, id="flat"),
        pytest.param(101, 101, 109, 101, False, id="gravestone"),
        pytest.param(100.51, 100.50, 108, 100.48, False, id="shooting-star"),
        pytest.param(101, 101, 102, 100, False, id="equal-shadows"),
        pytest.param(102, 101, 103.1, 99, False, id="short-range-share"),
        pytest.param(102, 101, 103, 99, True, id="hammer-half-range"),
        pytest.param(101, 101, 101.5, 99, True, id="long-legged-doji"),
        pytest.param(100, 101, 109, 100, True, id="bullish-touch"),
    ],
)
def test_m1b07_shadows(opening, close_price, high, low, bounce):
    bars = series(
        [100] * 888 + [106] * 19 + [close_price], open=opening, low=low, high=high
    )
    verify(bars, bounce)
    assert "未站稳MA20" in check(bars, arm="B")["reasons"]


@pytest.mark.parametrize("opening,bounce", [(101, False), (100, True)])
def test_m1b07_reclaim_body(opening, bounce):
    bars = series([100] * 888 + [106] * 18 + [90, 101], open=opening, low=98, high=101)
    verify(bars, bounce)
    assert "未站稳MA20" in check(bars, arm="B")["reasons"]


@pytest.mark.parametrize(
    "closes,bounce",
    [
        pytest.param([100] * 888 + [100.5] * 20, False, id="sideways"),
        pytest.param(
            [100] * 5 + [94] + [100] * 881 + [101] * 6, False, id="prior-peak-equal"
        ),
        pytest.param([100] * 886 + [106] * 5 + [101], False, id="892-bars"),
        pytest.param([100] * 887 + [106] * 5 + [101], True, id="893-bars"),
        pytest.param(
            [180] * 5 + [100] * 882 + [100.2, 100.2, 100.16, 100.14, 106, 101],
            False,
            id="falling-ma",
        ),
        pytest.param([100] * 888 + [106] * 4 + [101], True, id="rising-ma"),
    ],
)
def test_m1b07_prior_lines(closes, bounce):
    bars = series(closes, open=100.25, low=100)
    verify(bars, bounce)
