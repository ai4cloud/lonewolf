import pytest

from backend.demo import bar
from backend.pipeline.technical import features, gate, rank, shape
from backend.store import rules

CFG = rules()
RULE = CFG["technical_gate"]


def series(closes, **last):
    bars = [bar(str(i), "000001", c) for i, c in enumerate(closes)]
    bars[-1].update(last)
    return bars


def check(bars, regime="OFFENSE", arm="A"):
    return gate(
        dict(features=features(bars, RULE), bars=bars, signal_score=80),
        regime,
        RULE,
        arm,
    )


@pytest.mark.parametrize(
    "regime,cap", [("OFFENSE", 25), ("NEUTRAL", 18), ("DEFENSE", 12)]
)
def test_m1b05_gain(regime, cap):
    base = [110] * 20
    base[-10] = 100
    assert not check(series(base + [100 + cap]), regime)["reasons"]
    assert (
        "10日涨幅过高" in check(series(base + [100 + cap + 0.0001]), regime)["reasons"]
    )


def test_m1b05_dump_and_bias():
    bars = series([100] * 20 + [99], open=104, high=105, volume=1500)
    assert features(bars, RULE)["prev_vol_ma20"] == "1000"
    assert "高开派发" in check(bars)["reasons"]
    for change in [
        dict(open=103.9999),
        dict(volume=1499),
        dict(close=100),
        dict(close=104),
    ]:
        assert "高开派发" not in check(bars[:-1] + [bars[-1] | change])["reasons"]
    assert not check(series([100, 85] + [100] * 18 + [115]))["reasons"]
    assert (
        "MA20乖离过高" in check(series([100, 85] + [100] * 18 + [115.001]))["reasons"]
    )


@pytest.mark.parametrize(
    "n,state", [(887, "INSUFFICIENT_HISTORY"), (888, "MA888_ON_LINE_NEUTRAL")]
)
def test_m1b06_history(n, state):
    result = check(series([100] * n))
    assert result["state"] == state and result["ma888_bonus"] == 0
    assert "未站稳MA20" in check(series([100] * (n - 1) + [99]))["reasons"]
    equal = check(series([90] + [100] * 882 + [110, 100, 100, 100, 100], volume=2000))
    assert (
        equal["state"] == "MA888_ON_LINE_NEUTRAL" and "未站稳MA20" in equal["reasons"]
    )


@pytest.mark.parametrize("days,price,bonus", [(10, 95, 4), (11, 95, 0), (10, 94.99, 0)])
def test_m1b06_depth(days, price, bonus):
    prices = [100] * 910
    prices[-days:] = [price] * days
    prices[-days - 1] = 101
    prices[-888] = round(99 + days * (100 - price), 4)
    result = check(series(prices))
    assert result["ma888"] == 100 and result["ma888_bonus"] == bonus
    assert ("REJECT_BELOW_MA888" in result["reasons"]) == (bonus == 0)
    assert result["state"] == (
        "MA888_SHALLOW_BREAK" if bonus else "MA888_PROLONGED_OR_DEEP_BELOW"
    )


def test_m1b06_approach():
    for c, first, bonus in [(105.20, 94.80, 10), (105.264, 94.736, 0)]:
        result = check(series([first] + [100] * 886 + [c]))
        assert result["ma888"] == 100 and result["ma888_bonus"] == bonus


def test_m1b07_reclaim():
    yesterday = series([100] * 888 + [90])
    before = check(yesterday)
    assert "REJECT_BELOW_MA888" in before["reasons"]
    result = check(yesterday + series([101], open=94, low=93))
    assert result["state"] == "MA888_INSTANT_BOUNCE" and result["ma888_bonus"] == 22
    assert check(yesterday) == before
    for days in (2, 20):
        assert (
            check(series([100] * 888 + [90] * days + [101], low=89))["ma888_bonus"]
            != 22
        )
    assert check(yesterday + series([101], open=102))["ma888_bonus"] != 22


def test_m1b07_touch_bypass_dump_gain():
    previous = [100] * 888 + [108] * 18 + [101]
    bars = series(previous + [102], open=101, low=100)
    result = check(bars)
    assert result["ma888_bonus"] == 22 and not result["reasons"]
    assert "未站稳MA20" in check(bars, arm="B")["reasons"]
    assert check(series(previous + [102], open=103, low=100))["ma888_bonus"] == 22
    assert check(series(previous + [102], low=101.3))["ma888_bonus"] != 22
    previous[-4] = 99
    assert check(series(previous + [102], low=100))["ma888_bonus"] != 22
    previous[-4] = 108
    previous[-10] = 80
    dump = check(series(previous + [102], open=105.04, high=106, low=95, volume=1500))
    assert dump["ma888_bonus"] == 22 and dump["reasons"] == ["10日涨幅过高", "高开派发"]


@pytest.mark.parametrize("n,bonus", [(977, 0), (978, 18)])
def test_m1b08_base(n, bonus):
    bars = series([100] * (n - 1) + [106], volume=1300)
    result = check(bars)
    assert result["ma888_bonus"] == bonus
    assert result["structural_stop"] == pytest.approx(result["ma888"] * 0.95)
    assert result["atr_stop"] == pytest.approx(106 - 2 * (13 * 2 + 7) / 14)
    assert check(series([100] * (n - 1) + [106], volume=1299))["ma888_bonus"] == 0
    if n == 978:
        assert check(bars + series([107], volume=2000))["ma888_bonus"] == 0
        assert check(bars + series([106] * 5 + [107], volume=2000))["ma888_bonus"] == 18


def test_m1b08_band_cross_and_exemption():
    for inside, bonus in [(58, 10), (59, 18)]:
        prices = [100] * 887 + [130] * (90 - inside) + [100] * inside + [106]
        assert check(series(prices, volume=1300))["ma888_bonus"] == bonus
    bars = series([100] * 958 + [110] * 17 + [98, 98, 102], volume=1300)
    assert check(bars)["ma888_bonus"] == 18 and not check(bars)["reasons"]
    assert check(bars, arm="B")["reasons"] == ["未站稳MA20"]
    bars[-11]["close"] = 70
    assert "10日涨幅过高" in check(bars)["reasons"]
    bars[-1].update(open=106, high=107, volume=1500)
    assert "高开派发" in check(bars)["reasons"]
    assert (
        shape(series([100] * 977 + [100], volume=2000), RULE)[0]
        == "MA888_ON_LINE_NEUTRAL"
    )


def test_m1b09_ties():
    def candidate(t, score, official, price):
        bars = series([100] * 900 + [price])
        return dict(
            ticker=t,
            signal_score=score,
            verification_level="VERIFIED_FILING" if official else "CROSS_VERIFIED",
            event_id=t,
            bars=bars,
            features=features(bars, RULE),
        )

    rows = [
        candidate("3", 90, False, 100),
        candidate("2", 80, True, 103),
        candidate("1", 80, True, 103),
        candidate("4", 90, True, 100),
    ]
    assert [r["ticker"] for r in rank(rows, "OFFENSE", CFG, "A")] == list("4123")
    assert [r["ticker"] for r in rank(rows, "OFFENSE", CFG, "B")] == list("4312")
