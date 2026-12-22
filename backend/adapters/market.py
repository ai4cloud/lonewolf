"""Daily dump and date-range risk ports. Validate normalized input before publication."""

import fcntl
import json
import math
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import Field, field_validator, model_validator

from backend.adapters.model import Strict
from backend.store import dump


class Gap(Exception):
    pass


class DumpInvalid(Gap):
    pass


class Bar(Strict):
    ticker: str = Field(pattern=r"^[0-9]{6}$")
    trade_date: str
    open: float
    high: float
    low: float
    close: float
    volume: int = Field(ge=0)
    amount_wan: float | None = None
    factor: float = Field(gt=0, allow_inf_nan=False)
    status: Literal["NORMAL", "LIMIT_UP", "RESUMED", "SUSPENDED", "DELISTED"]

    @field_validator("amount_wan", mode="before")
    @classmethod
    def amount(cls, v):
        return v if type(v) in (float, int) and math.isfinite(v) and v >= 0 else None

    @model_validator(mode="after")
    def valid(self):
        if not (
            0
            < self.low
            <= min(self.open, self.close)
            <= max(self.open, self.close)
            <= self.high
            < math.inf
        ):
            raise ValueError
        if self.status not in ("SUSPENDED", "DELISTED") and self.volume == 0:
            raise ValueError
        if self.status == "LIMIT_UP" and self.low != self.high:
            raise ValueError
        return self


class Unlock(Strict):
    day: str
    pct: float = Field(gt=0, le=100)


class Risk(Strict):
    st: Literal["NORMAL", "ST", "*ST"]
    trading: Literal["NORMAL", "RESUMED", "SUSPENDED"]
    forecast: str = Field(min_length=1, pattern=r"^[\w，。 +%.-]+$")
    unlocks: list[Unlock]


def risk_batch(ports, day, config):
    from backend.adapters.eastmoney import MAX_REQUESTS, RiskPages

    cfg = config["market"]
    end = (
        date.fromisoformat(day)
        + timedelta(days=config["event_filter"]["risk_window_days"])
    ).isoformat()
    result = {}
    pages = cfg["risk_pages"]
    if not 3 <= pages <= 5:
        raise ValueError("风险页数")
    limit = MAX_REQUESTS if isinstance(ports.risk_page, RiskPages) else 5
    try:
        for i in range(1, limit + 1):
            if i > pages and getattr(ports.risk_page, "more", False) is not True:
                break
            if i > 1:
                ports.sleep(max(1.2, cfg["risk_interval_seconds"]))
            page = ports.risk_page(day, end, i)
            if not isinstance(page, dict):
                return {}
            for ticker, row in page.items():
                if (
                    not isinstance(ticker, str)
                    or len(ticker) != 6
                    or not ticker.isdigit()
                ):
                    return {}
                try:
                    risk = Risk.model_validate(row)
                    if (
                        ticker in result
                        or not risk.forecast.strip()
                        or any(
                            not date.fromisoformat(day)
                            < date.fromisoformat(x.day)
                            <= date.fromisoformat(end)
                            for x in risk.unlocks
                        )
                        or sum(x.pct for x in risk.unlocks) > 100
                    ):
                        raise ValueError
                    result[ticker] = risk.model_dump()
                except (ValueError, TypeError):
                    result[ticker] = None
    except Exception:
        return {}
    return {} if getattr(ports.risk_page, "more", False) is True else result


def reject(risk, bars, status, config):
    rule = config["event_filter"]
    n = config["technical_gate"]["ma20_period"]
    if (
        not risk
        or not status
        or len(bars) < n
        or any(b["amount_wan"] is None for b in bars[-n:])
    ):
        return ["UNKNOWN_PENDING"]
    reasons = []
    if rule["reject_st_or_suspended"] and risk["st"] != "NORMAL":
        reasons.append(risk["st"])
    if status in ("SUSPENDED", "DELISTED") or risk["trading"] == "SUSPENDED":
        reasons.append("停牌或退市")
    if sum(Decimal(str(b["amount_wan"])) for b in bars[-n:]) < n * Decimal(
        str(rule["min_avg_daily_turnover_20d_wan"])
    ):
        reasons.append("20日均额不足")
    if sum(Decimal(str(x["pct"])) for x in risk["unlocks"]) > Decimal(
        str(rule["max_unlock_ratio_30d_pct"])
    ):
        reasons.append("30日解禁超限")
    return reasons


def fetch(ports, day, cfg, limited):
    if not limited:
        for i in range(cfg["rate_retries"] + 1):
            try:
                response = ports.market(day)
                code = str(response["code"])
                if code == "0":
                    return response["data"], False, "主源"
                if code == "2004":
                    raise Gap("拒绝 2004")
                if code != "4001":
                    break
                if response["reason"] == "daily_limited":
                    limited = True
                    break
                if response["reason"] != "rate_limited":
                    break
                if i < cfg["rate_retries"]:
                    ports.sleep(cfg["backoff_seconds"] * 2**i)
            except Gap:
                raise
            except Exception:
                break
    try:
        return ports.backup(day), limited, "备源"
    except Gap:
        raise
    except Exception:
        return None, limited, "备源不可用"


def _finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def thermometer(day, indices, values, rule):
    n = rule["index_ma_period"]
    benchmark = [x for x in indices if x["ticker"] == rule["benchmark_index"]][-n:]
    try:
        if len(benchmark) < n or benchmark[-1]["trade_date"] != day:
            raise ValueError
        if any(not _finite_number(x["close"]) or x["close"] <= 0 for x in benchmark):
            raise ValueError
        close = Decimal(str(benchmark[-1]["close"]))
        ma = sum(Decimal(str(x["close"])) for x in benchmark) / n
        amount, avg, seal, up, down = [
            values[k]
            for k in (
                "turnover_billion",
                "avg20",
                "seal_rate",
                "limit_up",
                "limit_down",
            )
        ]
        if (
            not all(_finite_number(x) for x in (amount, avg, seal))
            or min(avg, amount) <= 0
            or not 0 <= seal <= 1
            or any(type(count) is not int or count < 0 for count in (up, down))
        ):
            raise ValueError
        ratio = up / down if down else None
        if max(up, down) > 2**63 - 1 or (
            ratio is not None and not math.isfinite(ratio)
        ):
            raise ValueError
        turnover_ratio = Decimal(str(amount)) / Decimal(str(avg))
        if not math.isfinite(float(turnover_ratio)):
            raise ValueError
    except (TypeError, KeyError, ValueError, OverflowError):
        raise Gap("温度计核心字段缺失或异常") from None
    off, defense = rule["offense"], rule["defense"]
    # Both zero-denominator cases store NULL. Only a positive numerator
    # satisfies the offensive ratio threshold when there are no limit-downs.
    weak_ratio = ratio is not None and ratio <= defense["max_limit_up_down_ratio"]
    strong_ratio = up > 0 if ratio is None else ratio >= off["min_limit_up_down_ratio"]
    if (close < ma and seal <= defense["max_seal_rate"]) or weak_ratio:
        regime = "DEFENSE"
    elif (
        close >= ma
        and amount >= off["min_turnover_billion"]
        and turnover_ratio >= Decimal(str(off["min_turnover_ratio_20d"]))
        and seal >= off["min_seal_rate"]
        and strong_ratio
    ):
        regime = "OFFENSE"
    else:
        regime = "NEUTRAL"
    return dict(
        trade_date=day,
        ticker=rule["benchmark_index"],
        turnover_billion=amount,
        turnover_ratio=float(turnover_ratio),
        seal_rate=seal,
        limit_up=up,
        limit_down=down,
        limit_ratio=ratio,
        index_close=float(close),
        index_ma=float(ma),
        regime=regime,
        low_turnover=amount <= defense["max_turnover_billion"],
    )


def normalize(raw, day, config):
    if not raw or raw.get("validate") is not True:
        raise Gap("marketdb validate 未通过")
    cfg = config["market"]
    start = date.fromisoformat(day)
    try:
        start = start.replace(year=start.year - cfg["history_years"])
    except ValueError:
        start = start.replace(year=start.year - cfg["history_years"], day=28)
    bars = []
    keys = set()
    for item in raw["bars"]:
        b = Bar.model_validate(item)
        d = date.fromisoformat(b.trade_date)
        if (
            d.isoformat() != b.trade_date
            or b.trade_date > day
            or (b.ticker, b.trade_date) in keys
        ):
            raise Gap("行情日期异常或重复")
        if d > start:
            keys.add((b.ticker, b.trade_date))
            bars.append(b.model_dump())
    if max((d for _, d in keys), default="") != day:
        raise Gap("最新交易日早于运行日")
    universe = set(raw["universe"])
    if (
        not universe
        or len({t for t, d in keys if d == day} & universe) / len(universe)
        < cfg["min_coverage_ratio"]
    ):
        raise Gap("标的覆盖不足")
    package = {"bars": bars}
    for name, fields in [
        ("index_daily", ["open", "close"]),
        ("macro_series", ["value"]),
        ("futures_daily", ["open", "close"]),
    ]:
        series = []
        seen = set()
        for x in raw.get(name, []):
            d = date.fromisoformat(x["trade_date"]).isoformat()
            t = x["ticker"]
            if (
                d > day
                or (t, d) in seen
                or not t.replace(".", "").isalnum()
                or any(
                    not _finite_number(x[k]) or (k != "value" and x[k] <= 0)
                    for k in fields
                )
            ):
                raise Gap("背景或指数数据异常")
            seen.add((t, d))
            series.append(dict(trade_date=d, ticker=t, **{k: x[k] for k in fields}))
        package[name] = sorted(series, key=lambda x: x["trade_date"])
    package["market_breadth_daily"] = [
        thermometer(day, package["index_daily"], raw.get("breadth"), config["regime"])
    ]
    return package


def _duck(data, path, **request):
    path = data.path(path)
    python = os.getenv("LONEWOLF_DUCKDB_PYTHON", sys.executable)
    try:
        proc = subprocess.run(
            [python, "-IB", str(Path(__file__).with_name("duck_worker.py")), str(path)],
            input=dump(request),
            text=True,
            capture_output=True,
            timeout=600 if "ingest" in request else 120,
            cwd=path.parent,
            env={
                "TMPDIR": str(path.parent),
                "HOME": str(path.parent),
                "LONEWOLF_DATA_DIR": str(data.root),
            },
        )
        if not proc.returncode:
            return None if "write" in request else json.loads(proc.stdout)
        if proc.returncode == 2 and "ingest" in request:
            for reason in ("incoming_invalid", "actions_invalid", "factors_invalid"):
                if proc.stdout == reason + "\n":
                    raise DumpInvalid(reason)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    raise Gap("DuckDB 离线读写失败，请检查本地解释器与数据")


def latest_live_day(data):
    data.path("market.duckdb.wal")
    if data.path("market.duckdb").exists():
        return _duck(data, "market.duckdb", latest=True)
    return None


def prepare_dump(data, raw, day, config):
    stage = data.path(raw["stage"])
    if raw["delta"]:
        copyfile(data.path("market.duckdb"), stage)
    report = _duck(
        data,
        stage,
        ingest=dict(
            day=day,
            delta=raw["delta"],
            years=config["market"]["history_years"],
            limit_codes=raw["limit_codes"],
        ),
    )
    if report["latest"] != day or len(report["amounts"]) != 20:
        raise DumpInvalid("incoming_invalid")
    amounts = [Decimal(str(x[1])) for x in report["amounts"]]
    raw["breadth"].update(
        turnover_billion=float(amounts[-1]), avg20=float(sum(amounts) / 20)
    )
    raw["bars"] = report["bars"]
    raw["universe"] = [x["ticker"] for x in raw["bars"]]
    return [x[0] for x in report["amounts"]]


def read_market(data, tickers=None):
    data.path("market.duckdb.wal")
    return _duck(data, "market.duckdb", tickers=tickers)


@contextmanager
def publish(data, package, tickers, *, prepared=None):
    # A fresh inode for every version. Existing readers keep their immutable snapshot.
    with (
        data.path("market.lock").open("a") as lock,
        TemporaryDirectory(dir=data.root) as temp,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX)
        data.path("market.duckdb.wal")
        target = data.path("market.duckdb")
        stage = data.path(prepared or Path(temp) / "stage.duckdb")
        if not prepared and target.exists():
            copyfile(target, stage)
        _duck(data, stage, write=package, prepared=bool(prepared))
        yield _duck(data, stage, tickers=tickers)
        stage.replace(target)
