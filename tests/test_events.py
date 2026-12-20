import json
import re
from datetime import timedelta
from unittest.mock import Mock

import openpyxl
import pytest
from conftest import NOW, batch, notice, post, put, rows

from backend.adapters.ports import Ports, Settings
from backend.pipeline import execute
from backend.pipeline.report import DISCLAIMER
from backend.store import (
    Attachment,
    Decision,
    Event,
    Filing,
    Note,
    Run,
    Topic,
    TopicAttachment,
    TopicNote,
    Usage,
    Watch,
    rules,
)


def test_tc04_tags_shared_notes_images(data):
    urls = "https://share.note.youdao.com/s/test https://note.youdao.com/s/other"
    http = Mock(side_effect=[{"content": "测试正文", "tl": "测试标题"}, TimeoutError()])
    ports = Ports(
        http_get=http,
        browser_note=Mock(return_value={"content": "备用"}),
        image=Mock(return_value=b"synthetic"),
        ocr=Mock(return_value="短"),
        vision=Mock(return_value="000001 项目甲大额订单"),
    )
    image = [dict(image_id="123")]
    run = batch(
        post(
            "a",
            "东吴电新 #笔记链接# " + urls + " 详见附图 " + "长" * 600,
            images=image,
            files=[dict(name="略.MP3")],
        ),
        post("b", "#出处未知# " + urls, images=image),
        post("c", "#周观点# 市场背景"),
        post("d", "#产业链图谱# 模拟关系"),
        post("e", "#小作文汇总# 000001 中标项目甲"),
        post("f", '<e type="hashtag" title="%23周观点%23"/> 天风医药杨松团队'),
        ports=ports,
    )
    assert http.call_count == 2 and http.call_args_list[0].args == (
        "https://share.note.youdao.com/yws/public/note/test?sev=j1",
        {"Referer": urls.split()[0]},
    )
    assert 0.5 <= ports.sleep.call_args.args[0] <= 1
    assert {n.fetch_method for n in rows(Note)} == {"http_sev_j1", "opencli_browser"}
    assert len(rows(TopicNote)) == 4 and len(rows(TopicAttachment)) == 2
    assert ports.ocr.call_count == ports.vision.call_count == 1
    a = rows(Attachment)[0]
    assert data.path(a.local_cache_path).read_bytes() == b"synthetic"
    assert sorted(t.credibility_tag for t in rows(Topic)) == sorted(
        [
            "NORMAL",
            "UNVERIFIED_SOURCE",
            "BACKGROUND",
            "SUPPLY_CHAIN_REF",
            "RUMOR_ONLY",
            "BACKGROUND",
        ]
    )
    assert {t.analyst_team for t in rows(Topic)} >= {
        "电新",
        "医药杨松团队",
        "UNKNOWN_TEAM",
    }
    assert (
        next(data.path("memory/supply_chains").glob("*.md"))
        .read_text()
        .endswith("模拟关系")
    )
    assert "attachment_id=image:123" in run.html and "note_id=test" in run.html
    assert any(e.signal_score == 0 and e.status == "RUMOR_ONLY" for e in rows(Event))
    execute(now=NOW + timedelta(days=30))
    kept = rows(Attachment)[0]
    assert (
        not data.path(a.local_cache_path).exists()
        and kept.parsed_text == a.parsed_text
        and kept.parse_version
    )


def test_tc04_pending_and_index():
    ports = Ports(
        http_get=Mock(return_value={"content": ""}),
        browser_note=Mock(side_effect=ValueError),
        file_url=Mock(return_value="simulated"),
        download=Mock(return_value=b"unreadable"),
    )
    run = batch(
        post(1, "#笔记链接# https://share.note.youdao.com/s/test"),
        post(2, "", files=[dict(file_id="2", name="附件.pdf", first_page="封面")]),
        post(3, "#笔记链接#"),
        post(4, "", images=[dict(image_id="4")]),
        post(5, "https://example.invalid/unknown"),
        ports=ports,
    )
    assert len(rows(Decision)) == 5 and all(
        "PENDING_REVIEW" in d.reason for d in rows(Decision)
    )
    assert all(
        x in run.brief.split("④")[1]
        for x in ["note_id=test", "笔记链接空", "file:2", "image:4", "PENDING_REVIEW"]
    )
    assert ports.file_url.call_args.args[0] == "/v2/files/2/download_url"
    assert "封面" in rows(Attachment)[0].index_text


def test_tc04_inbox_formats(data):
    import pymupdf

    data.path("inbox/a.md").write_text("000001 项目甲中标")
    data.path("inbox/b.txt").write_text("000002 产品乙涨价")
    book = openpyxl.Workbook()
    book.active.append(["000003", "业绩快报超预期"])
    book.save(data.path("inbox/c.xlsx"))
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 72), "synthetic page")
        document.save(data.path("inbox/d.pdf"))
    run = execute(now=NOW)
    assert all(
        t.source_channel == "manual_inbox" and t.enrichment_status == "DONE"
        for t in rows(Topic)
    )
    assert len(rows(Decision)) == 4 and len(rows(Event)) == 3
    assert "Sheet!1" in run.html and "p1 synthetic page" in run.html


@pytest.mark.parametrize("word", ["取消", "撤回", "下修", "终止", "澄清", "延期"])
def test_tc05_reversals_priority(word):
    put(Watch(ticker="000002", kind="position"))
    run = batch(post("X", "000001 订单延期"), post("Y", "000002 " + word))
    assert all(
        e.status == "NEGATIVE_UPDATE" and e.signal_score < 70 for e in rows(Event)
    )
    assert run.brief.index("000002") < run.brief.index("000001") < run.brief.index("②")


def test_tc05_cluster_score_and_parent():
    ports = Ports(announcements=lambda t, c: [notice(), notice()])
    run = batch(
        *(
            post(i, team + " 000001 项目甲中标 公告A")
            for i, team in enumerate(["天风医药杨松团队", "东吴电新", "浙商新兴产业"])
        ),
        post("x", "000001 项目乙中标"),
        post("y", "000001 取消项目乙"),
        ports=ports,
        announcements=True,
    )
    a, b, negative = rows(Event)
    assert (a.source_count, a.independent_source_count) == (3, 1) and len(
        rows(Filing)
    ) == 1
    assert a.cluster_key != b.cluster_key and negative.parent_event_id == b.event_id
    assert run.rules_version == rules()["version"] == "2.0.0"
    assert all(
        set(json.loads(d.scores_json))
        == {"base_score", "broker_override", "tag_multiplier", "signal_score"}
        for d in rows(Decision)
    )


def test_tc05_window_and_four_categories():
    batch(
        post(1, "000001 业绩预告超预期"),
        post(2, "000002 产品乙涨价"),
        post(3, "000003 大额订单"),
        post(4, "000004 新产能放量"),
    )
    assert {e.category for e in rows(Event)} == set(
        rules()["event_filter"]["allowed_categories"]
    )
    batch(post(5, "000004 新产能放量"), version=2)
    assert rows(Event)[-1].parent_event_id == rows(Event)[3].event_id


def test_tc06_night_only(data):
    put(
        Watch(ticker="000001", kind="position"),
        Watch(ticker="000001", kind="watch"),
        Watch(ticker="000002", kind="watch"),
    )
    ports = Ports(announcements=Mock(return_value=[]))
    settings = Settings(announcements=True)
    close = execute(now=NOW, settings=settings, ports=ports)
    saved = data.path("reports/" + close.run_id + ".html").read_bytes()
    ports.announcements = Mock(
        side_effect=lambda ticker, c: (
            [notice(title="项目甲取消大单")] if ticker == "000001" else []
        )
    )
    morning = execute(
        now=NOW + timedelta(hours=14),
        session_type="morning",
        settings=settings,
        ports=ports,
    )
    assert ports.announcements.call_count == 2
    event = rows(Event)[0]
    assert (
        event.topic_ids_json == "[]"
        and event.announcement_ids_json == '["A"]'
        and event.status == "NEGATIVE_UPDATE"
    )
    assert (
        "取消大单" in morning.brief.split("②")[0]
        and "announcement_id=A" in morning.html
    )
    assert "第2页第3段" in morning.html
    assert (
        rows(Run)[0].html == close.html
        and data.path("reports/" + close.run_id + ".html").read_bytes() == saved
    )


def test_tc07_levels():
    ports = Ports(
        announcements=lambda t, c: {
            "000001": [notice()],
            "000002": [notice(t, body="", key="B")],
        }.get(t, [])
    )
    batch(
        post(1, "000001 项目甲中标"),
        post(2, "000002 项目甲中标"),
        post(3, "#出处未知# 000003 订单"),
        post(4, "000004 产能放量 东吴电新"),
        post(5, "000004 产能放量 浙商新兴产业"),
        post(6, "#小作文汇总# 000001 项目甲中标"),
        announcements=True,
        ports=ports,
    )
    a, b, c, d, r = rows(Event)
    assert [e.verification_level for e in (a, b, c, d, r)] == [
        "VERIFIED_FILING",
        "PENDING",
        "UNVERIFIED",
        "CROSS_VERIFIED",
        "UNVERIFIED",
    ]
    assert set(json.loads(b.pending_fields_json)) == {"金额", "期间"}
    assert c.status == "PENDING_REVIEW" and r.status == "RUMOR_ONLY"
    assert (
        a.elasticity
        and a.inferred_impact_and_assumptions
        and len(json.loads(a.counterarguments_json)) >= 3
    )
    assert json.loads(a.falsification_conditions)
    assert [f["level"] for f in json.loads(a.facts_json)] == [
        "UNVERIFIED",
        "VERIFIED_FILING",
    ]


def test_tc07_daily_once():
    run = batch(*(post(i, f"{i:06} 订单") for i in range(1, 18)))
    batch(post(99, "000099 中标"), version=2)
    deep = [u.item for u in rows(Usage) if u.stage == "deep"]
    assert len(deep) == len(set(deep)) == 15
    assert run.brief.count("精研名额已满") == 2


def test_tc08_trace_and_empty():
    run = batch()
    assert "今日精选 0 只" in run.brief and "无缺页" in run.brief
    assert "M1a 未做行情/技术筛选" in run.brief and "技术拦截 M1b 启用" in run.brief
    assert run.brief.endswith(DISCLAIMER) and run.html.endswith(
        DISCLAIMER + "</footer></body></html>"
    )
    report = batch(post(1, "000001 中标"), post(2, "普通"), version=2).html
    assert all(
        x in report for x in ["topic_id=1", "topic_id=2", "全量帖子去向", "无硬催化"]
    )
    assert all(
        f'id="{key}"' in report for key in re.findall(r'href="#([^"]+)"', report)
    )


def test_tc05_cross_batch_sources_and_window():
    batch(post(1, "东吴电新 000001 项目甲中标"))
    batch(post(2, "浙商新兴产业 000001 项目甲中标"), version=2)
    batch(post(3, "天风医药杨松团队 000001 项目甲中标"), version=3)
    a, b, c = rows(Event)
    assert [e.source_count for e in (a, b, c)] == [1, 2, 3]
    assert c.independent_source_count == 1 and c.parent_event_id == b.event_id
    later = NOW + timedelta(days=4)
    ports = Ports(
        page=Mock(
            return_value={
                "topics": [
                    post(4, "东吴电新 000001 项目甲中标", minutes=-5759),
                    post(5, minutes=30),
                ]
            }
        )
    )
    execute(now=later, settings=Settings(zsxq=True), ports=ports)
    assert rows(Event)[-1].parent_event_id is None


def test_tc04_backlog_when_disabled():
    batch(post(1, "#笔记链接#"))
    run = execute(now=NOW + timedelta(days=1))
    assert "历史未读" in run.brief.split("④")[1]


def test_tc06_union_late_cancel_and_freeze():
    put(Watch(ticker="000001", kind="watch"), Watch(ticker="000002", kind="position"))
    ports = Ports(announcements=Mock(return_value=[]))
    close = batch(
        post(1, "000001 项目乙中标"),
        post(2, "000003 项目甲中标"),
        ports=ports,
        announcements=True,
    )
    assert sorted(c.args[0] for c in ports.announcements.call_args_list) == [
        "000001",
        "000002",
        "000003",
    ]
    prior = rows(Event)[1]
    ports.announcements = Mock(
        side_effect=lambda t, c: [notice(t, "项目甲取消订单")] if t == "000003" else []
    )
    execute(
        now=NOW + timedelta(hours=14),
        settings=Settings(announcements=True),
        ports=ports,
    )
    negative = rows(Event)[-1]
    assert (
        negative.parent_event_id == prior.event_id and negative.topic_ids_json == "[]"
    )
    assert rows(Run)[0].brief == close.brief


def test_tc04_long_attachment_negative_index_and_preview():
    ports = Ports(
        ocr=lambda b: "000123 项目甲中标订单取消，请核验", image=lambda obj: b"mock"
    )
    run = batch(
        post(1, "000123 " + "长" * 600 + "详见附图", images=[dict(image_id="ok")]),
        ports=ports,
    )
    assert "取消" in run.brief.split("②")[0]
    assert rows(Attachment)[0].parse_method == "local_ocr"


def test_tc04_document_attachment_success(data):
    import io

    file = io.BytesIO()
    book = openpyxl.Workbook()
    book.active.append(["代码", "产品"])
    book.active.append(["000003", "涨价"])
    book.save(file)
    ports = Ports(
        file_url=lambda path: "synthetic", download=lambda url: file.getvalue()
    )
    run = batch(post(1, "", files=[dict(file_id="f", name="产品.xlsx")]), ports=ports)
    assert rows(Attachment)[0].parse_status == "DONE"
    assert "Sheet!1" in rows(Attachment)[0].index_text
    assert "Sheet!2" in run.html and rows(Event)[0].category == "price_hike"


def test_tc07_unlocated_disclosure():
    ports = Ports(announcements=lambda t, c: [notice() | {"anchor": "全文"}])
    run = batch(post(1, "000001 项目甲中标"), ports=ports, announcements=True)
    assert rows(Event)[0].verification_level == "PENDING"
    assert "正式披露及定位" in run.brief
