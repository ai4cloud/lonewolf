import json
import subprocess
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from conftest import notice, put, rows
from test_market import CLOCK, close, inputs

from backend.adapters.market import Gap, normalize, publish, read_market
from backend.adapters.ports import Ports, Settings
from backend.demo import DAY, bar, market
from backend.pipeline import execute
from backend.pipeline.report import DISCLAIMER
from backend.store import Observation, Run, Settlement, Snapshot, Watch, rules


def clock(day):
    return datetime.fromisoformat(day + "T17:30:00+08:00")


def next_batch(raw, **kwargs):
    return execute(
        now=clock(raw["bars"][-1]["trade_date"]),
        technical=True,
        ports=Ports(market=lambda d: dict(code=0, data=raw)),
        **kwargs,
    )


def test_m1b10_rolling_and_actions():
    tickers = tuple(f"{i:06}" for i in range(1, 7))
    raw = market(DAY, tickers, n=25)
    for b in raw["bars"]:
        b.update(bar(b["trade_date"], b["ticker"]))
    close(inputs(raw))
    frozen = rows(Snapshot)[0].inputs
    assert len(rows(Observation)) == 12 and not rows(Settlement)
    for i in range(1, 21):
        d = (CLOCK + timedelta(days=i + 2 + 2 * ((i - 1) // 5))).date().isoformat()
        raw["index_daily"].append(
            dict(trade_date=d, ticker="000300.SH", open=105, close=110)
        )
        for t in tickers:
            x = bar(d, t, 120 if i == 1 else 105, open=109 if i == 1 else 105, low=104)
            if t == "000002" and i == 1:
                x.update(status="SUSPENDED")
            if t == "000003" and i == 1:
                x.update(status="LIMIT_UP", open=120, low=120, high=120)
            if t == "000004":
                x.update(status="DELISTED")
            if t == "000005":
                x.update(bar(d, t, 55, open=52, low=51, factor=2))
            if t == "000006" and i == 1:
                x.update(high=130, low=89)
            raw["bars"].append(x)
        if i == 1:
            run = next_batch(raw | {"validate": False})
            assert "暂停技术精选和结算" in run.brief and not rows(Settlement)
            next_batch(raw, report_version=2)
            assert len(rows(Settlement)) == 12
    next_batch(raw)
    assert rows(Snapshot)[0].inputs == frozen
    obs = {o.ticker: o for o in rows(Observation) if o.arm == "A"}
    assert obs["000001"].signal_close == 100 and obs["000001"].next_open == 109
    assert [obs[t].execution for t in tickers[1:4]] == [
        "SUSPENDED",
        "LIMIT_UP",
        "DELISTED",
    ]
    assert all(obs[t].next_open is None for t in tickers[1:4])
    assert len(rows(Settlement)) == 60
    by = {(s.event_id, s.horizon): s for s in rows(Settlement) if s.arm == "A"}
    assert {h for _, h in by} == {1, 3, 5, 10, 20}
    for t in tickers[1:4]:
        item = by[obs[t].event_id, 1]
        assert item.status == obs[t].execution and json.loads(item.open_metrics) is None
    s = by[obs["000001"].event_id, 3]
    c, o = json.loads(s.close_metrics), json.loads(s.open_metrics)
    assert c["drawdown"] == pytest.approx(0.125)
    assert c["excess"] == pytest.approx(-0.05) and o["excess"] == pytest.approx(
        105 / 109 - 110 / 105
    )
    assert c["mfe"] == pytest.approx(0.21) and o["mae"] == pytest.approx(104 / 109 - 1)
    action = by[obs["000005"].event_id, 1]
    assert obs["000005"].signal_close == 100 and obs["000005"].next_open == 52
    assert json.loads(action.close_metrics)["change"] == pytest.approx(0.1)
    assert json.loads(action.open_metrics)["change"] == pytest.approx(55 / 52 - 1)
    dual = by[obs["000006"].event_id, 1]
    assert dual.status == obs["000006"].execution == "OPEN"
    assert (
        json.loads(dual.close_metrics)["path"]
        == json.loads(dual.open_metrics)["path"]
        == "PATH_UNKNOWN"
    )
    assert json.loads(by[obs["000002"].event_id, 3].close_metrics)[
        "change"
    ] == pytest.approx(0.05)


def test_m1b11_morning(data):
    raw = market(DAY, n=25)
    ports = inputs(raw)
    ports.notify = Mock()
    cfg = Settings(zsxq=True, channel="telegram", target="123")
    with pytest.raises(ValueError):
        execute(now=CLOCK - timedelta(seconds=1), technical=True, ports=ports)
    evening = execute(now=CLOCK, technical=True, ports=ports, settings=cfg)
    assert (
        execute(now=CLOCK, technical=True, ports=ports, settings=cfg).run_id
        == evening.run_id
    )
    assert ports.notify.call_count == 1 and ports.market.call_count == 1
    saved = rows(Snapshot)[0].inputs
    file = data.path(f"reports/{evening.run_id}.html")
    original = file.read_bytes()
    morning = CLOCK + timedelta(days=3, hours=-9)
    put(Watch(ticker="000001", kind="watch"))

    def run(at, version=1):
        return execute(
            now=at,
            technical=True,
            ports=ports,
            settings=Settings(announcements=True, channel="telegram", target="123"),
            session_type="morning",
            report_version=version,
        )

    with pytest.raises(ValueError):
        run(morning - timedelta(seconds=1))
    ports.announcements = lambda *_: []
    assert run(morning) is None and len(rows(Run)) == 1 and ports.notify.call_count == 1
    ports.announcements = lambda t, c: (
        [notice(title="取消项目甲中标订单") | dict(published_at=morning.isoformat())]
        if t == "000001"
        else []
    )
    update = run(morning)
    assert "取消" in update.brief and run(morning).run_id == update.run_id
    assert run(morning, 2) is None
    ports.announcements = lambda t, c: (
        [
            notice(title="撤回项目甲中标订单", key="X")
            | dict(published_at=morning.isoformat())
        ]
        if t == "000001"
        else []
    )
    assert "MISSED_OPEN" in run(morning + timedelta(hours=1), 2).brief
    assert ports.notify.call_count == 3 and ports.market.call_count == 1
    assert (
        rows(Snapshot)[0].inputs == saved
        and original == file.read_bytes()
        and len(rows(Snapshot)) == 1
    )


def test_m1b11_late_replay():
    raw = market(DAY, n=25)
    execute(
        now=clock("2026-12-21"),
        run_date=DAY,
        technical=True,
        ports=inputs(raw),
        settings=Settings(zsxq=True),
    )
    raw = market("2026-12-21", n=26)
    next_batch(raw)
    obs = rows(Observation)
    assert len(obs) == 4 and all(
        o.execution == "MISSED_OPEN" and o.next_open is None for o in obs
    )
    assert all(json.loads(s.open_metrics) is None for s in rows(Settlement))


def test_m1b11_publication(data):
    raw = market(DAY, n=25)
    close(inputs(raw))
    original = data.path("market.duckdb").read_bytes()
    raw["bars"][-1].update(bar(DAY, "000002", 110))
    package = normalize(raw, DAY, rules())
    with pytest.raises(RuntimeError), publish(data, package, ["000002"]) as stage:
        assert stage["v_daily_qfq"][-1]["close"] == 110
        assert read_market(data, ["000002"])["v_daily_qfq"][-1]["close"] == 90
        raise RuntimeError("模拟发布前故障")
    assert data.path("market.duckdb").read_bytes() == original
    with (
        pytest.raises(Gap),
        publish(data, package | dict(bars=[{"ticker": "bad"}]), []),
    ):
        pytest.fail("不应发布")
    assert data.path("market.duckdb").read_bytes() == original
    with publish(data, package, []):
        assert read_market(data, ["000002"])["v_daily_qfq"][-1]["close"] == 90
    assert read_market(data, ["000002"])["v_daily_qfq"][-1]["close"] == 110


def test_m1b12_offline_and_paths(data, tmp_path, monkeypatch):
    for key in [
        "LONEWOLF_OFFLINE",
        "LONEWOLF_MOCK",
        "ZSXQ_ENABLED",
        "ANNOUNCEMENT_FETCH_ENABLED",
        "NOTIFIER_CHANNEL",
        "NOTIFIER_TARGET_USER_ID",
    ]:
        monkeypatch.delenv(key, raising=False)
    assert Settings.environment() == Settings()
    assert not Settings(channel="telegram", target="-123").private()
    for name in ["market.duckdb", "market.lock"]:
        data.path(name).symlink_to(tmp_path / "outside")
    with pytest.raises(ValueError):
        read_market(data)
    with pytest.raises(ValueError), publish(data, {}, []):
        pytest.fail("非法目录")
    assert not (tmp_path / "outside").exists()


def test_m1b12_cli(monkeypatch, tmp_path):
    from backend.store import Data

    monkeypatch.setenv("LONEWOLF_DATA_DIR", str(tmp_path / "demo"))
    out = subprocess.check_output(["lonewolf", "m1b-demo"], text=True)
    assert DISCLAIMER in out and "今日精选 1 只" in out and "REJECT_BELOW_MA888" in out
    assert str(Data().path("reports/" + rows(Run)[0].run_id + ".html")) in out
    assert len(rows(Observation)) == 4


def test_m1b11_recover_unready_and_immutable(data):
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    raw = market(DAY, n=25)
    ports = inputs(raw)
    raw["validate"] = False
    first = close(ports)
    assert not rows(Snapshot) and "暂停技术精选" in first.brief
    raw["validate"] = True
    second = close(ports, report_version=2)
    assert (
        len(rows(Observation)) == 4
        and len(rows(Snapshot)) == 1
        and first.run_id != second.run_id
    )
    assert "今日精选 1 只" in second.brief and rows(Run)[0].brief == first.brief
    for stmt in ["update snapshot set inputs='{}'", "delete from snapshot"]:
        with pytest.raises(IntegrityError), data.engine.begin() as conn:
            conn.execute(text(stmt))
    assert len(json.loads(rows(Snapshot)[0].inputs)["candidates"]) == 2


def test_m1b12_no_private_demo(data):
    from backend.demo import demo

    with pytest.raises(ValueError, match="空目录"):
        demo()
    assert not rows(Run)
