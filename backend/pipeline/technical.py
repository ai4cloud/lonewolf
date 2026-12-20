"""Effective trading bars only. Use decimal comparisons before presentation rounding."""

from decimal import Decimal
from statistics import mean


def dec(value):
    return Decimal(str(value))


def pct(value):
    return dec(value) / 100


def features(bars, rule):
    n = rule["ma20_period"]
    atr = rule["atr_period"]
    gain = rule["gain_period"]
    if len(bars) <= max(n, atr, gain, rule["short_period"]):
        return None
    c = [dec(x["close"]) for x in bars]
    today = bars[-1]
    v = mean(dec(b["volume"]) for b in bars[-n - 1 : -1])
    ranges = [
        max(dec(b["high"]), c[i - 1]) - min(dec(b["low"]), c[i - 1])
        for i, b in enumerate(bars)
        if i >= len(bars) - atr
    ]
    return dict(
        close=today["close"],
        open=today["open"],
        volume=today["volume"],
        prev_close=bars[-2]["close"],
        gain_anchor=bars[-1 - gain]["close"],
        ma5=str(mean(c[-rule["short_period"] :])),
        ma20=str(mean(c[-n:])),
        prev_vol_ma20=str(v),
        atr14=str(mean(ranges)),
        count=len(bars),
    )


def shape(bars, rule):
    setup = rule["ma888_setup"]
    p = setup["period"]
    if len(bars) < p:
        return "INSUFFICIENT_HISTORY", None
    c = [dec(b["close"]) for b in bars]
    ma = [None] * (p - 1)
    total = sum(c[: p - 1])
    for i in range(p - 1, len(bars)):
        total += c[i]
        ma.append(total / p)
        total -= c[i - p + 1]
    line = ma[-1]
    last = c[-1]
    if last == line:
        return "MA888_ON_LINE_NEUTRAL", line
    below = 0
    for i in range(len(c) - 2, p - 2, -1):
        if c[i] >= ma[i]:
            break
        below += 1
    if last < line:
        if below + 1 > setup["shallow_break_max_days"] or last < line * (
            1 - pct(setup["shallow_break_max_below_pct"])
        ):
            return "MA888_PROLONGED_OR_DEEP_BELOW", line
        return "MA888_SHALLOW_BREAK", line
    today = bars[-1]
    opening = dec(today["open"])
    low = dec(today["low"])
    prior = setup["instant_bounce_prior_above_lookback"]
    high = dec(today["high"])
    lower = min(opening, last) - low
    upper = high - max(opening, last)
    bullish = last > opening
    stable = bullish or (
        lower > 0
        and lower >= (opening - last) * dec(setup["lower_shadow_body_ratio"])
        and lower > upper
        and lower >= (high - low) * dec(setup["lower_shadow_min_range_ratio"])
    )
    reclaim = (
        below == setup["instant_bounce_max_below_days"]
        and len(c) >= p + below + 1
        and bullish
    )
    touch_line = line * (1 + pct(setup["instant_bounce_touch_tol_pct"]))
    touch = (
        len(c) >= p + prior
        and all(c[j] >= ma[j] for j in range(-prior - 1, -1))
        and max(c[-prior - 1 : -1]) > touch_line
        and low <= touch_line
        and stable
    )
    if reclaim or touch:
        return "MA888_INSTANT_BOUNCE", line
    window = setup["base_lookback_days"]
    band = pct(setup["base_band_pct"])
    n = rule["ma20_period"]
    # Replay actual prior breaks, never include today's volume or close in the base.
    cooldown = setup["breakout_reset_cooldown_days"]
    previous = None
    for i in range(p - 1 + window, len(c)):
        if previous is not None and i - previous <= cooldown:
            continue
        if c[i] <= ma[i] or not (c[i - 1] <= ma[i - 1] or c[i] > max(c[i - n : i])):
            continue
        if bars[i]["volume"] * n < dec(setup["breakout_vol_ratio_min"]) * sum(
            b["volume"] for b in bars[i - n : i]
        ):
            continue
        inside = sum(abs(c[j] - ma[j]) <= ma[j] * band for j in range(i - window, i))
        if inside >= window * dec(setup["base_min_in_band_ratio"]):
            previous = i
    if previous == len(c) - 1:
        return "MA888_BASE_BREAKOUT", line
    if last * (1 - pct(setup["approaching_drop_pct_max"])) <= line:
        return "MA888_APPROACHING", line
    return "MA888_ABOVE_NORMAL", line


def gate(item, regime, rule, arm):
    f = item["features"]
    setup = rule["ma888_setup"]
    state, line = (
        shape(item["bars"], rule)
        if arm == "A" and setup["enabled"]
        else ("DISABLED", None)
    )
    bonus = setup["score_bonus"].get(state.removeprefix("MA888_").lower(), 0)
    bypass = state in ("MA888_INSTANT_BOUNCE", "MA888_BASE_BREAKOUT")
    reasons = []
    close = dec(f["close"])
    opening = dec(f["open"])
    if state == "MA888_PROLONGED_OR_DEEP_BELOW" and setup["reject_prolonged_below"]:
        reasons.append("REJECT_BELOW_MA888")
    if rule["require_above_ma20_or_support"] and close < dec(f["ma20"]) and not bypass:
        reasons.append("未站稳MA20")
    if close > dec(f["gain_anchor"]) * (
        1 + pct(rule["max_pre_event_gain_10d_pct"][regime.lower()])
    ):
        reasons.append("10日涨幅过高")
    if close > dec(f["ma20"]) * (1 + pct(rule["max_bias_ma20_pct"])):
        reasons.append("MA20乖离过高")
    if (
        rule["reject_high_open_dump"]
        and opening
        >= dec(f["prev_close"]) * (1 + pct(rule["high_open_dump_min_gap_pct"]))
        and close < min(opening, dec(f["ma5"]))
        and f["volume"]
        >= dec(rule["high_open_dump_vol_ratio"]) * dec(f["prev_vol_ma20"])
    ):
        reasons.append("高开派发")
    return dict(
        state=state,
        reasons=reasons,
        ma888_bonus=bonus,
        total_score=item["signal_score"] + bonus,
        atr_stop=float(close - dec(rule["stop_loss_atr_multiplier"]) * dec(f["atr14"])),
        structural_stop=float(line * (1 - pct(setup["structural_stop_below_pct"])))
        if line
        else None,
        ma888=float(line) if line else None,
    )


def rank(items, regime, config, arm):
    results = [
        item | gate(item, regime, config["technical_gate"], arm) for item in items
    ]
    results.sort(
        key=lambda x: (
            -x["total_score"],
            x["verification_level"] != "VERIFIED_FILING",
            -x["signal_score"],
            x["ticker"],
            x["event_id"],
        )
    )
    passed = set()
    k = min(5, config["event_filter"]["brief_top_picks_max"])
    for row in results:
        row["rank"] = None
        row["pool"] = "BLOCKED"
        if not row["reasons"]:
            ticker = row["ticker"]
            if ticker in passed:
                row["pool"] = "DUPLICATE"
                continue
            passed.add(ticker)
            row["rank"] = len(passed)
            row["pool"] = "PICK" if len(passed) <= k else "EDGE"
    return results
