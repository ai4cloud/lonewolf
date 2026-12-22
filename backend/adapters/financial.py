"""Public, read-only Financial-API endpoints. No URL or error text crosses the port."""

import fcntl
import json
import math
import os
import re
import stat
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from hashlib import sha256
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
MAX_DUMP_BYTES = 2**31
DOWNLOAD_ATTEMPTS = 5
RESUMABLE_ERRORS = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)


@contextmanager
def exclusive(root):
    # Also serialize doctor and morning runs, before reading quota state.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def get(url, params=None, *, key=None):
    """New client per hop. Never persist response text, redirects or cookies."""
    if key and url not in {BASE + name for name in PUBLIC}:
        raise Gap("行情认证目标无效")
    try:
        with (
            quiet_http(),
            httpx.Client(
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(20, connect=5),
            ) as client,
            client.stream(
                "GET", url, params=params, headers={"X-api-key": key} if key else {}
            ) as response,
        ):
            status = response.status_code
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


def dump_length(value):
    if not re.fullmatch(r"[0-9]{1,10}", value or ""):
        raise ValueError
    size = int(value)
    if not 0 < size <= MAX_DUMP_BYTES:
        raise ValueError
    return size


def strong_etag(headers):
    value = headers.get("ETag", "")
    return value if re.fullmatch(r'"[\x21\x23-\x7e]*"', value) else None


class DumpTransfer:
    def __init__(self):
        self.total = None
        self.ranges = False
        self.etag = None
        self.restart_used = False

    def receive(self, url, stream):
        offset = stream.tell()
        headers = {"Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
            if self.etag:
                headers["If-Range"] = self.etag
        try:
            with (
                quiet_http(),
                httpx.Client(
                    timeout=httpx.Timeout(90, connect=5),
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
                client.stream("GET", url, headers=headers) as response,
            ):
                if response.status_code == 403:
                    return "expired"
                self.write(response, stream, offset)
                return "complete"
        except RESUMABLE_ERRORS:
            if self.total is None or stream.tell() >= self.total:
                raise ValueError from None
        # Use the actual unbuffered HTTP chunks, including a short last chunk
        # received before a transport exception. Never append a full response.
        if stream.tell() and not self.ranges:
            if self.restart_used:
                raise ValueError
            self.restart_used = True
            stream.seek(0)
            stream.truncate()
        return "interrupted"

    def write(self, response, stream, offset):
        headers = response.headers
        if headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ValueError
        length = dump_length(headers.get("Content-Length"))
        etag = strong_etag(headers)
        if offset:
            if (
                response.status_code != 206
                or headers.get("Content-Range")
                != f"bytes {offset}-{self.total - 1}/{self.total}"
                or length != self.total - offset
                or (self.etag is not None and etag != self.etag)
            ):
                raise ValueError
        else:
            if (
                response.status_code != 200
                or "Content-Range" in headers
                or length < 4
                or (self.total is not None and length != self.total)
                or (self.etag is not None and etag != self.etag)
            ):
                raise ValueError
            self.total = length
            self.ranges = headers.get("Accept-Ranges", "").lower() == "bytes"
        self.etag = self.etag or etag
        for block in response.iter_bytes():
            position = stream.tell()
            if position + len(block) > self.total:
                raise ValueError
            if position < 4:
                size = min(len(block), 4 - position)
                if block[:size] != b"PAR1"[position : position + size]:
                    raise ValueError
            stream.write(block)
        if stream.tell() != self.total:
            raise ValueError


@contextmanager
def artifact(path):
    fd = os.open(safe_path(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError
        yield source


def dump_fingerprint(path, dest=None):
    """Verify the local bytes while copying them into the private staging directory."""
    digest = sha256()
    total = 0
    with artifact(path) as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            if (not total and not block.startswith(b"PAR1")) or (
                total + len(block) > MAX_DUMP_BYTES
            ):
                raise ValueError
            total += len(block)
            digest.update(block)
            if dest is not None:
                dest.write(block)
    if not total:
        raise ValueError
    return {"size": total, "sha256": digest.hexdigest()}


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

    def signed_url(self, kind, backup):
        meta = self.request(DUMPS[kind], backup=backup)
        allowed = self.config.download_host or "fuyao.aicubes.cn"
        try:
            url = meta["presigned_url"]
            parts = urlsplit(url)
            if (
                parts.scheme == "https"
                and parts.netloc == allowed
                and parts.query
                and not parts.fragment
                and url.startswith("https://" + allowed + "/")
                and "\\" not in url
                and all(33 <= ord(c) <= 126 for c in url)
                and not any(k in url for k in self.config.secrets)
            ):
                return url
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        raise Gap("预签名下载地址未通过主机校验")

    def cache_paths(self, kind):
        day = date.fromisoformat(self.day).isoformat()
        if kind not in DUMPS:
            raise ValueError
        # Reads validate each leaf in artifact(). Replacements and unlinks
        # operate on the directory entries without following existing links.
        cache = safe_path(self.config.root / "cache")
        name = f"{day}.{kind}"
        return cache / f"{name}.parquet", cache / f"{name}.json"

    def restore_dump(self, kind, dest):
        try:
            cached, manifest = self.cache_paths(kind)
            with artifact(manifest) as meta:
                payload = meta.read(513)
                if len(payload) > 512:
                    return False
                expected = json.loads(payload)
            with dest.open("xb") as output:
                actual = dump_fingerprint(cached, output)
            if expected == {"day": self.day, "kind": kind, **actual}:
                return True
        except (ValueError, OSError):
            pass
        dest.unlink(missing_ok=True)
        return False

    def remember_dump(self, kind, dest):
        try:
            cached, manifest = self.cache_paths(kind)
            cached.parent.mkdir(mode=0o700, exist_ok=True)
            with TemporaryDirectory(prefix=".dump-", dir=cached.parent) as temp:
                staged = Path(temp) / cached.name
                with staged.open("xb") as output:
                    actual = dump_fingerprint(dest, output)
                staged_meta = Path(temp) / manifest.name
                with staged_meta.open("x") as output:
                    json.dump({"day": self.day, "kind": kind, **actual}, output)
                # Publish the manifest last. A mismatched pair is a cache miss.
                staged.replace(cached)
                staged_meta.replace(manifest)
        except (ValueError, OSError):
            raise Gap("行情文件无法写入本地缓存") from None

    def forget_cached_dumps(self, kind):
        try:
            _, manifest = self.cache_paths(kind)
            manifest.unlink(missing_ok=True)
        except (ValueError, OSError):
            raise Gap("行情文件缓存无法失效") from None

    def download(self, kind, dest, backup):
        dest = safe_path(dest)
        if self.restore_dump(kind, dest):
            return
        url = self.signed_url(kind, backup)
        transfer = DumpTransfer()
        refreshed = False
        with dest.open("xb") as stream:
            for attempt in range(DOWNLOAD_ATTEMPTS):
                try:
                    result = transfer.receive(url, stream)
                except Exception:
                    # Transport errors can include the full signed URL.
                    result = None
                    break
                if result == "complete":
                    break
                if attempt == DOWNLOAD_ATTEMPTS - 1:
                    break
                if result == "expired":
                    if refreshed:
                        break
                    refreshed = True
                time.sleep(self.policy["backoff_seconds"] * 2**attempt)
                if result == "expired":
                    replacement = self.signed_url(kind, backup)
                    # A refreshed signature without a strong validator must
                    # still point at the same object path.
                    if (
                        stream.tell()
                        and not transfer.etag
                        and urlsplit(replacement).path != urlsplit(url).path
                    ):
                        break
                    url = replacement
        if result != "complete":
            raise Gap("行情文件下载失败或响应无效")
        self.remember_dump(kind, dest)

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
        official_up = stats.get("limit_up_stock_count")
        if type(official_up) is not int or not 0 <= official_up <= up:
            raise Gap("温度计涨停家数不符")
        return dict(
            validate=True,
            stage=self.temp / "stage.duckdb",
            delta=delta,
            limit_codes=codes,
            index_daily=indices,
            breadth=dict(
                seal_rate=stats.get("seal_rate"),
                limit_up=official_up,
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
                or type(meta["total"]) is not int
                or meta["total"] != total
                or type(meta["page"]) is not int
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
