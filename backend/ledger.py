"""Fixed market-calendar horizons, with a separate opening benchmark."""

import json
from collections import defaultdict
from decimal import Decimal

from sqlmodel import select

from backend.store import Observation, Settlement, dump


def metrics(entry, series, benchmark, terms):
    peak = entry
    drawdown = 0
    dual = False
    for b in series:
        peak = max(peak, b["close"])
        drawdown = max(drawdown, 1 - b["close"] / peak)
        dual |= Decimal(str(b["high"])) * 100 >= Decimal(str(entry)) * (
            100 + Decimal(str(terms["take_profit_pct"]))
        ) and Decimal(str(b["low"])) * 100 <= Decimal(str(entry)) * (
            100 - Decimal(str(terms["stop_loss_pct"]))
        )
    change = series[-1]["close"] / entry - 1
    return dict(
        entry=entry,
        change=change,
        excess=change - benchmark,
        mfe=max(0, max(x["high"] for x in series) / entry - 1),
        mae=min(0, min(x["low"] for x in series) / entry - 1),
        drawdown=drawdown,
        path="PATH_UNKNOWN" if dual else "OBSERVED",
    )


def settle(session, market, day, *, recorded_on):
    # All prices for each calculation come from one factor vintage. Never divide
    # a current adjusted exit by the frozen, pre-corporate-action signal price.
    indices = defaultdict(dict)
    for i in market["wb_index_daily"]:
        indices[i["ticker"]][i["trade_date"]] = i
    raw = {(x["ticker"], x["trade_date"]): x for x in market["v_daily"]}
    adjusted = {(x["ticker"], x["trade_date"]): x for x in market["v_daily_qfq"]}
    for obs in session.exec(select(Observation).where(Observation.day < day)):
        terms = json.loads(obs.terms)
        idx = indices[terms["benchmark"]]
        days = sorted(d for d in idx if obs.day < d <= day)
        t = obs.ticker
        if not days or obs.day not in idx or (t, obs.day) not in adjusted:
            continue
        first = raw.get((t, days[0]))
        if obs.execution == "WAITING" and first:
            if terms["published_at"] >= days[0] + "T" + terms["open_time"]:
                obs.execution = "MISSED_OPEN"
            elif first["status"] in ("SUSPENDED", "DELISTED", "LIMIT_UP"):
                obs.execution = first["status"]
            else:
                obs.next_open = first["open"]
                obs.execution = "OPEN"
        for h in terms["horizons"]:
            key = (obs.run_id, obs.arm, obs.event_id, h)
            if h > len(days) or session.get(Settlement, key):
                continue
            end = days[h - 1]
            period = [adjusted.get((t, d)) for d in days[:h]]
            status = obs.execution
            close_metrics = open_metrics = None
            missing = [
                raw.get((t, d), {}).get("status", "MISSING")
                for d, b in zip(days[:h], period, strict=True)
                if not b
            ]
            # Suspensions are gaps in the price path. Never impute an endpoint.
            if not period[-1] or any(state != "SUSPENDED" for state in missing):
                status = next(
                    (state for state in missing if state != "SUSPENDED"), "SUSPENDED"
                )
            else:
                period = [b for b in period if b]
                close_metrics = metrics(
                    adjusted[t, obs.day]["close"],
                    period,
                    idx[end]["close"] / idx[obs.day]["close"] - 1,
                    terms,
                )
                # A delayed batch can observe this endpoint much later than T+h.
                close_metrics["settled_on"] = recorded_on
                if obs.execution == "OPEN":
                    open_metrics = metrics(
                        period[0]["open"],
                        period,
                        idx[end]["close"] / idx[days[0]]["open"] - 1,
                        terms,
                    )
            session.add(
                Settlement(
                    run_id=obs.run_id,
                    arm=obs.arm,
                    event_id=obs.event_id,
                    horizon=h,
                    as_of=end,
                    status=status,
                    close_metrics=dump(close_metrics),
                    open_metrics=dump(open_metrics),
                )
            )
