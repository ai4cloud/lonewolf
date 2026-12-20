import json
from datetime import timedelta
from unittest.mock import Mock

import pytest
from conftest import NOW, batch, notice, page, post, rows

from backend.adapters.ports import Ports, Settings, redact
from backend.pipeline import execute
from backend.pipeline.events import score
from backend.store import Checkpoint, Event, Topic, rules


@pytest.mark.parametrize(
    "second,level",
    [
        ("#出处未知#", "UNVERIFIED"),
        ("东吴证券 医药团队", "UNVERIFIED"),
        ("浙商新兴产业", "CROSS_VERIFIED"),
    ],
)
def test_step0_sources(second, level):
    batch(post(1, "东吴电新 000001 项目甲中标"), post(2, second + " 000001 项目甲中标"))
    assert rows(Event)[0].verification_level == level


def test_step0_filing():
    batch(
        post(1, "#出处未知# 000001 项目甲中标"),
        announcements=True,
        ports=Ports(announcements=lambda *_: [notice()]),
    )
    event = rows(Event)[0]
    assert event.verification_level == "VERIFIED_FILING"
    ref = next(r for r in json.loads(event.evidence_refs_json) if r.get("official"))
    assert ref["breakdown"] == dict(
        base_score=95, signal_score=95, broker_override=1, tag_multiplier=1
    )
    config = rules()
    assert "base_scores" not in config["event_filter"]
    assert score(70.001, [], "", config["source_weights"])["signal_score"] == 70.001


def test_step0_redact():
    good = "维持买入评级\n原材料成本下降\n中标数量 5000 台\n拟增发 5000 万股"
    assert redact(good) == good
    for line in [
        "我的持仓",
        "持仓数量",
        "成本价",
        "持股数",
        "建仓",
        "仓位 20%",
        "仓位百分比",
        "API Key",
        "凭据",
        "https://invalid/?sig=",
        "Bearer ",
    ]:
        assert redact(line + "synthetic") == "[已隐去]"


@pytest.mark.parametrize("skew", [60, 60.001])
def test_step0_sticky_and_skew(skew):
    pin = post("pin", sticky=True)
    pin["create_time"] = (NOW + timedelta(seconds=skew)).isoformat()
    a = post("a")
    ports = Ports(
        page=Mock(
            side_effect=[
                page(
                    a,
                    pin,
                    post("edge", minutes=4320, sticky=True),
                    post("old", minutes=6000, sticky=True),
                ),
                page(post("b"), post("floor", minutes=5000)),
            ]
        )
    )
    execute(now=NOW, settings=Settings(zsxq=True), ports=ports)
    cp = rows(Checkpoint)[0]
    if skew == 60:
        assert ports.page.call_args.args[-1] == a["create_time"]
        assert (
            cp.last_run_status == "OK"
            and cp.continuous_watermark_time == NOW.isoformat()
        )
        assert {t.topic_id for t in rows(Topic)} == {"a", "pin", "b", "edge"}
    else:
        assert (
            cp.last_run_status == "PARTIAL"
            and not cp.continuous_watermark_time
            and not rows(Topic)
        )
