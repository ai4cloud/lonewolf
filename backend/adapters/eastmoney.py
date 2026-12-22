"""Date-scoped Eastmoney reports. Emit only after checking all page counts."""

import json
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from backend.adapters.financial import EM, get
from backend.adapters.ports import redact
from backend.stock_names import valid_name

FORECAST = "RPT_PUBLIC_OP_NEWPREDICT"
UNLOCK = "RPT_LIFT_STAGE"
HALT = "RPT_CUSTOM_SUSPEND_DATA_INTERFACE"
NAMES = "RPT_VALUEANALYSIS_DET"
MAX_REQUESTS = 28
PAGE_SIZE = 10000
CACHE_VERSION = "_eastmoney_schema"


def day_of(value):
    return date.fromisoformat(value[:10]).isoformat()


def quarter(day):
    d = date.fromisoformat(day)
    month = (d.month - 1) // 3 * 3 + 3
    return date(d.year, month, {3: 31, 6: 30, 9: 30, 12: 31}[month]).isoformat()


def plan(day, end, pages):
    period = quarter(day)
    jobs = [
        (
            FORECAST,
            f"(REPORT_DATE='{period}')(NOTICE_DATE<='{day}')",
            "NOTICE_DATE,SECURITY_CODE",
            "-1,1",
        ),
        (
            UNLOCK,
            f"(FREE_DATE>='{day}')(FREE_DATE<='{end}')",
            "FREE_DATE,SECURITY_CODE",
            "1,1",
        ),
        (
            HALT,
            f"""(MARKET="全部")(DATETIME='{day}')""",
            "SUSPEND_START_DATE,SECURITY_CODE",
            "-1,1",
        ),
    ]
    if pages > 3:
        jobs.append((NAMES, f"(TRADE_DATE='{day}')", "SECURITY_CODE", "1"))
    return [(job, 1) for job in jobs]


class RiskPages:
    def __init__(self, pages, config):
        self.pages = pages
        self.config = config
        self.queue = []
        self.results = defaultdict(list)
        self.counts = {}
        self.seen = defaultdict(set)
        self.stock_names = {}

    @property
    def cache_version(self):
        return "sparse-forecast-v1" if self.pages > 3 else "forecast-only-v1"

    @property
    def more(self):
        return bool(self.queue)

    def __call__(self, day, end, i):
        if i == 1:
            self.stock_names = {}
            self.results.clear()
            self.counts.clear()
            self.seen.clear()
            self.queue = plan(day, end, self.pages)
        if not self.queue:
            return {}
        job, number = self.queue.pop(0)
        report, condition, sort, order = job
        status, obj = get(
            EM,
            dict(
                reportName=report,
                columns="ALL",
                filter=condition,
                sortColumns=sort,
                sortTypes=order,
                pageNumber=number,
                pageSize=PAGE_SIZE,
                source="WEB",
                client="WEB",
            ),
        )
        if status != 200 or obj.get("success") is not True or str(obj["code"]) != "0":
            raise ValueError
        result = obj["result"]
        count, pages, rows = result["count"], result["pages"], result["data"]
        if (
            type(count) is not int
            or type(pages) is not int
            or count < 0
            or pages < 0
            or not isinstance(rows, list)
            or (count and (pages < number or not rows or len(rows) > PAGE_SIZE))
            or (not count and (rows or pages > 1))
        ):
            raise ValueError
        # The first page reveals the effective page size when the server
        # caps a larger request (for example at 500 rows).
        expected_count, expected_pages, size = self.counts.setdefault(
            report, (count, pages, len(rows))
        )
        if (
            (count, pages) != (expected_count, expected_pages)
            or i + len(self.queue) + pages - number > MAX_REQUESTS
            or (
                count
                and (
                    pages != (count + size - 1) // size
                    or len(rows) != min(size, count - size * (number - 1))
                )
            )
        ):
            raise ValueError
        keys = {json.dumps(row, sort_keys=True) for row in rows}
        if self.seen[report] & keys:
            raise ValueError
        self.seen[report].update(keys)
        self.results[report].extend(rows)
        if number < pages:
            self.queue.append((job, number + 1))
        elif len(self.results[report]) != count:
            raise ValueError
        if self.queue:
            return {}
        return self.merge(day, end)

    def merge(self, day, end):
        forecasts = {}
        unlocks = defaultdict(list)
        trading = {}
        names = {}
        stock_names = {}
        for report, rows in self.results.items():
            for row in rows:
                ticker = row["SECURITY_CODE"]
                if not re.fullmatch("[0-9]{6}", ticker):
                    raise ValueError
                if report == FORECAST:
                    if (
                        day_of(row["REPORT_DATE"]) != quarter(day)
                        or day_of(row["NOTICE_DATE"]) > day
                    ):
                        raise ValueError
                    value = row.get("PREDICT_TYPE")
                    if (
                        not isinstance(value, str)
                        or not value.strip()
                        or not re.fullmatch(r"[\w，。 +%.-]+", value)
                        or self.config.scrub(value) != value
                        or redact(value) != value
                    ):
                        raise ValueError
                    forecasts.setdefault(ticker, value)
                if report == NAMES or (self.pages == 3 and report == FORECAST):
                    if report == NAMES and (
                        day_of(row["TRADE_DATE"]) != day or ticker in names
                    ):
                        raise ValueError
                    name = row.get("SECURITY_NAME_ABBR")
                    if (
                        not isinstance(name, str)
                        or not valid_name(name.strip())
                        or self.config.scrub(name) != name
                    ):
                        raise ValueError
                    name = name.strip()
                    if report == NAMES:
                        stock_names[ticker] = name
                    name = name.upper()
                    names.setdefault(
                        ticker,
                        "*ST" if "*ST" in name else "ST" if "ST" in name else "NORMAL",
                    )
                if report == UNLOCK:
                    when = day_of(row["FREE_DATE"])
                    if not day <= when <= end:
                        raise ValueError
                    if when > day:
                        pct = Decimal(str(row["FREE_RATIO"])) * 100
                        unlocks[ticker].append(dict(day=when, pct=float(pct)))
                if report == HALT:
                    start = day_of(row["SUSPEND_START_DATE"])
                    finish = row["SUSPEND_END_TIME"]
                    stop = day_of(finish) if finish else None
                    if start <= day and (stop is None or stop >= day):
                        trading[ticker] = "SUSPENDED"
                    elif (
                        stop
                        == (date.fromisoformat(day) - timedelta(days=1)).isoformat()
                    ):
                        trading.setdefault(ticker, "RESUMED")
        self.stock_names = stock_names
        # Only a complete dated names report defines membership for stocks
        # absent from the sparse forecast report.
        tickers = (
            names
            if NAMES in self.results and FORECAST in self.results
            else (names.keys() & forecasts.keys())
        )
        return {
            t: dict(
                st=names[t],
                trading=trading.get(t, "NORMAL"),
                forecast=forecasts.get(t, "无当期预告"),
                unlocks=unlocks[t],
            )
            for t in tickers
        }
