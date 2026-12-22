"""Date-scoped Eastmoney reports. Emit only after checking all page counts."""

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
        self.stock_names = {}

    @property
    def more(self):
        return bool(self.queue)

    def __call__(self, day, end, i):
        if i == 1:
            self.stock_names = {}
            self.results.clear()
            self.counts.clear()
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
                pageSize=10000,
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
            or (count and (pages < number or not rows))
            or (not count and (rows or pages > 1))
            or self.counts.setdefault(report, (count, pages)) != (count, pages)
        ):
            raise ValueError
        self.results[report].extend(rows)
        if number < pages:
            self.queue.append((job, number + 1))
        elif len(self.results[report]) != count:
            raise ValueError
        if self.queue:
            if i >= 5:
                raise ValueError
            return {}
        return self.merge(day, end)

    def merge(self, day, end):
        forecasts = {}
        unlocks = defaultdict(list)
        trading = {}
        names = {}
        invalid = set()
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
                        or self.config.scrub(value) != value
                        or redact(value) != value
                    ):
                        invalid.add(ticker)
                    else:
                        forecasts.setdefault(ticker, value)
                if report == NAMES or (self.pages == 3 and report == FORECAST):
                    if report == NAMES and (
                        day_of(row["TRADE_DATE"]) != day or ticker in names
                    ):
                        raise ValueError
                    name = row.get("SECURITY_NAME_ABBR")
                    if (
                        not isinstance(name, str)
                        or not name.strip()
                        or name.strip() in ("-", "--")
                    ):
                        invalid.add(ticker)
                    else:
                        name = name.strip()
                        if (
                            report == NAMES
                            and valid_name(name)
                            and self.config.scrub(name) == name
                        ):
                            stock_names[ticker] = name
                        name = name.upper()
                        names.setdefault(
                            ticker,
                            "*ST"
                            if "*ST" in name
                            else "ST"
                            if "ST" in name
                            else "NORMAL",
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
        # No positive membership or forecast evidence => no permission to rank.
        return {
            t: dict(
                st=names[t],
                trading=trading.get(t, "NORMAL"),
                forecast=forecasts[t],
                unlocks=unlocks[t],
            )
            for t in names.keys() & forecasts.keys() - invalid
        }
