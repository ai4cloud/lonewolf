"""Public, read-only Financial-API endpoints. No URL or error text crosses the port."""

import fcntl
import json
import math
import os
import re
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from backend.adapters.live import quiet_http, today, unique
from backend.adapters.market import Gap, latest_live_day
from backend.adapters.ports import Ports, redact
from backend.store import rules, safe_path

BASE = "https://fuyao.aicubes.cn/api/"
EM = "https://datacenter-web.eastmoney.com/api/data/v1/get"
DUMPS = {
    kind: f"dump/market-dumps/{kind}/download-url"
    for kind in ("daily-k", "daily-k-10d", "adjustment-factors")
}
INDEX = "a-share-index/prices/historical"
STATS = "a-share/special-data/limit-up-statistics"
UP = "a-share/special-data/limit-up-pool"
DOWN = "a-share/special-data/limit-down-pool"
NOTICE = "news/notice/list"
PUBLIC = {*DUMPS.values(), INDEX, STATS, UP, DOWN, NOTICE}
SH = ZoneInfo("Asia/Shanghai")


@contextmanager
def exclusive(root):
    # Also serialize doctor and morning runs, before reading quota state.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def get(url, params=None, *, key=None, dest=None):
    """New client per hop. Never persist response text, redirects or cookies."""
    if key and url not in {BASE + name for name in PUBLIC}:
        raise Gap("行情认证目标无效")
    try:
        with (
            quiet_http(),
            httpx.Client(
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(90 if dest else 20, connect=5),
            ) as client,
            client.stream(
                "GET", url, params=params, headers={"X-api-key": key} if key else {}
            ) as response,
        ):
            status = response.status_code
            if dest is not None:
                if status != 200:
                    raise ValueError
                with safe_path(dest).open("xb") as stream:
                    for block in response.iter_bytes(65536):
                        if stream.tell() == 0 and not block.startswith(b"PAR1"):
                            raise ValueError
                        if stream.tell() + len(block) > 2**31:
                            raise ValueError
                        stream.write(block)
                return
            raw = bytearray()
            for block in response.iter_bytes(65536):
                raw.extend(block)
                if len(raw) > (16_000_000 if status == 200 else 65536):
                    raise ValueError
            obj = json.loads(raw, object_pairs_hook=unique)
            if isinstance(obj, dict):
                return status, obj
    except Exception:
        pass
    raise Gap("请求失败或响应无效")


def midnight(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=SH).timestamp()) * 1000


def thscode(ticker):
    if not re.fullmatch("[0-9]{6}", ticker):
        raise ValueError
    if ticker.startswith(("4", "8", "92")):
        return ticker + ".BJ"
    return ticker + (".SH" if ticker.startswith(("6", "5", "900")) else ".SZ")


def trading_day(ms):
    if type(ms) is not int:
        raise ValueError
    return datetime.fromtimestamp(ms / 1000, SH).date().isoformat()


class Financial:
    def __init__(self, config, day, policy, limited=False):
        self.config = config
        self.day = day
        self.policy = policy
        self.lock = RLock()
        self.rejected = False
        self.primary = safe_path(config.root / "cache" / (day + ".primary-limit"))
        self.reserve = safe_path(config.root / "cache" / (day + ".backup-limit"))
        self.limited = limited or self.primary.exists()

    def request(self, path, params=None, *, backup=False, probe=False):
        if path not in PUBLIC:
            raise Gap("接口不在公开白名单")
        if self.rejected:
            raise Gap("拒绝 2004")
        key = self.config.backup_key if backup else self.config.market_key
        if not key or (backup and self.reserve.exists()):
            raise Gap("日限额已满，无可用备源")
        if not backup and self.limited:
            raise Gap("主源日限额已满")
        retries = 0 if probe else self.policy["rate_retries"]
        for attempt in range(retries + 1):
            status, obj = get(BASE + path, params, key=key)
            code = str(obj.get("code"))
            if code == "2004":
                self.rejected = True
                raise Gap("拒绝 2004")
            if code == "0" and status == 200 and isinstance(obj.get("data"), dict):
                if (
                    obj.get("validate", True) is not True
                    or obj["data"].get("validate", True) is not True
                ):
                    raise Gap("marketdb validate 未通过")
                return obj["data"]
            if code != "4001" or status not in (200, 429):
                raise Gap("同花顺请求失败")
            reason = obj.get("message") or obj.get("reason")
            if reason == "daily_limited":
                # Durable even if rendering or the SQLite transaction later fails.
                marker = self.reserve if backup else self.primary
                marker.parent.mkdir(exist_ok=True, mode=0o700)
                marker.touch(mode=0o600)
                if not backup:
                    self.limited = True
                raise Gap("同花顺日限额已满")
            if reason != "rate_limited" or attempt == retries:
                raise Gap("同花顺限流")
            time.sleep(self.policy["backoff_seconds"] * 2**attempt)

    def download(self, kind, dest, backup):
        meta = self.request(DUMPS[kind], backup=backup)
        url = meta["presigned_url"]
        parts = urlsplit(url)
        allowed = self.config.download_host or "fuyao.aicubes.cn"
        if (
            parts.scheme != "https"
            or parts.netloc != allowed
            or not parts.query
            or parts.fragment
            or not url.startswith("https://" + allowed + "/")
            or "\\" in url
            or any(ord(c) < 33 or ord(c) > 126 for c in url)
            or any(k in url for k in self.config.secrets)
        ):
            raise Gap("预签名下载地址未通过主机校验")
        get(url, dest=dest)

    def prices(self, day, backup):
        # Start over with the reserve only after a primary daily limit.
        latest = latest_live_day(self.data)
        lag = (
            (date.fromisoformat(day) - date.fromisoformat(latest)).days
            if latest
            else None
        )
        delta = lag is not None and 0 <= lag <= 7
        if lag is not None and lag < 0:
            raise Gap("本地行情晚于运行日")
        for name, kind in [
            ("daily", "daily-k-10d" if delta else "daily-k"),
            ("actions", "adjustment-factors"),
        ]:
            self.download(kind, self.temp / (name + ".parquet"), backup)
        benchmark = self.policy_index
        history = self.request(
            INDEX,
            dict(
                thscode=benchmark,
                interval="1d",
                start=midnight(day) - 365 * 86400000,
                end=midnight(day),
            ),
            backup=backup,
        )
        if (
            history.get("adjust") is not None
            or history.get("thscode", benchmark) != benchmark
        ):
            raise ValueError
        indices = [
            dict(
                ticker=benchmark,
                trade_date=trading_day(r["date_ms"]),
                open=r["open_price"],
                close=r["close_price"],
            )
            for r in history["item"]
        ]
        stats = self.request(STATS, dict(date=day), backup=backup)
        if stats.get("trade_date") != day:
            raise Gap("温度计交易日不符")
        up, codes = self.pool(UP, day, backup)
        down, _ = self.pool(DOWN, day, backup)
        if stats.get("limit_up_stock_count") != up:
            raise Gap("温度计涨停家数不符")
        return dict(
            validate=True,
            stage=self.temp / "stage.duckdb",
            delta=delta,
            limit_codes=codes,
            index_daily=indices,
            breadth=dict(
                seal_rate=stats.get("seal_rate"),
                limit_up=stats["limit_up_stock_count"],
                limit_down=down,
            ),
        )

    def pool(self, path, day, backup):
        # Down count is sufficient. Need every up code to mark one-price bars.
        total = None
        codes = set()
        for page in range(1, 51):
            payload = self.request(
                path, dict(date_ms=midnight(day), page=page, size=200), backup=backup
            )
            meta = payload["pagination"]
            if total is None:
                total = meta["total"]
            if (
                type(total) is not int
                or total < 0
                or meta["total"] != total
                or meta["page"] != page
                or payload.get("trade_date", day) != day
                or len(payload["item"]) != min(200, total - len(codes))
            ):
                raise Gap("涨跌停池不完整")
            for row in payload["item"]:
                code = row["thscode"]
                if code in codes or code != thscode(code[:6]):
                    raise Gap("涨跌停池代码异常")
                codes.add(code)
            if path == DOWN or len(codes) == total:
                return total, sorted(codes)
        raise Gap("涨跌停池分页未完成")

    def market(self, day):
        with self.lock:
            try:
                return {"code": 0, "data": self.prices(day, False)}
            except Gap:
                if self.limited:
                    return {"code": 4001, "reason": "daily_limited"}
                raise
            except Exception:
                pass
        raise Gap("同花顺行情字段异常")

    def backup(self, day):
        with self.lock:
            if not self.limited or not self.config.backup_key:
                raise Gap("日限额已满，未配置备源")
            try:
                for name in ("daily.parquet", "actions.parquet"):
                    safe_path(self.temp / name).unlink(missing_ok=True)
                return self.prices(day, True)
            except Gap:
                raise
            except Exception:
                pass
        raise Gap("备源行情字段异常")

    def announcements(self, ticker, cutoff):
        until = datetime.fromisoformat(cutoff)
        since = (until - timedelta(days=self.window)).date().isoformat()
        cursor = "0"
        seen = set()
        for _ in range(5):
            params = dict(
                thscode=thscode(ticker), ctime=cursor, limit=100, classify="all"
            )
            with self.lock:
                reserve = self.limited
                try:
                    payload = self.request(NOTICE, params, backup=reserve)
                except Gap:
                    if reserve or not self.limited or not self.config.backup_key:
                        raise
                    payload = self.request(NOTICE, params, backup=True)
            items = payload["items"]
            if not isinstance(items, list):
                raise ValueError
            if not items:
                return
            older = False
            for item in items:
                published = date.fromisoformat(item["date"]).isoformat()
                if published < since:
                    older = True
                    continue
                if published > until.date().isoformat():
                    continue
                seq, title = item["seq"], item["title"]
                if (
                    not re.fullmatch(r"[0-9]{1,40}", seq)
                    or not title.strip()
                    or item.get("thscode", params["thscode"]) != params["thscode"]
                    or self.config.scrub(title) != title
                    or redact(title) != title
                ):
                    raise ValueError
                # The public list supplies no authoritative body or locator.
                # time is a cursor. Store the date at local midnight, actual receipt in fetched_at.
                yield dict(
                    announcement_id=ticker + "-" + seq,
                    ticker=ticker,
                    title=title,
                    body="",
                    anchor="",
                    official=False,
                    published_at=published + "T00:00:00+08:00",
                )
            if older:
                return
            seen.add(cursor)
            cursor = payload["next_ctime"]
            if not isinstance(cursor, str) or not cursor.strip() or cursor in seen:
                break
        raise Gap("公告页未查全")

    def ports(self, data, stack, config):
        from backend.adapters.eastmoney import RiskPages

        self.temp = Path(stack.enter_context(TemporaryDirectory(dir=data.root)))
        self.data = data
        self.policy_index = config["regime"]["benchmark_index"]
        self.window = config["event_filter"]["cluster_window_days"]
        return Ports(
            market=self.market,
            backup=self.backup,
            announcements=self.announcements,
            risk_page=RiskPages(self.policy["risk_pages"], self.config),
            sleep=time.sleep,
            fast=self.config.fast,
            deep=self.config.deep,
        )


def probe_market(config):
    try:
        with exclusive(config.root):
            client = Financial(config, today(), rules()["market"])
            result = client.request(STATS, backup=client.limited, probe=True)
            date.fromisoformat(result["trade_date"])
            rate = result["seal_rate"]
            if (
                type(rate) not in (float, int)
                or not math.isfinite(rate)
                or not 0 <= rate <= 1
            ):
                raise ValueError
        print("通过 同花顺行情只读探测（涨停统计）")
        return True
    except Gap as gap:
        print("失败 行情探测", gap)
    except Exception:
        print("失败 行情响应不完整")
    return False
