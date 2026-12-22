"""Real CLI through a synthetic HTTP transport, including real Parquet and DuckDB."""

import json
import logging
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import duckdb
import httpx
import pytest
from conftest import put, rows
from fastapi.testclient import TestClient
from test_live import DEEP, GLM, SCREEN, answer, configure

from backend.adapters.financial import Financial, midnight
from backend.adapters.live_config import load_live
from backend.adapters.market import Gap, read_market
from backend.api import create_app
from backend.cli import main
from backend.pipeline import execute
from backend.store import (
    Event,
    Filing,
    Observation,
    Run,
    Settlement,
    Snapshot,
    SourceDay,
    StockName,
    Usage,
    Watch,
    rules,
)

DAY = "2026-12-18"
MAIN = "fabricated-market-primary"
BACKUP = "fabricated-reserve"
HOST = "downloads.example.invalid"
SIGN = "mock-short-lived-signature"
API = "fuyao.aicubes.cn"
EAST = "datacenter-web.eastmoney.com"
DAILY = "/api/dump/market-dumps/daily-k/download-url"
DELTA = DAILY.replace("daily-k", "daily-k-10d")
ACTIONS = DAILY.replace("daily-k", "adjustment-factors")
INDEX = "/api/a-share-index/prices/historical"
STATS = "/api/a-share/special-data/limit-up-statistics"
UP = STATS.replace("statistics", "pool")
DOWN = UP.replace("-up-", "-down-")
NEWS = "/api/news/notice/list"
FORECAST = "RPT_PUBLIC_OP_NEWPREDICT"
UNLOCK = "RPT_LIFT_STAGE"
HALT = "RPT_CUSTOM_SUSPEND_DATA_INTERFACE"
NAMES = "RPT_VALUEANALYSIS_DET"


def config(data, *, combined=False, **options):
    values = dict(
        ZSXQ_ENABLED="false",
        NOTIFIER_CHANNEL="none",
        ANNOUNCEMENT_FETCH_ENABLED="false",
        HITHINK_FINANCE_API_KEY=MAIN,
        HITHINK_FINANCE_DOWNLOAD_HOST=HOST,
    )
    values.update(options)
    if combined:
        return configure(data.root, **values)
    file = data.root / ".env"
    file.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    file.chmod(0o600)
    return file


def parquet(data, sql):
    file = data.path("fixture.parquet")
    with duckdb.connect() as db:
        db.execute(f"copy ({sql}) to '{file}' (format parquet)")
    value = file.read_bytes()
    file.unlink()
    return value


def dump(data, day=DAY, n=25, ticker="000001.SZ"):
    return parquet(
        data,
        f"""select '{ticker}' thscode,'CNY' currency,'1d' as "interval",'none' adjusted,
          {midnight(day)}-i*86400000 date_ms,
          99.0 open_price, 101.0 high_price,98.0 low_price,100.0 close_price,
          10000000.0 volume, 1000000000.0 turnover from range({n}) t(i)""",
    )


def envelope(obj):
    return httpx.Response(200, json=dict(code=0, message="success", data=obj))


def limited(reason):
    return httpx.Response(429, json=dict(code=4001, message=reason))


def inbox(data):
    for n, team in enumerate(["东吴电新", "浙商新兴产业"]):
        data.path(f"inbox/{n}.txt").write_text(team + " 000001 项目甲中标")


@pytest.fixture
def api(data, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return cls.fromisoformat(state.day + "T18:00:00+08:00").astimezone(tz)

    state = SimpleNamespace(
        day=DAY,
        requests=[],
        replies={},
        notices={},
        waits=[],
        daily=dump(data),
        delta=dump(data, n=10),
        factors=parquet(
            data,
            f"""select '000001.SZ' thscode, 'CNY' currency,
             {midnight(DAY) - 22 * 86400000} ex_date_ms, 0.0 dividend_per_share, 1.0 per_share_bonus,
             0.0 allotment_ratio,0.0 allotment_price""",
        ),
        risk={
            FORECAST: [
                dict(
                    SECURITY_CODE="000001",
                    REPORT_DATE="2026-12-31",
                    NOTICE_DATE=DAY,
                    SECURITY_NAME_ABBR="模拟",
                    PREDICT_TYPE="预增",
                )
            ],
            UNLOCK: [],
            HALT: [],
            NAMES: [
                dict(SECURITY_CODE="000001", TRADE_DATE=DAY, SECURITY_NAME_ABBR="模拟")
            ],
        },
        stats=dict(trade_date=DAY, seal_rate=0.7, limit_up_stock_count=1),
    )
    monkeypatch.setattr("backend.pipeline.datetime", Clock)
    monkeypatch.setattr("backend.adapters.financial.today", lambda: state.day)
    monkeypatch.setattr(
        "backend.adapters.financial.time", SimpleNamespace(sleep=state.waits.append)
    )

    def handler(req):
        state.requests.append(req)
        path = req.url.path
        q = req.url.params
        if state.replies.get(path):
            reply = state.replies[path].pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        if req.url.host == "open.bigmodel.cn":
            return answer(
                SCREEN if json.loads(req.content)["max_tokens"] == 512 else DEEP
            )
        if path in (DAILY, DELTA, ACTIONS):
            name = {DAILY: "daily", DELTA: "delta", ACTIONS: "factors"}[path]
            return envelope(
                dict(
                    presigned_url=f"https://{HOST}/{name}?Signature={SIGN}&token={SIGN}"
                )
            )
        if req.url.host == HOST:
            return httpx.Response(200, content=getattr(state, path[1:]))
        if path == INDEX:
            return envelope(
                dict(
                    adjust=None,
                    item=[
                        dict(
                            date_ms=midnight(state.day) - i * 86400000,
                            open_price=99,
                            close_price=100,
                        )
                        for i in range(25)
                    ],
                )
            )
        if path == STATS:
            return envelope(state.stats)
        if path in (UP, DOWN):
            items = [dict(thscode="000001.SZ")] if path == UP else []
            return envelope(dict(item=items, pagination=dict(total=len(items), page=1)))
        if path == NEWS:
            return envelope(
                dict(
                    items=state.notices.get(q["thscode"], [])
                    if q["ctime"] == "0"
                    else [],
                    next_ctime="1.23E9",
                )
            )
        if req.url.host == EAST:
            records = state.risk[q["reportName"]]
            return httpx.Response(
                200,
                json=dict(
                    success=True,
                    code=0,
                    result=dict(pages=1, count=len(records), data=records),
                ),
            )
        pytest.fail("非预期外联路径")

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        httpx.HTTPTransport,
        "handle_request",
        lambda self, req: transport.handle_request(req),
    )
    config(data)
    return state


@pytest.fixture
def cli(monkeypatch, capsys):
    def invoke(*args, code=0):
        monkeypatch.setattr(sys, "argv", ["lonewolf", *args])
        try:
            main()
            result = 0
        except SystemExit as exc:
            result = exc.code
        out, err = capsys.readouterr()
        assert result == code, out + err
        for secret in [MAIN, BACKUP, SIGN]:
            assert secret not in out + err
        return out + err

    return invoke


def calls(api, domain=API):
    return [r for r in api.requests if r.url.host == domain]


@pytest.mark.parametrize("combined", [False, True])
def test_b208_end_to_end(data, api, cli, combined):
    config(data, combined=combined)
    inbox(data)
    cli("run", "--live-market", *(["--live-llm"] if combined else []))
    (run,) = rows(Run)
    assert json.loads(run.coverage_json)["market_ready"], run.gaps_json
    assert {o.arm for o in rows(Observation)} == set("AB")
    assert len(calls(api, "open.bigmodel.cn")) == (3 if combined else 0)
    assert all(
        str(r.url) == GLM + "/chat/completions" and MAIN.encode() not in r.content
        for r in calls(api, "open.bigmodel.cn")
    )
    assert all((u.model == "Mock") is (not combined) for u in rows(Usage))
    assert data.path(f"reports/{run.run_id}.html").read_text() == run.html
    assert "A组" in run.html and "B组" in run.html
    with TestClient(create_app(), base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/runs").json()[0]["run_id"] == run.run_id


def test_b202_wire_and_increment(data, api, cli):
    inbox(data)
    cli("run", "--live-market")
    assert [r.url.path for r in calls(api)] == [DAILY, ACTIONS, INDEX, STATS, UP, DOWN]
    assert all(
        r.method == "GET"
        and r.url.scheme == "https"
        and min(r.extensions["timeout"].values()) > 0
        for r in api.requests
    )
    assert all(r.headers.get("X-api-key") == MAIN for r in calls(api))
    assert all(
        "X-api-key" not in r.headers and "authorization" not in r.headers
        for r in api.requests
        if r.url.host != API
    )
    assert [r.url.path for r in calls(api, HOST)] == ["/daily", "/factors"]
    assert all(SIGN in str(r.url) for r in calls(api, HOST))
    params = [dict(r.url.params) for r in calls(api)]
    assert params[:2] == [{}, {}]
    assert params[2] == dict(
        thscode="000300.SH",
        interval="1d",
        start=str(midnight(DAY) - 365 * 86400000),
        end=str(midnight(DAY)),
    )
    assert params[3] == {"date": DAY}
    assert (
        params[4] == params[5] == dict(date_ms=str(midnight(DAY)), page="1", size="200")
    )
    db = read_market(data)
    assert db["v_symbol"] == [dict(ticker="000001", exchange_code="SZ")]
    assert db["v_daily"][0]["close"] == 100 and db["v_daily_qfq"][0]["close"] == 50
    assert (
        db["v_daily_qfq"][-1]["close"] == 100
        and db["v_daily"][0]["amount_wan"] == 100000
    )
    assert db["wb_market_breadth_daily"][0]["turnover_billion"] == 1
    assert db["wb_index_daily"][-1]["ticker"] == "000300.SH"
    cli("run", "--live-market", "--version", "2")
    assert calls(api)[6].url.path == DELTA
    assert len(read_market(data)["v_daily"]) == 25 and len(rows(Snapshot)) == 2
    assert len(calls(api, EAST)) == 4


def test_b201_modes(data, api, cli):
    assert "同花顺" in cli("doctor")
    cli("doctor", "--check-m", code=2)
    cli("run", "--live-m", code=2)
    cli("run", "--live-llm", code=2)
    cli("run")
    assert not api.requests
    configure(data.root)
    cli("run", "--live-market", code=2)
    cli("doctor", "--check-market", code=2)
    config(data, combined=True, ANNOUNCEMENT_FETCH_ENABLED="true")
    cli("run", "--live-llm", code=2)
    cli("doctor", "--check-llm", code=2)
    assert not api.requests
    config(data, combined=True)
    inbox(data)
    cli("run", "--live-llm", "--version", "2")
    assert len(api.requests) == len(calls(api, "open.bigmodel.cn")) == 3


@pytest.mark.parametrize(
    "bad",
    [
        {"ZSXQ_ENABLED": "true"},
        {"NOTIFIER_CHANNEL": "telegram"},
        {"ANNOUNCEMENT_FETCH_ENABLED": "maybe"},
        {"HITHINK_FINANCE_API_KEY": "your_placeholder"},
        {"HITHINK_FINANCE_BACKUP_API_KEY": MAIN},
        {"HITHINK_FINANCE_DOWNLOAD_HOST": "*.invalid"},
    ],
)
def test_b201_bad(data, api, cli, bad):
    config(data, **bad)
    cli("doctor", "--check-market", code=2)
    cli("run", "--live-market", code=2)
    assert not api.requests


def test_b208_doctor(data, api, cli):
    assert "通过 同花顺行情只读探测" in cli("doctor", "--check-market")
    assert (
        len(api.requests) == 1
        and api.requests[0].url.path == STATS
        and not api.requests[0].url.query
    )
    api.replies[STATS] = [
        httpx.Response(401, text=MAIN),
        envelope({}),
        limited("rate_limited"),
    ]
    for _ in range(3):
        assert "失败 行情" in cli("doctor", "--check-market", code=1)
    assert len(api.requests) == 4 and not api.waits
    assert (
        not data.path("market.duckdb").exists()
        and not rows(Run)
        and not rows(SourceDay)
    )


@pytest.mark.parametrize("where", [DAILY, ACTIONS, INDEX, STATS, UP, DOWN, NEWS])
def test_b202_reject(data, api, cli, where):
    config(
        data, HITHINK_FINANCE_BACKUP_API_KEY=BACKUP, ANNOUNCEMENT_FETCH_ENABLED="true"
    )
    inbox(data)
    api.replies[where] = [httpx.Response(200, json=dict(code=2004, message=MAIN))]
    cli("run", "--live-market")
    (run,) = rows(Run)
    assert "拒绝 2004" in run.brief and "项目甲中标" in run.brief
    assert calls(api)[-1].url.path == where
    assert all(req.headers["X-api-key"] == MAIN for req in calls(api))
    assert not data.path("market.duckdb").exists() and not rows(Observation)


@pytest.mark.parametrize("recover", [True, False])
def test_b203_backoff(data, api, cli, recover):
    config(data, HITHINK_FINANCE_BACKUP_API_KEY=BACKUP)
    api.replies[INDEX] = [limited("rate_limited") for _ in range(3 if recover else 4)]
    cli("run", "--live-market")
    assert sorted(api.waits) == [1, 1.2, 1.2, 1.2, 2, 4]
    paths = Counter(r.url.path for r in calls(api))
    assert paths[DAILY] == paths[ACTIONS] == 1 and paths[INDEX] == 4
    assert all(r.headers["X-api-key"] == MAIN for r in calls(api))
    assert data.path("market.duckdb").exists() is recover
    assert not rows(SourceDay)[0].daily_limited


@pytest.mark.parametrize("reserve", [True, False])
def test_b203_quota_race_and_tomorrow(data, api, cli, reserve):
    config(data, HITHINK_FINANCE_BACKUP_API_KEY=BACKUP if reserve else "")
    api.replies[DAILY] = [limited("daily_limited")]
    cfg = load_live(lambda _: None, market=True, llm=False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda v: execute(technical=True, live=cfg, report_version=v), [1, 2]
            )
        )
    assert all(json.loads(r.coverage_json)["market_ready"] is reserve for r in results)
    assert rows(SourceDay)[0].daily_limited
    keys = [r.headers["X-api-key"] for r in calls(api)]
    assert keys == [MAIN] + ([BACKUP] * 12 if reserve else [])
    assert len(calls(api, EAST)) == 4
    api.day = (date.fromisoformat(DAY) + timedelta(days=1)).isoformat()
    api.stats["trade_date"] = api.day
    api.daily = dump(data, api.day)
    api.delta = dump(data, api.day, 10)
    cli("run", "--live-market")
    assert calls(api)[len(keys)].headers["X-api-key"] == MAIN
    assert not rows(SourceDay)[1].daily_limited


def test_b203_no_rotation(data, api, cli):
    config(data, HITHINK_FINANCE_BACKUP_API_KEY=BACKUP)
    api.replies[DAILY] = [limited("daily_limited"), limited("daily_limited")]
    cli("run", "--live-market")
    cli("run", "--live-market", "--version", "2")
    assert [r.headers["X-api-key"] for r in calls(api)] == [MAIN, BACKUP]
    assert not rows(Observation) and rows(SourceDay)[0].daily_limited


def assert_clean(data, caplog):
    files = [
        data.path("workbench.sqlite"),
        data.path("market.duckdb"),
        *data.path("reports").iterdir(),
    ]
    for secret in [MAIN, BACKUP, SIGN, "Signature=", "token=", "https://" + HOST]:
        assert secret not in caplog.text
        assert all(secret.encode() not in f.read_bytes() for f in files if f.exists())


@pytest.mark.parametrize("status", [302, 401, 502, "timeout"])
@pytest.mark.parametrize("path", [DAILY, "/daily"])
def test_b204_confidentiality(data, api, cli, caplog, monkeypatch, status, path):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("HTTPS_PROXY", "http://invalid.invalid:1")
    config(data, HITHINK_FINANCE_BACKUP_API_KEY=BACKUP)
    inbox(data)
    payload = f"https://{HOST}/private?Signature={SIGN}&token={MAIN}" + BACKUP
    api.replies[path] = [
        httpx.ReadTimeout(payload)
        if status == "timeout"
        else httpx.Response(
            status, text=payload * 12000, headers={"Location": payload, "X-Echo": MAIN}
        )
    ]
    cli("run", "--live-market")
    assert len(calls(api)) == 1 and len(calls(api, HOST)) == int(path == "/daily")
    assert "暂停技术精选和结算" in rows(Run)[0].brief
    assert_clean(data, caplog)
    cli("run", "--live-market", "--version", "2")
    assert data.path("market.duckdb").exists()
    assert_clean(data, caplog)


@pytest.mark.parametrize(
    "url",
    [
        f"http://{HOST}/",
        f"https://{HOST}.evil.invalid/",
        f"https://{HOST}@evil.invalid/",
        f"https://user@{HOST}/",
        f"https://{HOST}:8443/",
        "https://127.0.0.1/",
    ],
)
def test_b204_download_hosts(data, api, cli, caplog, url):
    caplog.set_level(logging.DEBUG)
    api.replies[DAILY] = [envelope(dict(presigned_url=url + "?Signature=" + SIGN))]
    cli("run", "--live-market")
    assert len(calls(api)) == 1 and not calls(api, HOST)
    assert not data.path("market.duckdb").exists()
    assert_clean(data, caplog)


@pytest.mark.parametrize("fault", ["old", "validate", "missing", "breadth", "parquet"])
def test_b205_preserve_recover(data, api, cli, fault):
    config(data, combined=True)
    api.day = api.stats["trade_date"] = "2026-12-17"
    api.daily = dump(data, api.day)
    cli("run", "--live-market", "--live-llm")
    api.day = api.stats["trade_date"] = DAY
    file = data.path("market.duckdb")
    prior = file.read_bytes()
    inbox(data)
    if fault == "old":
        api.delta = dump(data, "2026-12-17", 10)
    elif fault == "validate":
        api.replies[DELTA] = [envelope(dict(validate=False))]
    elif fault == "missing":
        api.delta = dump(data, n=10, ticker="000002.SZ")
    elif fault == "breadth":
        del api.stats["seal_rate"]
    else:
        api.delta = b"not a parquet"
    cli("run", "--live-market", "--live-llm")
    failed = rows(Run)[-1]
    assert "暂停技术精选和结算" in failed.brief and "项目甲中标" in failed.brief
    assert file.read_bytes() == prior and not rows(Observation) and not rows(Settlement)
    api.delta = dump(data, n=10)
    api.stats["seal_rate"] = 0.7
    cli("run", "--live-market", "--live-llm", "--version", "2")
    assert (
        len(rows(Observation)) == 2
        and rows(Event)[-1].parent_event_id == rows(Event)[0].event_id
    )
    assert len(calls(api, "open.bigmodel.cn")) == 3
    assert len([u for u in rows(Usage) if u.stage == "deep"]) == 1


def test_b206_batch(data, api, cli):
    inbox(data)
    api.risk[UNLOCK] = [
        dict(SECURITY_CODE="000001", FREE_DATE=d, FREE_RATIO=r)
        for d, r in [(DAY, "0.2"), ("2026-12-19", ".02"), ("2027-01-17", ".03")]
    ]
    cli("run", "--live-market")
    assert api.waits == [1.2] * 3
    reqs = calls(api, EAST)
    assert len(reqs) == 4 and all(
        r.url.path == "/api/data/v1/get"
        and r.method == "GET"
        and "authorization" not in r.headers
        and "X-api-key" not in r.headers
        for r in reqs
    )
    assert [r.url.params["reportName"] for r in reqs] == [FORECAST, UNLOCK, HALT, NAMES]
    assert (
        reqs[1].url.params["filter"]
        == "(FREE_DATE>='2026-12-18')(FREE_DATE<='2027-01-17')"
    )
    assert "2026-12-31" in reqs[0].url.params["filter"]
    assert all("000001" not in r.url.query.decode() for r in reqs)
    (official,) = rows(StockName)
    assert (official.ticker, official.day, official.name) == ("000001", DAY, "模拟")
    with TestClient(create_app(), base_url="http://127.0.0.1") as browser:
        run = rows(Run)[0]
        assert (
            browser.get(f"/api/runs/{run.run_id}/chart/000001").json()["ticker_name"]
            == "模拟"
        )
    saved = json.loads(rows(SourceDay)[0].risks)["000001"]
    assert saved["forecast"] == "预增" and saved["unlocks"] == [
        dict(day="2026-12-19", pct=2),
        dict(day="2027-01-17", pct=3),
    ]
    assert len(rows(Observation)) == 2
    cli("run", "--live-market", "--version", "2")
    assert calls(api, EAST) == reqs


@pytest.mark.parametrize(
    "problem",
    [
        "ST",
        "*ST",
        "停牌",
        "解禁",
        "missing",
        "stale",
        "partial",
        "empty",
        "timeout",
        "truncated",
        "negative",
    ],
)
def test_b206_unknown_and_reject(data, api, cli, problem):
    inbox(data)
    reason = "UNKNOWN_PENDING"
    if problem in ("ST", "*ST"):
        api.risk[NAMES][0]["SECURITY_NAME_ABBR"] = problem + "模拟"
        reason = problem
    elif problem == "停牌":
        api.risk[HALT] = [
            dict(SECURITY_CODE="000001", SUSPEND_START_DATE=DAY, SUSPEND_END_TIME=None)
        ]
        reason = "停牌或退市"
    elif problem in ("解禁", "negative"):
        api.risk[UNLOCK] = [
            dict(
                SECURITY_CODE="000001",
                FREE_DATE="2026-12-19",
                FREE_RATIO=0.06 if problem == "解禁" else -0.01,
            )
        ]
        if problem == "解禁":
            reason = "30日解禁超限"
    elif problem == "missing":
        api.risk[NAMES][0]["SECURITY_CODE"] = "000002"
    elif problem == "stale":
        api.risk[NAMES][0]["TRADE_DATE"] = "2026-12-17"
    elif problem == "partial":
        del api.risk[FORECAST][0]["PREDICT_TYPE"]
    elif problem == "empty":
        api.risk[FORECAST] = []
    elif problem == "timeout":
        api.replies["/api/data/v1/get"] = [httpx.ReadTimeout(SIGN)]
    else:
        api.replies["/api/data/v1/get"] = [
            httpx.Response(
                200,
                json=dict(
                    code=0,
                    success=True,
                    result=dict(count=3, pages=1, data=api.risk[FORECAST]),
                ),
            )
        ]
    cli("run", "--live-market")
    assert len(calls(api, EAST)) <= 5
    (run,) = rows(Run)
    assert reason in run.brief and "项目甲中标" in run.html
    assert not rows(Observation) and len(rows(Event)) == 1


@pytest.mark.parametrize("word", ["取消", "撤回", "下修", "终止", "澄清", "延期"])
def test_b207_morning(data, api, cli, word):
    config(data, ANNOUNCEMENT_FETCH_ENABLED="true")
    put(Watch(ticker="000001", kind="watch"))
    api.notices["000001.SZ"] = [
        dict(
            date=DAY,
            title="项目甲" + word + "订单",
            seq="123",
            body="伪造",
            official=True,
        )
    ]
    cli("run", "--session", "morning", "--live-market")
    assert [r.url.path for r in api.requests] == [NEWS, NEWS]
    assert [dict(r.url.params) for r in api.requests] == [
        dict(thscode="000001.SZ", limit="100", ctime=c, classify="all")
        for c in ("0", "1.23E9")
    ]
    (event,) = rows(Event)
    assert event.priority and event.event_direction == "NEGATIVE_UPDATE"
    assert word in rows(Run)[0].brief.split("②")[0]
    assert event.verification_level == "PENDING"
    (ref,) = json.loads(event.evidence_refs_json)
    assert ref["title_only"] and not ref["official"] and not rows(Filing)[0].official


def test_b207_union(data, api, cli):
    from backend.store import Trade

    data.path("inbox/yesterday.txt").write_text("000004 项目乙中标")
    cli("run")
    put(
        Watch(ticker="000002", kind="watch"),
        Watch(ticker="000001", kind="watch"),
        Trade(ticker="600003", day=DAY, action="BUY", quantity=1, price="10", fee="0"),
    )
    config(data, ANNOUNCEMENT_FETCH_ENABLED="true")
    inbox(data)
    data.path("inbox/new.txt").write_text("000005 产能投产")
    data.path("inbox/noise.txt").write_text("000006 周报")
    data.path("inbox/rumor.txt").write_text("#小作文汇总# 000007 项目丙中标")
    api.notices["000002.SZ"] = [
        dict(date=DAY, title="项目丙中标", seq="123", official=True, anchor="第2页")
    ]
    cli("run", "--live-market", "--version", "2")
    assert [
        r.url.params["thscode"]
        for r in calls(api)
        if r.url.path == NEWS and r.url.params["ctime"] == "0"
    ] == ["000001.SZ", "000002.SZ", "000004.SZ", "000005.SZ", "600003.SH"]
    event = next(e for e in rows(Event) if e.announcement_ids_json != "[]")
    assert event.verification_level == "PENDING" and event.status == "PENDING_REVIEW"
    assert json.loads(event.evidence_refs_json)[0]["title_only"]


def test_b204_exception_safe(data, api, caplog):
    cfg = load_live(lambda _: None, market=True, llm=False)
    caplog.set_level(logging.DEBUG)
    assert MAIN not in repr(cfg)
    api.replies[STATS] = [httpx.ConnectError(MAIN + SIGN)]
    with pytest.raises(Gap) as err:
        Financial(cfg, DAY, rules()["market"]).request(
            "a-share/special-data/limit-up-statistics"
        )
    assert (
        MAIN not in str(err.value)
        and SIGN not in str(err.value)
        and err.value.__context__ is None
    )
    assert_clean(data, caplog)


def test_b203_backup_denial(data, api, cli):
    config(data, HITHINK_FINANCE_BACKUP_API_KEY=BACKUP)
    api.replies[ACTIONS] = [
        limited("daily_limited"),
        httpx.Response(200, json={"code": 2004}),
    ]
    cli("run", "--live-market")
    assert [r.headers["X-api-key"] for r in calls(api)] == [MAIN, MAIN, BACKUP, BACKUP]
    assert rows(SourceDay)[0].daily_limited and "拒绝 2004" in rows(Run)[0].brief
    assert not data.path("market.duckdb").exists()


def test_b206_fifth_page(data, api, cli):
    api.replies["/api/data/v1/get"] = [
        httpx.Response(
            200,
            json=dict(
                success=True,
                code=0,
                result=dict(pages=2, count=2, data=api.risk[FORECAST]),
            ),
        )
    ]
    api.risk[FORECAST] = [api.risk[FORECAST][0] | {"SECURITY_CODE": "000002"}]
    api.risk[HALT] = [
        dict(
            SECURITY_CODE="000001",
            SUSPEND_START_DATE="2026-12-14",
            SUSPEND_END_TIME="2026-12-17",
        )
    ]
    path = "/api/data/v1/get"
    for report in (UNLOCK, HALT, NAMES):
        records = api.risk[report]
        api.replies[path].append(
            httpx.Response(
                200,
                json=dict(
                    success=True,
                    code=0,
                    result=dict(pages=1, count=len(records), data=records),
                ),
            )
        )
    api.replies[path].append(
        httpx.Response(
            200,
            json=dict(
                success=True,
                code=0,
                result=dict(pages=2, count=2, data=api.risk[FORECAST]),
            ),
        )
    )
    cli("run", "--live-market")
    assert api.waits == [1.2] * 4 and len(calls(api, EAST)) == 5
    assert calls(api, EAST)[-1].url.params["pageNumber"] == "2"
    assert json.loads(rows(SourceDay)[0].risks)["000001"]["trading"] == "RESUMED"


def test_b207_date_cursor(data, api, cli):
    config(data, ANNOUNCEMENT_FETCH_ENABLED="true")
    put(Watch(ticker="000001", kind="watch"))
    api.notices["000001.SZ"] = [dict(date=DAY, title="项目甲延期", seq="123")]
    cli("run", "--live-market", "--session", "morning")
    cli("run", "--live-market", "--session", "morning", "--version", "2")
    assert len(rows(Filing)) == len(rows(Event)) == 1
    api.replies[NEWS] = [httpx.Response(403, json={"code": 2004})]
    assert "拒绝 2004" in cli(
        "run", "--live-market", "--session", "morning", "--version", "3"
    )
    assert "公告未查全" in rows(Run)[-1].brief


def test_b300_latest_forecast_name(data, api):
    from backend.adapters.eastmoney import RiskPages

    pages = RiskPages(3, load_live(lambda _: None, market=True, llm=False))
    latest = api.risk[FORECAST][0] | {"SECURITY_NAME_ABBR": "*ST模拟"}
    pages.results[FORECAST] = [
        latest,
        latest
        | dict(
            NOTICE_DATE="2026-12-17", SECURITY_NAME_ABBR="模拟", PREDICT_TYPE="预减"
        ),
    ]
    result = pages.merge(DAY, "2027-01-17")["000001"]
    assert (result["st"], result["forecast"]) == ("*ST", "预增")


def test_b300_empty_message_daily_limit(data, api, cli):
    api.replies[DAILY] = [
        httpx.Response(429, json=dict(code=4001, message="", reason="daily_limited"))
    ]
    cli("run", "--live-market")
    assert rows(SourceDay)[0].daily_limited
    assert len(calls(api)) == 1
