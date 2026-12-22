import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

import pytest
from conftest import notice, put, rows
from fastapi.testclient import TestClient
from test_market import CLOCK, close, inputs
from test_sessions import next_batch

from backend.adapters.market import Gap, normalize, publish, read_market
from backend.adapters.ports import Ports, Settings
from backend.api import create_app
from backend.archive import backup, restore
from backend.cli import main
from backend.demo import DAY, bar, dates, market, risk
from backend.pipeline import execute
from backend.pipeline.batch import blocked_order
from backend.store import (
    Data,
    Event,
    Feedback,
    Health,
    Observation,
    Run,
    Settlement,
    Snapshot,
    SourceDay,
    Trade,
    rules,
)

BUY = dict(ticker="000001", action="BUY", day=DAY, quantity=100, price="10", fee="1")


@pytest.fixture
def client():
    with TestClient(create_app(), base_url="http://127.0.0.1:8765") as c:
        yield c


def run_path(run):
    return "/api/runs/" + run.run_id


def test_m201_local(client, data, monkeypatch):
    for host in ("0.0.0.0", "::1", "localhost", "127.0.0.2"):
        monkeypatch.setattr(sys, "argv", ["lonewolf", "web", "--host", host])
        with pytest.raises(SystemExit):
            main()
    monkeypatch.setattr(sys, "argv", ["lonewolf", "web"])
    with patch("uvicorn.run") as serve:
        main()
        assert serve.call_args.kwargs["host"] == "127.0.0.1"
    data.path("web/assets").mkdir(parents=True)
    data.path("web/index.html").write_text("<main></main>")
    data.path("web/assets/app.js").write_text("1")
    for path in ("/", "/assets/app.js", "/api/runs"):
        r = client.get(path)
        assert (
            r.status_code == 200
            and "script-src 'self'" in r.headers["content-security-policy"]
        )
        assert (
            "unsafe" not in r.headers["content-security-policy"]
            and "access-control-allow-origin" not in r.headers
        )
    for header in [{"origin": "https://invalid.local"}, {"host": "other"}]:
        assert client.get("/api/runs", headers=header).status_code == 403
    assert client.get("/workbench.sqlite").status_code == 404
    r = client.post("/api/trades", json={"price": "/private/tmp/SECRET"})
    assert r.status_code == 422 and "SECRET" not in r.text
    with patch("backend.api.portfolio", side_effect=RuntimeError("/tmp/secret")):
        r = client.get("/api/portfolio")
        assert (
            r.status_code == 503 and "/tmp" not in r.text and "Traceback" not in r.text
        )


def morning(version=1):
    now = CLOCK + timedelta(days=3, hours=-9)
    return execute(
        now=now,
        technical=True,
        session_type="morning",
        report_version=version,
        settings=Settings(announcements=True),
        ports=Ports(
            announcements=lambda t, c: (
                [
                    notice(title="取消项目甲中标订单", key=str(version))
                    | dict(published_at=now.isoformat())
                ]
                if t == "000001"
                else []
            )
        ),
    )


def test_m202_room(client):
    raw = market(DAY, n=25)
    raw["breadth"]["limit_down"] = 0
    ports = inputs(raw)
    ports.page.return_value["topics"][0]["text"] += "<script>123</script>"
    evening = close(ports)
    original = rows(Snapshot)[0].inputs
    saved = client.get(run_path(evening)).json()
    assert all(
        text in saved["brief"]
        for text in ["①", "②", "③", "④", "无跌停", "不构成任何投资建议"]
    )
    assert (
        saved["events"]
        and "anchor" in str(saved["events"])
        and "<script>" in str(saved)
    )
    assert client.post("/api/trades", json=BUY).is_success
    update = morning()
    latest = morning(2)
    assert [x["run_id"] for x in client.get("/api/runs").json()] == [
        latest.run_id,
        update.run_id,
        evening.run_id,
    ]
    assert "取消" in client.get(run_path(update)).json()["brief"]
    assert (
        client.get(run_path(evening)).json() == saved
        and rows(Snapshot)[0].inputs == original
    )


def test_m203_chart(client, data):
    raw = market(DAY, n=890)
    run = close(inputs(raw))
    url = run_path(run) + "/chart/000001"

    def read():
        return client.get(url).json()

    with ThreadPoolExecutor(2) as pool:
        future = pool.submit(read)
        raw["bars"][889] = bar(DAY, "000001", 106)
        with publish(data, normalize(raw, DAY, rules()), []):
            result = future.result(timeout=15)
    import duckdb

    with patch("duckdb.connect", wraps=duckdb.connect) as connect:
        native = read()
    assert connect.call_count == 1 and connect.call_args.kwargs["read_only"] is True
    with patch.dict(sys.modules, {"duckdb": None}):
        assert read() == native
    assert native["points"][-1]["close"] == 106
    assert result["points"][886]["ma888"] is None
    point = result["points"][887]
    assert [point[k] for k in ("ma20", "ma888", "lower", "upper")] == [
        100,
        100,
        95,
        pytest.approx(100 / 0.95),
    ]
    a = result["signals"][0]
    assert (
        a["day"] == DAY
        and a["atr_stop"] != a["structural_stop"]
        and a["state"].startswith("MA888_")
    )


def test_m204_book(client):
    raw = market(DAY, tuple(f"{i:06}" for i in range(1, 5)), n=25)
    for b in raw["bars"]:
        b.update(bar(b["trade_date"], b["ticker"]))
    run = close(inputs(raw))
    for i in range(1, 21):
        day = (CLOCK + timedelta(days=i)).date().isoformat()
        raw["index_daily"].append(
            dict(ticker="000300.SH", trade_date=day, open=100, close=102)
        )
        for t, status in zip(
            raw["universe"],
            ["NORMAL", "SUSPENDED", "DELISTED", "LIMIT_UP"],
            strict=True,
        ):
            raw["bars"].append(
                bar(day, t, status=status if i == 1 else "NORMAL", high=100, low=100)
            )
    next_batch(raw)
    url = run_path(run) + "/ledger"
    result = client.get(url).json()
    assert result["totals"]["A_picks"] == dict(total=4, missed=3, waiting=0, ratio=0.75)
    assert result["snapshot"]["rules_version"] == run.rules_version
    assert [w["valuation"] for w in result["pairs"][1]["A"]["windows"][:2]] == [
        "STALE",
        "VALUED",
    ]
    for pair in result["pairs"]:
        assert pair["group"] == "共同"
        for arm in ("A", "B"):
            assert [w["horizon"] for w in pair[arm]["windows"]] == [1, 3, 5, 10, 20]
    for track in ["close_metrics", "open_metrics"]:
        assert {"mfe", "mae", "excess", "drawdown", "path"} <= result["pairs"][0]["A"][
            "windows"
        ][0][track].keys()
    assert result["pairs"][1]["A"]["windows"][1]["close_metrics"]["path"] == "OBSERVED"
    for path in (
        url,
        run_path(run),
        "/api/observation",
        "/api/settlement",
        "/api/snapshot",
    ):
        assert client.delete(path).status_code in (404, 405)
        assert client.put(path, json={}).status_code in (404, 405)
    assert client.get(url).json() == result


def test_m205_positions(client):
    for change in [
        dict(event_id="0" * 32),
        dict(quantity=-1),
        dict(price="-1"),
        dict(fee=-1),
        dict(ticker="123456"),
        dict(action="SELL"),
        dict(quantity=True),
    ]:
        assert client.post("/api/trades", json=BUY | change).status_code == 422
    assert (
        client.post(
            "/api/import", json=[BUY, BUY | dict(action="SELL", quantity=101)]
        ).status_code
        == 422
    )
    assert rows(Trade) == []
    assert client.post("/api/import", json=[BUY, BUY | dict(price="12")]).is_success
    csv = "ticker,action,day,quantity,price,fee\n000001,SELL,2026-12-18,100,12,2\n000001,BONUS,2026-12-18,100,0,0\n000001,DIVIDEND,2026-12-18,0,0.1,0"
    p = client.post("/api/import", json=dict(csv=csv)).json()["positions"][0]
    assert (p["quantity"], p["cost"], p["average"], p["realized"]) == (
        200,
        "1081",
        "5.405",
        "97",
    )
    assert client.delete("/api/trades/1").status_code == 422
    assert client.put("/api/trades/2", json=BUY).is_success
    assert client.delete("/api/trades/5").is_success
    pos = client.post(
        "/api/trades", json=BUY | dict(action="SELL", quantity=200)
    ).json()["positions"][0]
    assert pos["quantity"] == 0 and pos["average"] is None and pos["cost"] == "0"
    assert client.get("/api/portfolio").json()["positions"] == [pos]
    assert client.post("/api/import", json={"path": "../file.csv"}).status_code == 422


def health(client, run):
    return client.post(run_path(run) + "/health", json={}).json()


@pytest.mark.parametrize(
    ("close_price", "alerts"),
    [(50, []), (48, ["atr_stop"]), (45, ["atr_stop", "structural_stop"])],
)
def test_m206_actions(client, close_price, alerts):
    raw = market(DAY, n=890)
    first = close(inputs(raw))
    event = next(o for o in rows(Observation) if o.ticker == "000001")
    assert client.post(
        "/api/trades", json=BUY | dict(event_id=event.event_id)
    ).is_success
    check = health(client, first)
    assert check == health(client, first) and len(rows(Health)) == 1
    assert health(client, morning())["items"][0]["alerts"][0] == "NEGATIVE_UPDATE"
    day = "2027-01-04"
    # Keep the original overdue assertion with eleven actual benchmark sessions.
    raw["index_daily"].extend(
        dict(trade_date=d, ticker="000300.SH", open=100, close=100)
        for d in dates(day, 11)
    )
    raw["bars"].extend([bar(day, "000001", close_price, factor=2), bar(day, "000002")])
    run = execute(
        now=CLOCK + timedelta(days=17),
        technical=True,
        ports=Ports(
            market=lambda d: dict(code=0, data=raw),
            risk_page=lambda a, b, i: (
                {
                    "000001": risk()
                    | dict(
                        st="*ST", trading="SUSPENDED", unlocks=[dict(day=b, pct=5.01)]
                    )
                }
                if i == 1
                else {}
            ),
        ),
    )
    item = health(client, run)["items"][0]
    assert item["age"] == 11
    assert item["stops"]["atr_stop"] == pytest.approx(event.atr_stop / 2)
    assert item["alerts"] == alerts + ["停牌或退市", "*ST", "解禁超限", "持仓超期"]


def test_m207_feedback(client):
    run = close(inputs(market(DAY, n=25)))
    vote = dict(
        run_id=run.run_id, event_id=rows(Event)[0].event_id, action="useful", seconds=12
    )

    def submit(**kw):
        return client.post("/api/feedback", json=vote | kw)

    assert submit().is_success and submit(action="noise").is_success
    assert submit(action="missed").status_code == 422
    assert submit(action="missed", detail="合成线索", seconds=23).is_success
    assert len(rows(Feedback)) == 2
    assert client.post("/api/trades", json=BUY).is_success
    assert submit(run_id=morning().run_id).status_code == 422
    assert client.get("/api/stats", params={"run_id": run.run_id}).json() == json.loads(
        subprocess.check_output(["lonewolf", "stats", "--run-id", run.run_id])
    )
    stats = client.get("/api/stats").json()
    assert stats == json.loads(subprocess.check_output(["lonewolf", "stats"]))
    assert (
        stats[DAY]["seconds"] == 23
        and stats[DAY]["missed"] == 1
        and stats[DAY]["noise"] == 0
    )


def test_m208_restore(client, data, tmp_path, monkeypatch):
    first = close(inputs(market(DAY, n=25)))
    assert client.post("/api/trades", json=BUY).is_success
    next_batch(market("2026-12-21", n=26))
    health(client, first)
    dest = tmp_path / "new"
    dest.mkdir()
    manifest = json.loads(subprocess.check_output(["lonewolf", "backup", "safe"]))
    assert manifest == json.loads(
        subprocess.check_output(["lonewolf", "restore", "safe", str(dest)])
    )
    tables = [Run, Snapshot, Observation, Settlement, Trade, Health]
    before = [rows(t) for t in tables]
    assert all(before)
    monkeypatch.setenv("LONEWOLF_DATA_DIR", str(dest))
    assert [rows(t) for t in tables] == before
    assert read_market(data) == read_market(Data())
    for run in before[0]:
        assert (
            Data().path(f"reports/{run.run_id}.html").read_bytes() == run.html.encode()
        )
    with pytest.raises(ValueError):
        restore(data, "safe", dest)
    data.path("backups/safe/market.duckdb").write_bytes(b"damaged")
    with pytest.raises(ValueError):
        restore(data, "safe", tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


def test_m208_paths(data, tmp_path):
    (tmp_path / "alias").symlink_to(tmp_path)
    (tmp_path / "tree/.git").mkdir(parents=True)
    backup(data, "safe")
    for name in ("../bad", "/etc", "SynologyDrive"):
        with pytest.raises(ValueError):
            backup(data, name)
    for target in (
        "relative",
        tmp_path / "../new",
        tmp_path / "alias/new",
        tmp_path / "tree/new",
        data.root / "new",
        tmp_path / "SynologyDrive/new",
    ):
        with pytest.raises(ValueError):
            restore(data, "safe", target)
    data.path("backups/safe/reports/link").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        restore(data, "safe", tmp_path / "new")


def test_m210_followups(data):
    raw = market(DAY, ("920001", "900001"), 25)
    with publish(data, normalize(raw, DAY, rules()), []) as result:
        assert {x["ticker"]: x["exchange_code"] for x in result["v_symbol"]} == {
            "920001": "BJ",
            "900001": "SH",
        }
    raw["breadth"]["limit_up"] = 10**500
    with pytest.raises(Gap):
        normalize(raw, DAY, rules())
    events = [
        Event(priority=p, verification_level=v, signal_score=score)
        for p, v, score in [
            (False, "CROSS_VERIFIED", 99),
            (True, "CROSS_VERIFIED", 60),
            (False, "VERIFIED_FILING", 75),
        ]
    ]
    assert sorted(events, key=blocked_order) == [events[1], events[2], events[0]]


def test_m204_pair_projection(client):
    run = Run(
        run_date=DAY,
        cutoff=CLOCK.isoformat(),
        session_type="close",
        report_version=1,
        rules_version="historic",
    )
    put(Run(**run.model_dump()))
    for i, (a, b) in enumerate(
        [("PICK", "EDGE"), ("BLOCKED", "PICK"), ("DUPLICATE", "DUPLICATE")], 1
    ):
        ticker = f"{i:06}"
        event = Event(
            run_id=run.run_id,
            rules_version="historic",
            created_at=run.cutoff,
            cluster_key=ticker,
            event_direction="POSITIVE",
            category="major_order",
            tickers_json=json.dumps([ticker]),
            fact_summary="合成",
            verification_level="CROSS_VERIFIED",
            independent_source_count=2,
            source_count=2,
            source_keys_json="[]",
            topic_ids_json="[]",
            announcement_ids_json="[]",
            evidence_refs_json="[]",
            signal_score=70,
            status="RESEARCHED",
        )
        put(Event(**event.model_dump()))
        for arm, pool in zip("AB", (a, b), strict=True):
            put(
                Observation(
                    run_id=run.run_id,
                    event_id=event.event_id,
                    ticker=ticker,
                    arm=arm,
                    day=DAY,
                    pool=pool,
                    reasons="[]",
                    state="DISABLED",
                    signal_score=70,
                    ma888_bonus=0,
                    total_score=70,
                    atr_stop=90,
                    signal_close=100,
                    terms="{}",
                )
            )
    result = client.get(run_path(run) + "/ledger").json()
    assert [(p["group"], p["A"]["pool"], p["B"]["pool"]) for p in result["pairs"]] == [
        ("仅A", "PICK", "EDGE"),
        ("仅B", "BLOCKED", "PICK"),
        ("反事实", "DUPLICATE", "DUPLICATE"),
    ]


def test_m204_distinct_paths(client):
    raw = market(DAY, ("000001",), 25)
    raw["bars"][-1] = bar(DAY, "000001")
    run = close(inputs(raw))
    for i in range(1, 6):
        d = (CLOCK + timedelta(days=i)).date().isoformat()
        raw["index_daily"].append(
            dict(ticker="000300.SH", trade_date=d, open=100, close=100)
        )
        raw["bars"].append(
            bar(d, "000001", open=110, high=111, low=93)
            if i == 1
            else bar(d, "000001", status="SUSPENDED" if i in (2, 5) else "NORMAL")
        )
    next_batch(raw)
    a = client.get(run_path(run) + "/ledger").json()["pairs"][0]["A"]
    one, three, five = a["windows"]
    assert a["execution"] == one["status"] == "OPEN"
    assert one["close_metrics"]["path"] == "PATH_UNKNOWN"
    assert one["open_metrics"]["path"] == "OBSERVED"
    assert three["valuation"] == "VALUED" and three["close_metrics"]["change"] == 0
    assert five["valuation"] == "STALE" and five["close_metrics"] is None


@pytest.mark.parametrize("session_type", ["close", "morning"])
def test_m206_standalone_announcement(client, session_type):
    for ticker in ["000001", "000002"]:
        assert client.post("/api/trades", json=BUY | dict(ticker=ticker)).is_success
    now = CLOCK + timedelta(days=3, hours=-9 if session_type == "morning" else 0)
    run = execute(
        now=now,
        technical=True,
        session_type=session_type,
        settings=Settings(announcements=True),
        ports=Ports(
            announcements=lambda t, c: (
                [
                    notice(code=t, title="终止项目甲订单")
                    | dict(published_at=now.isoformat())
                ]
                if t == "000002"
                else []
            )
        ),
    )
    first, other = health(client, run)["items"]
    assert first["ticker"] == "000002" and first["alerts"][0] == "NEGATIVE_UPDATE"
    assert rows(Event)[0].priority and not other["negative"]


def test_m201_security(client, data, tmp_path):
    data.path("web/assets").mkdir(parents=True)
    unsafe = tmp_path / "secret"
    unsafe.write_text("PRIVATE")
    data.path("web/assets/bad.js").symlink_to(unsafe)
    r = client.get("/assets/bad.js")
    assert r.status_code == 422 and "PRIVATE" not in r.text
    assert client.get("/assets/%2E%2E%2Fworkbench.sqlite").status_code == 404
    assert (
        client.post(
            "/api/trades", json=BUY, headers={"origin": "http://127.0.0.1:8888"}
        ).status_code
        == 403
    )
    data.path("workbench.sqlite-wal").symlink_to(unsafe)
    assert client.get("/api/runs").status_code == 422
    with pytest.raises(ValueError):
        backup(data, "bad")


def test_m208_tamper(data, tmp_path):
    backup(data, "safe")
    manifest = data.path("backups/safe/manifest.json")
    payload = json.loads(manifest.read_text())
    for bad in [
        payload | {"version": "unknown"},
        payload | {"sha256": payload["sha256"] | {"../outside": "bad"}},
    ]:
        manifest.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            restore(data, "safe", tmp_path / "new")
    assert not (tmp_path / "outside").exists()


# M2 re-review. The database is synthetic, the requests use the actual ASGI routes.
def sample_run(day=DAY, session_type="close"):
    run = Run(
        run_date=day,
        cutoff=day
        + ("T17:30:00+08:00" if session_type == "close" else "T08:30:00+08:00"),
        session_type=session_type,
        report_version=1,
        rules_version="test",
    )
    put(Run(**run.model_dump()))
    return run


def synthetic_event(run, direction):
    event = Event(
        run_id=run.run_id,
        rules_version="test",
        created_at=run.cutoff,
        cluster_key="000002",
        event_direction=direction,
        category="major_order",
        tickers_json='["000002"]',
        fact_summary="订单取消" if direction == "NEGATIVE_UPDATE" else "订单",
        verification_level="VERIFIED_FILING",
        independent_source_count=1,
        source_count=1,
        source_keys_json="[]",
        topic_ids_json="[]",
        announcement_ids_json="[]",
        evidence_refs_json="[]",
        signal_score=90,
        status="RESEARCHED",
    )
    put(Event(**event.model_dump()))
    return event.event_id


def linked_buy(day, price=100, atr=92, structural=95):
    run = sample_run(day)
    event_id = synthetic_event(run, "POSITIVE")
    put(
        Observation(
            run_id=run.run_id,
            event_id=event_id,
            ticker="000002",
            arm="A",
            day=day,
            pool="PICK",
            reasons="[]",
            state="MA888_APPROACHING",
            signal_score=90,
            ma888_bonus=10,
            total_score=100,
            atr_stop=atr,
            structural_stop=structural,
            signal_close=price,
            terms="{}",
        )
    )
    return BUY | dict(ticker="000002", event_id=event_id, day=day)


def watch_risk():
    return risk() | dict(
        st="*ST", trading="SUSPENDED", unlocks=[dict(day="2026-12-25", pct=8)]
    )


def publish_prices(data, raw):
    with publish(data, normalize(raw, DAY, rules()), []):
        pass


@pytest.mark.parametrize("mode", ["add", "import", "link", "delete"])
def test_m206_review_revise(client, data, mode):
    trade = linked_buy("2026-12-17")
    run = sample_run()
    synthetic_event(run, "NEGATIVE_UPDATE")
    put(SourceDay(day=DAY, risks=json.dumps({"000002": watch_risk()})))
    raw = market(DAY, n=25)
    raw["bars"][-1] = bar(DAY, "000002", 40, factor=2)
    publish_prices(data, raw)
    if mode == "import":
        assert client.post("/api/trades", json=BUY).is_success
    if mode in ("link", "delete"):
        assert client.post("/api/trades", json=trade | dict(event_id=None)).is_success
    before = health(client, run)["items"]
    assert len(before) == (0 if mode == "add" else 1)
    if mode == "delete":
        assert client.delete("/api/trades/1").is_success
        assert health(client, run)["items"] == []
        return
    if mode == "import":
        res = client.post("/api/import", json=[trade])
    elif mode == "link":
        assert "无可比信号止损" in before[0]["alerts"]
        res = client.put("/api/trades/1", json=trade)
    else:
        res = client.post("/api/trades", json=trade)
    assert res.is_success
    items = health(client, run)["items"]
    assert [p["ticker"] for p in items] == (
        ["000002", "000001"] if mode == "import" else ["000002"]
    )
    assert items[0]["negative"][0]["text"] == "订单取消"
    assert items[0]["alerts"] == [
        "NEGATIVE_UPDATE",
        "atr_stop",
        "structural_stop",
        "停牌或退市",
        "*ST",
        "解禁超限",
    ]
    assert len(rows(Health)) == 1


def forbid_health_writes(data):
    with data.engine.begin() as db:
        for op in ("insert", "update", "delete"):
            db.exec_driver_sql(
                f"create trigger forbid_{op} before {op} on health begin select raise(abort,'unexpected write'); end"
            )


def test_m206_review_no_write(client, data):
    run = sample_run()
    assert client.post("/api/trades", json=BUY).is_success
    one = health(client, run)
    forbid_health_writes(data)
    assert client.post("/api/trades", json=BUY | dict(day="2026-12-21")).is_success
    assert client.put(
        "/api/trades/1", json=BUY | dict(price="10.00", fee="1.00")
    ).is_success
    assert health(client, run) == one and len(rows(Health)) == 1
    assert len(rows(Health)[0].input_fingerprint) == 64


def test_m206_review_risk_coverage(client, data):
    run = sample_run()
    assert client.post("/api/trades", json=BUY).is_success
    cached = {"000001": watch_risk()}
    put(SourceDay(day="2026-12-17", risks=json.dumps(cached)))
    first = health(client, run)["items"][0]
    assert first["risk_day"] == "2026-12-17" and "风险数据待核" in first["alerts"]
    put(SourceDay(day=DAY, risks=json.dumps(cached)))
    updated = health(client, run)["items"][0]
    assert updated["risk_day"] == DAY and "风险数据待核" not in updated["alerts"]
    assert "*ST" in updated["alerts"]
    with data.engine.begin() as db:
        db.exec_driver_sql("update sourceday set risks=null where day=?", (DAY,))
    assert health(client, run)["items"] == [first]


def test_m206_review_reprice_stops(client, data):
    trade = linked_buy("2026-12-17")
    run = sample_run()
    assert client.post("/api/trades", json=trade).is_success
    raw = market(DAY, n=25)
    raw["bars"][-1] = bar(DAY, "000002", 47, factor=2)
    publish_prices(data, raw)
    one = health(client, run)["items"][0]
    assert one["stops"]["atr_stop"] == 46 and one["alerts"] == [
        "structural_stop",
        "风险数据待核",
    ]
    raw["bars"][-2]["factor"] = 1.1
    publish_prices(data, raw)
    two = health(client, run)["items"][0]
    assert two["close"] == one["close"] == 47
    assert two["stops"]["atr_stop"] == pytest.approx(50.6)
    assert two["alerts"] == ["atr_stop", "structural_stop", "风险数据待核"]


@pytest.mark.parametrize("part", ["risk", "price", "factor", "calendar"])
def test_m206_review_changes(client, data, part):
    run = sample_run()
    raw = market(DAY, n=25)
    missing = raw["index_daily"].pop(-2)
    publish_prices(data, raw)
    assert client.post("/api/trades", json=BUY | dict(day="2026-12-16")).is_success
    put(SourceDay(day=DAY, risks=json.dumps({"000001": risk()})))
    one = health(client, run)["items"][0]
    saved = rows(Health)[0]
    if part == "risk":
        with data.engine.begin() as db:
            db.exec_driver_sql(
                "update sourceday set risks=?", (json.dumps({"000001": watch_risk()}),)
            )
    else:
        if part == "calendar":
            raw["index_daily"].insert(-1, missing)
        elif part == "price":
            raw["bars"][24] = bar(DAY, "000001", 107)
        else:
            for b in raw["bars"]:
                b["factor"] = 2
        publish_prices(data, raw)
    two = health(client, run)["items"][0]
    if part == "risk":
        assert one["alerts"] == ["无可比信号止损"]
        assert two["alerts"] == ["无可比信号止损", "停牌或退市", "*ST", "解禁超限"]
    elif part == "calendar":
        assert (one["age"], two["age"]) == (1, 2)
    elif part == "price":
        assert (one["close"], two["close"]) == (102, 107)
    else:
        assert one == two
    assert saved.input_fingerprint != rows(Health)[0].input_fingerprint
    forbid_health_writes(data)
    assert health(client, run)["items"] == [two]


@pytest.mark.parametrize(
    ("count", "session_type", "expected"),
    [
        (0, "close", 0),
        (2, "close", 2),
        (10, "close", 10),
        (11, "close", 11),
        (11, "morning", 10),
        (12, "morning", 11),
    ],
)
def test_m206_review_calendar(client, data, count, session_type, expected):
    run = sample_run(session_type=session_type)
    raw = market(DAY, n=45)
    since = dates(DAY, count + 1)[0]
    if count == 2:
        since = "2026-12-01"
        for row in raw["index_daily"]:
            if since < row["trade_date"] < "2026-12-17":
                row["ticker"] = "000905.SH"
    publish_prices(data, raw)
    assert client.post("/api/trades", json=BUY | dict(day=since)).is_success
    item = health(client, run)["items"][0]
    assert item["age"] == expected
    assert ("持仓超期" in item["alerts"]) == (expected > 10)


@pytest.mark.parametrize("gap", ["absent", "start", "end"])
def test_m206_review_recovery(client, data, gap):
    run = sample_run(session_type="morning")
    assert client.post("/api/trades", json=BUY | dict(day="2026-11-02")).is_success
    put(SourceDay(day=DAY, risks=json.dumps({"000001": watch_risk()})))
    if gap != "absent":
        end = "2026-12-17" if gap == "end" else DAY
        raw = market(end, n=45 if gap == "end" else 25)
        with publish(data, normalize(raw, end, rules()), []):
            pass
    item = health(client, run)["items"][0]
    assert item["age"] is None and "行情待核" in item["alerts"]
    assert "持仓超期" not in item["alerts"] and "*ST" in item["alerts"]
    publish_prices(data, market(DAY, n=45))
    updated = health(client, run)["items"][0]
    assert updated["age"] == 33 and "持仓超期" in updated["alerts"]
    assert "行情待核" not in updated["alerts"]


@pytest.mark.parametrize("boundary", [1, 2])
def test_m206_review_decimal(client, data, boundary):
    trade = linked_buy("2026-12-17", 11, 1, 2)
    run = sample_run()
    assert client.post("/api/trades", json=trade).is_success
    raw = market(DAY, n=25)
    raw["bars"][-2] = bar("2026-12-17", "000002", 11)
    # Both rounded doubles lie just ABOVE the exact 1/11 or 2/11 stop.
    raw["bars"][-1] = bar(DAY, "000002", boundary / 11, low=0.01, factor=11)
    publish_prices(data, raw)
    item = health(client, run)["items"][0]
    assert item["alerts"] == (
        ["风险数据待核"] if boundary == 2 else ["structural_stop", "风险数据待核"]
    )


def test_m206_review_legacy(data, tmp_path, monkeypatch):
    run = close(inputs(market(DAY, n=25)))
    frozen = rows(Snapshot)[0].inputs
    with data.engine.begin() as db:
        db.exec_driver_sql("drop table health")
        db.exec_driver_sql(
            "create table health(run_id varchar primary key references pipeline_runs(run_id),result varchar not null)"
        )
        db.exec_driver_sql(
            "insert into health values (?,?)", (run.run_id, '{"obsolete":true}')
        )
    backup(data, "old")
    dest = tmp_path / "restored"
    restore(data, "old", dest)
    for root in (data.root, dest):
        monkeypatch.setenv("LONEWOLF_DATA_DIR", str(root))
        with TestClient(create_app(), base_url="http://127.0.0.1:8765") as c:
            before = (root / "workbench.sqlite").read_bytes()
            assert c.get(run_path(run) + "/health").json() is None
            assert (root / "workbench.sqlite").read_bytes() == before
            assert health(c, run)["items"] == []
            with Data().engine.connect() as db:
                assert "input_fingerprint" in {
                    col[1] for col in db.exec_driver_sql("pragma table_info(health)")
                }
            assert health(c, run)["items"] == []
            assert len(rows(Health)[0].input_fingerprint) == 64
            assert rows(Snapshot)[0].inputs == frozen
            with Data().engine.connect() as db:
                assert (
                    db.exec_driver_sql(
                        "select count(*) from sqlite_master where name in ('freeze_snapshot_delete','freeze_snapshot_update')"
                    ).scalar()
                    == 2
                )
            forbid_health_writes(Data())
            assert health(c, run)["items"] == []


def test_m201_review_json(client):
    assert (
        client.post(
            "/api/trades",
            json=BUY,
            headers={"Content-Type": "Application/JSON ; charset=UTF-8"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/trades",
            json=BUY,
            headers={"Content-Type": "text/plain; charset=UTF-8"},
        ).status_code
        == 422
    )


def test_m208_review_destination(data, tmp_path):
    backup(data, "valid")
    for name in ("directory", "file"):
        target = tmp_path / name
        if name == "directory":
            target.mkdir()
            (target / "keep").write_text("keep")
        else:
            target.write_text("keep")
        with pytest.raises(ValueError):
            restore(data, "valid", target)
        assert (target / "keep" if target.is_dir() else target).read_text() == "keep"
