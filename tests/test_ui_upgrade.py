"""Read projections and static rendering against synthetic inputs only."""

import json
import sqlite3
from pathlib import Path

import pytest
from conftest import batch, notice, post, put, rows
from fastapi.testclient import TestClient
from sqlmodel import Session
from test_market import close, inputs

from backend.adapters.ports import Ports
from backend.api import CSP, authorize, create_app
from backend.demo import DAY, market
from backend.stock_names import resolve
from backend.store import Event, Filing, StockName, Usage, dump


def client():
    return TestClient(create_app(), base_url="http://127.0.0.1")


@pytest.mark.parametrize(
    "mode,market_enabled,title",
    [
        ("demo", True, "离线演示"),
        ("live", False, "真实数据 · 星球 + DeepSeek"),
        ("live", True, "真实数据 · 全量三源"),
    ],
)
def test_ui02_modes_and_exact_usage(data, mode, market_enabled, title):
    run = batch(
        post("event", "模拟银行(000001) 项目甲中标"),
        post("noise", "普通消息"),
    )
    with Session(data.engine) as session:
        persisted = session.get(type(run), run.run_id)
        coverage = json.loads(persisted.coverage_json)
        coverage["display"].update(
            mode=mode,
            zsxq=True,
            model="DeepSeek" if mode == "live" else None,
            market=market_enabled,
            market_as_of=DAY if market_enabled else None,
            usage_day="2026-12-21",
            budget_cny="10.01",
        )
        persisted.coverage_json = dump(coverage)
        session.add(persisted)
        session.commit()
    charges = [
        Usage(
            run_id=run.run_id,
            day="2026-12-21",
            exact_cny="0.100000000000000000003",
            cost_cny=0.1,
            item="event",
            stage="deep",
            model="合成",
            status="OK",
        ),
        Usage(
            day="2026-12-21",
            exact_cny="0.000000000000000000002",
            cost_cny=0.0,
            item="probe",
            stage="fast",
            model="合成",
            status="OK",
        ),
        Usage(
            day="2026-12-20",
            cost_cny=9.0,
            item="other",
            stage="fast",
            model="合成",
            status="OK",
        ),
    ]
    put(*charges)
    with client() as web:
        run_item = web.get("/api/runs").json()[0]
        assert run_item["mode_label"] == title
        response = web.get("/api/runs/" + run.run_id)
        assert response.headers["content-security-policy"] == CSP
        view = response.json()
    assert {
        key: view["summary"][key]
        for key in (
            "inputs",
            "noise",
            "noise_rate",
            "mode_label",
            "market_as_of",
            "run_cost_cny",
            "day_cost_cny",
            "remaining_cny",
            "budget_cny",
        )
    } == {
        "inputs": 2,
        "noise": 1,
        "noise_rate": 0.5,
        "mode_label": title,
        "market_as_of": DAY if market_enabled else None,
        "run_cost_cny": "0.100000000000000000003",
        "day_cost_cny": "0.100000000000000000005",
        "budget_cny": "10.01",
        "remaining_cny": "9.909999999999999999995",
    }
    assert all(
        {
            "reason",
            "refs",
            "broker_org",
            "analyst_team",
            "credibility_tag",
            "scores",
            "source_channel",
        }
        <= d.keys()
        for d in view["decisions"]
    )


def test_ui03_names_priority_and_batch_scope(data):
    run = batch(post("event", "合成名称(000001) 项目甲中标"))
    later = batch(post("another", "其他公司(000001) 项目乙中标"), version=2)
    put(
        Filing(
            announcement_id="public-simulation",
            run_id=run.run_id,
            ticker="000002",
            title="模拟公司（000002）拟召开股东大会",
            published_at=run.cutoff,
            fetched_at=run.cutoff,
        )
    )
    with Session(data.engine) as s:
        assert resolve(s, ["000001", "000002", "999999"], run) == {
            "000001": "合成名称",
            "000002": "模拟公司",
        }
        assert resolve(s, ["000001"], later) == {"000001": "其他公司"}
    put(
        StockName(ticker="000001", day=run.run_date, name="官方简称"),
        StockName(ticker="000001", day="2026-12-30", name="未来简称"),
    )
    with Session(data.engine) as s:
        assert resolve(s, ["000001"], run) == {"000001": "官方简称"}
        assert resolve(s, ["000001"]) == {"000001": "未来简称"}


def test_ui03_packaged_snapshot_has_three_markets(data):
    with Session(data.engine) as s:
        assert resolve(
            s, ["000001", "300750", "600519", "688981", "920000", "999999"]
        ) == {
            "000001": "平安银行",
            "300750": "宁德时代",
            "600519": "贵州茅台",
            "688981": "中芯国际",
            "920000": "安徽凤凰",
        }
    names = json.loads(
        (
            Path(__file__).resolve().parents[1] / "backend" / "stock_names.json"
        ).read_text()
    )
    assert len(names) == 5563
    assert sum(code.startswith("60") or code.startswith("68") for code in names) == 2311
    assert sum(code.startswith(("00", "30")) for code in names) == 2905
    assert sum(code.startswith("920") for code in names) == 347


def test_ui04_static_structured_report_and_safe_evidence():
    run = batch(
        post("a", "模拟证券 甲组 000001 项目甲中标"),
        post("b", "浙商新兴产业 000001 项目甲中标"),
        post("c", "模拟证券 甲组 000001 项目甲终止 <script>alert(1)</script>"),
    )
    assert "导出反馈 JSON" in run.html
    assert all(
        word not in run.html
        for word in (
            "PENDING_REVIEW",
            "NEGATIVE_UPDATE",
            "REJECT_BELOW_MA888",
            '["',
            "&quot;]",
            "<script>alert(1)</script>",
            "'unsafe-inline'",
        )
    )
    assert "采集缺口与待核" in run.html
    assert "证伪条件" in run.html


def test_ui06_chart_projections_keep_units():
    run = close(inputs(market(DAY, n=25)))
    path = f"/api/runs/{run.run_id}"
    with client() as web:
        body = web.get(path + "/chart/000001").json()
        assert body["points"][-1]["volume"] == market(DAY, n=25)["bars"][-2]["volume"]
        assert body["points"][-1]["amount_wan"] == 10000
        assert body["events"] and all("000001" in e["tickers"] for e in body["events"])
        assert {"picks", "mentioned", "holdings"} == body["candidates"].keys()
        assert web.get(path + "/chart/999999").json()["ticker_name"] is None
        ledger = web.get(path + "/ledger").json()
        assert "ticker_names" in ledger
        assert (
            ledger["pending_settlements"]["A_picks"]
            == ledger["totals"]["A_picks"]["total"]
        )
        assert "ticker_names" in web.get("/api/portfolio").json()


def test_ui01_no_web_startup_writes_and_three_table_whitelist(
    data, tmp_path, monkeypatch
):
    target = tmp_path / "absent"
    monkeypatch.setenv("LONEWOLF_DATA_DIR", str(target))
    with client():
        assert not target.exists()
    for action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
        for table in ("trade", "health", "user_feedback"):
            assert authorize(action, table) == sqlite3.SQLITE_OK
        for table in ("stock_names", "pipeline_runs", "snapshot", "llm_usage_log"):
            assert authorize(action, table) == sqlite3.SQLITE_DENY
    assert not Path(target).exists()


@pytest.mark.parametrize("with_filing", [False, True])
def test_ui04_attribution_and_original_facts_are_distinct(with_filing):
    teams = ["东吴电新", "浙商新兴产业"]
    if with_filing:
        teams.append("天风医药杨松团队")
    run = batch(
        *(post(i, f"{team} 000001 项目甲中标") for i, team in enumerate(teams)),
        announcements=with_filing,
        ports=Ports(announcements=lambda *_: [notice(), notice()]),
    )
    (event,) = rows(Event)
    level = "VERIFIED_FILING" if with_filing else "CROSS_VERIFIED"
    basis = "按公告编号去重" if with_filing else "暂无公告编号，按合并事件记 1"
    assert (event.source_count, event.independent_source_count) == (len(teams), 1)
    assert event.verification_level == level
    path = f"/api/runs/{run.run_id}"
    with client() as web:
        room = web.get(path).json()["events"]
        chart = web.get(path + "/chart/000001").json()["events"]
    assert room == chart
    (projection,) = room
    assert (
        projection["source_count"],
        projection["independent_source_count"],
        projection["original_fact_count"],
        projection["original_fact_basis"],
        projection["verification_level"],
    ) == (len(teams), 1, 1, basis, level)
    assert f"署名信源 {len(teams)} 组" in run.html
    assert f"原始事实计数 1（{basis}）" in run.html
    assert "独立信源" not in run.html
