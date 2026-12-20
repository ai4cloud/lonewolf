import json
import subprocess
from datetime import timedelta
from unittest.mock import Mock

import pytest
from conftest import NOW, batch, page, post, put, rows

from backend.adapters.ports import Ports, Settings
from backend.pipeline import execute
from backend.store import Attachment, Checkpoint, Decision, Topic


def test_tc01_js_sqlite_text(data):
    ids = [22258188245121540, 22258188245121541]
    raw = page(
        *(
            post(i, files=[dict(file_id=i, name="测试.pdf")], images=[dict(image_id=i)])
            | {"topic_id": i}
            for i in ids
        )
    )
    code = """import {sync} from './backend/adapters/opencli_zsxq/sync.js';
    import {readFileSync} from 'node:fs';
    console.log(JSON.stringify(await sync(()=>readFileSync(0,'utf8'),'1')))"""
    result = json.loads(
        subprocess.check_output(
            ["node", "--input-type=module", "-e", code],
            input=json.dumps(raw),
            text=True,
        )
    )
    batch(*result["topics"])
    with data.engine.connect() as c:
        for table, col in [
            ("zsxq_raw_topics", "topic_id"),
            ("zsxq_attachments", "file_id"),
            ("zsxq_attachments", "image_id"),
        ]:
            assert list(
                c.exec_driver_sql(
                    f"select {col},typeof({col}) from {table} where {col} is not null order by 1"
                )
            ) == [(str(i), "text") for i in ids]
    assert len(rows(Attachment)) == 4


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        ({"status": 429}, "RATE_LIMITED"),
        ({"code": 1059}, "RATE_LIMITED"),
        (ConnectionError(), "PARTIAL"),
        ({"status": 401}, "AUTH_EXPIRED"),
        (page(post("b")), "CURSOR_STUCK"),
    ],
)
def test_tc02_interrupt_resume(failure, status):
    old = (NOW - timedelta(minutes=10)).isoformat()
    put(Checkpoint(group_id="offline", continuous_watermark_time=old))
    first = page(post("sticky", minutes=999, sticky=True), post("a"), post("b"))
    ports = Ports(page=Mock(side_effect=[first, failure]), sleep=Mock())
    settings = Settings(zsxq=True)
    run = execute(now=NOW, settings=settings, ports=ports)
    cp = rows(Checkpoint)[0]
    assert (cp.last_run_status, cp.continuous_watermark_time) == (status, old)
    assert "星球缺页" in run.brief.split("④")[1]
    assert ports.page.call_count == 2 and 2.5 <= ports.sleep.call_args.args[0] <= 5
    ports.page = Mock(
        side_effect=[
            page(post("b"), post("c"), post("d", minutes=10)),
            page(post("d", minutes=10), post("e", minutes=14), post("end", minutes=16)),
        ]
    )
    execute(
        now=NOW + timedelta(minutes=1), settings=settings, ports=ports, report_version=2
    )
    assert ports.page.call_args_list[0].args[-1] == cp.resume_cursor
    cp = rows(Checkpoint)[0]
    assert (
        cp.last_run_status == "OK" and cp.continuous_watermark_time == NOW.isoformat()
    )
    assert sorted(t.topic_id for t in rows(Topic)) == list("abcde")
    assert len(rows(Decision)) == 5


def test_tc02_limit_and_cold_start():
    pages = [
        page(*(post(f"{i}-{j}", minutes=i * 20 + j) for j in range(20)))
        for i in range(15)
    ]
    ports = Ports(page=Mock(side_effect=pages), sleep=Mock())
    run = execute(now=NOW, settings=Settings(zsxq=True), ports=ports)
    cp = rows(Checkpoint)[0]
    assert cp.pages_fetched == 15 and cp.last_run_status == "PARTIAL"
    assert "页限" in run.brief and cp.continuous_watermark_time is None
    assert cp.lower == (NOW - timedelta(days=3)).isoformat()
    assert ports.sleep.call_count == 14
    ports.page = Mock(
        return_value=page(post("last", minutes=500), post("old", minutes=4500))
    )
    execute(now=NOW, settings=Settings(zsxq=True), ports=ports, report_version=2)
    assert rows(Checkpoint)[0].last_run_status == "OK"
    assert len(rows(Topic)) == 301


def test_tc03_revision():
    for i, body in enumerate(["一", "二", "二"], 1):
        batch(post("T", body, likes=i), version=i)
    topics = rows(Topic)
    assert [(t.content_version, t.raw_text) for t in topics] == [(1, "一"), (2, "二")]
    assert topics[0].content_hash != topics[1].content_hash
    assert len(rows(Decision)) == 2


def test_tc02_resume_from_old_watermark_at_page_limit():
    old = (NOW - timedelta(minutes=75)).isoformat()
    put(Checkpoint(group_id="offline", continuous_watermark_time=old))
    ports = Ports(
        page=Mock(side_effect=[page(post(i, minutes=i)) for i in range(15)]),
        sleep=Mock(),
    )
    settings = Settings(zsxq=True)
    run = execute(now=NOW, settings=settings, ports=ports)
    cp = rows(Checkpoint)[0]
    assert (
        cp.continuous_watermark_time == old
        and cp.last_run_status == "PARTIAL"
        and "页限" in run.brief
    )
    ports.page = Mock(
        return_value=page(
            post(14, minutes=14), post(15, minutes=79), post(16, minutes=80)
        )
    )
    execute(now=NOW, settings=settings, ports=ports, report_version=2)
    assert ports.page.call_args.args[-1] == cp.resume_cursor and len(rows(Topic)) == 17
    assert rows(Checkpoint)[0].continuous_watermark_time == NOW.isoformat()


def test_tc02_malformed_response_does_not_advance():
    old = (NOW - timedelta(minutes=10)).isoformat()
    put(Checkpoint(group_id="offline", continuous_watermark_time=old))
    run = batch(post("t", images=[{}]))
    cp = rows(Checkpoint)[0]
    assert cp.continuous_watermark_time == old and cp.last_run_status == "PARTIAL"
    assert "星球缺页" in run.brief
