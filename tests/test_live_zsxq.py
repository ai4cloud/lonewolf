"""Batch 3. Only synthetic data and an isolated executable under temporary HOME."""

import hashlib
import io
import json
import logging
import os
import subprocess
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import openpyxl
import pytest
from conftest import page, put, rows
from fastapi.testclient import TestClient
from test_live import DS, KEY, SCREEN, answer
from test_live import invoke as invoke
from test_live_market import DAY, MAIN, calls, config
from test_live_market import api as api

from backend.adapters import zsxq_enrich as enrich
from backend.adapters.zsxq import OpenCLI
from backend.api import create_app
from backend.store import Attachment, Checkpoint, Event, Note, Run, Topic, Usage

FAKE = """#!/usr/bin/env python3
import json, sys
from pathlib import Path
home = Path.home()
args = sys.argv[1:]
with (home / "calls").open("a") as f:
    print(json.dumps(args), file=f)
if args == ["--version"]:
    print("opencli 1.6.1")
elif args == ["adapter", "eject", "zsxq"]:
    (home / ".opencli/clis/zsxq").mkdir(parents=True)
else:
    queue = home / "answers"
    answers = json.loads(queue.read_text())
    result = answers.pop(0)
    queue.write_text(json.dumps(answers))
    if result == "fail":
        sys.exit("FAKE_PRIVATE")
    if result == "timeout":
        import time
        time.sleep(10)
    if (home / "parser.mjs").exists():
        import subprocess
        print(subprocess.check_output(["node", "parser.mjs"],input=json.dumps(result), text=True))
    else:
        print(json.dumps(result))
"""


@pytest.fixture
def fake(data, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    binary = home / "opencli"
    binary.write_text(FAKE)
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", f"{home}:{os.environ['PATH']}")
    log = home / "calls"
    log.touch()

    def write(enabled="true", **kwargs):
        options = dict(
            ZSXQ_ENABLED=enabled, ZSXQ_GROUP_IDS="111", OPENCLI_BIN=str(binary)
        )
        return config(data, combined=True, **(options | kwargs))

    return SimpleNamespace(
        home=home,
        binary=binary,
        write=write,
        ext=home / ".opencli/clis/zsxq",
        calls=lambda: [json.loads(line) for line in log.read_text().splitlines()],
        reset=lambda: log.write_text(""),
        queue=lambda *items: (home / "answers").write_text(json.dumps(items)),
    )


def test_b301_flags(fake, invoke):
    fake.write()
    invoke("run")
    assert "DISABLED" in rows(Run)[0].brief
    for cmd in (
        "run --live-z",
        "doctor --check-z",
        "run --live-llm",
        "run --live-market",
        "doctor",
        "doctor --check-market",
        "run --max-pages 1",
        "run --live-zsxq --max-pages 1.5",
    ):
        assert any("一" <= c <= "龥" for c in invoke(*cmd.split(), code=2))
    assert not fake.calls()


def test_b302_setup_and_doctor(fake, invoke):
    fake.write("false", OPENCLI_BIN="opencli")
    assert "回滚" in invoke("setup-zsxq")
    before = {p.name: p.stat().st_mtime_ns for p in fake.ext.iterdir()}
    assert set(before) == {"sync.js", "file-url.js"}
    invoke("setup-zsxq")
    assert before == {p.name: p.stat().st_mtime_ns for p in fake.ext.iterdir()}
    assert fake.calls().count(["adapter", "eject", "zsxq"]) == 1
    fake.write()
    fake.queue({"topics": []}, {"logged_in": False}, "fail")
    assert "通过" in invoke("doctor", "--check-zsxq")
    for _ in range(2):
        assert "FAKE_PRIVATE" not in invoke("doctor", "--check-zsxq", code=1)
    assert not rows(Run)
    (fake.ext / "file-url.js").write_text("custom")
    fake.reset()
    invoke("doctor", "--check-zsxq", code=2)
    fake.write("false")
    invoke("setup-zsxq", code=2)
    assert not fake.calls() and (fake.ext / "file-url.js").read_text() == "custom"


@pytest.fixture
def ready(api, fake, invoke, monkeypatch):
    fake.write("false")
    invoke("setup-zsxq")
    fake.write()
    fake.reset()
    fake.waits = []
    monkeypatch.setattr(
        "backend.adapters.zsxq.time", SimpleNamespace(sleep=fake.waits.append)
    )
    fake.actions = lambda: [x for x in fake.calls() if x != ["--version"]]
    return fake


def stamp(minutes):
    return (
        datetime.fromisoformat(DAY + "T18:00:00+08:00") - timedelta(minutes=minutes)
    ).isoformat()


def post(key, text="合成", minutes=1, sticky=False, **fields):
    return dict(
        topic_id=key,
        create_time=stamp(minutes),
        sticky=sticky,
        talk=dict(text=text, **fields),
    )


def complete(*posts):
    return page(*posts, post("0", minutes=5000))


def test_b301_invalid_no_process(ready, invoke, tmp_path, monkeypatch):
    alias = tmp_path / "alias"
    alias.symlink_to(ready.binary)
    synced = tmp_path / "SynologyDrive"
    synced.mkdir()
    binary = synced / "opencli"
    binary.write_bytes(ready.binary.read_bytes())
    binary.chmod(0o700)
    for kw in (
        *(
            dict(ZSXQ_GROUP_IDS=x)
            for x in ("", "１１１", "111,,222", "111;echo", "111, 222", "111&x", "-f")
        ),
        *(
            dict(OPENCLI_BIN=x)
            for x in (
                "bin/opencli",
                alias,
                binary,
                tmp_path,
                tmp_path / "missing",
                "/tmp/../bad",
            )
        ),
        *(dict(ZSXQ_MAX_PAGES_PER_RUN=x) for x in ("0", "16", "3.2", "０１")),
        dict(NOTIFIER_CHANNEL="telegram"),
        dict(LONEWOLF_MOCK="false"),
        dict(LONEWOLF_OFFLINE="false"),
        dict(ZSXQ_ENABLED="false"),
    ):
        ready.write(**kw)
        invoke("run", "--live-zsxq", code=2)
        invoke("doctor", "--check-zsxq", code=2)
    ready.write(ZSXQ_MAX_PAGES_PER_RUN="2")
    for arg in ("0", "3", "-1", "16", "１"):
        invoke("run", "--live-zsxq", "--max-pages", arg, code=2)
    monkeypatch.setenv("NOTIFIER_CHANNEL", "telegram")
    invoke("doctor", "--check-zsxq", code=2)
    invoke("run", "--live-zsxq", code=2)
    assert not ready.calls()


@pytest.mark.parametrize(
    "level",
    [".opencli", ".opencli/clis", ".opencli/clis/zsxq", ".opencli/clis/zsxq/sync.js"],
)
def test_b302_escape(fake, level, invoke, tmp_path):
    fake.write("false")
    path = fake.home / level
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(tmp_path)
    invoke("setup-zsxq", code=2)
    assert not fake.calls()


def test_b302_static_missing_and_bad_version(fake, invoke):
    fake.write()
    invoke("doctor", "--check-zsxq", code=2)
    assert not fake.calls()
    fake.write("false")
    invoke("setup-zsxq")
    fake.write()
    fake.reset()
    invoke("doctor", "--check-zsxq", "--static-only")
    assert fake.calls() == [["--version"]]
    fake.binary.write_text(FAKE.replace("opencli 1.6.1", "FAKE_PRIVATE"))
    assert "FAKE_PRIVATE" not in invoke("doctor", "--check-zsxq", code=2)


def test_b303_bad_arguments(fake):
    client = OpenCLI(fake.binary)
    for invalid in ("1;ls", "1\n", "９", "-f", 0):
        with pytest.raises(ValueError):
            client.page(invalid, None)
        with pytest.raises(ValueError):
            client.file_url(f"/v2/files/{invalid if invalid else '--'}/download_url")
    for invalid in (
        "x&end_time=y",
        "2026-01-01",
        stamp(1) + ";ls",
        "2026-15-30T00:00:00+0800",
    ):
        with pytest.raises(ValueError):
            client.page("111", invalid)
    assert not fake.calls()


def test_b303_js_to_sqlite_and_groups(data, ready, invoke):
    # Exactly 10**16 and 10**16+1. Number coercion would merge them.
    ids = [10**16 + i for i in range(2)]
    (ready.home / "package.json").write_text('{"type":"module"}')
    (ready.home / "loader.mjs").write_text("""
export async function resolve(key,context,next){
  if(key !== "@jackwener/opencli/registry") return next(key,context);
  const code=`
    export const Strategy={COOKIE:'cookie'};
    export function cli(cmd) {
      if (cmd.access !== "read" && cmd.access !== "write") {
        throw Error("Command "+cmd.site+"/"+cmd.name+" must declare access: 'read' | 'write'");
      }
      globalThis.commands[cmd.name] = cmd;
      return cmd;
    }
  `;
  return {url:"data:text/javascript,"+encodeURIComponent(code),shortCircuit:true};
}
""")
    (ready.home / "parser.mjs").write_text("""
import {readFileSync} from 'node:fs';
import {register} from 'node:module';
import assert from 'node:assert/strict';
globalThis.commands={};
register('./loader.mjs',import.meta.url);
const {cli} = await import('@jackwener/opencli/registry');
assert.throws(() => cli({site:'sample',name:'stub'}), /must declare access/);
assert.throws(() => cli({site:'sample',name:'stub',access:'invalid'}), /must declare access/);
await import('./.opencli/clis/zsxq/file-url.js');
assert.equal(commands.sync.access, 'read');
assert.equal(commands['file-url'].access, 'read');
const cursor = commands.sync.args.find(arg => arg.name === 'cursor');
assert.equal(cursor.type, 'string');
assert.ok(!cursor.required);
assert.equal(cursor.valueRequired, true);
const page={evaluate:async ()=>readFileSync(0,'utf8')};
console.log(JSON.stringify(await commands.sync.func(page,{group:"111"})));
""")
    ready.write(ZSXQ_GROUP_IDS="111,222")
    ready.queue(
        page(
            *(
                post(
                    n,
                    files=[dict(file_id=n, name="模拟.docx")],
                    images=[dict(image_id=n)],
                )
                for n in ids
            ),
            post("1", minutes=6000, sticky=True),
        ),
        complete(post("2", minutes=3)),
        complete(post("3")),
    )
    invoke("run", "--live-zsxq")
    assert ready.actions() == [
        ["zsxq", "sync", "--group", "111", "-f", "json"],
        ["zsxq", "sync", "--group", "111", "--cursor", stamp(1), "-f", "json"],
        ["zsxq", "sync", "--group", "222", "-f", "json"],
    ]
    assert len(ready.waits) == 2 and all(2.5 <= s <= 5 for s in ready.waits)
    assert {
        (c.group_id, c.pages_fetched, c.last_run_status) for c in rows(Checkpoint)
    } == {("111", 2, "OK"), ("222", 1, "OK")}
    assert len(json.loads(rows(Run)[0].coverage_json)["checkpoints"]) == 2
    with data.engine.connect() as db:
        for table, col in [
            ("zsxq_raw_topics", "topic_id"),
            ("zsxq_attachments", "file_id"),
            ("zsxq_attachments", "image_id"),
        ]:
            assert list(
                db.exec_driver_sql(
                    f"select {col},typeof({col}) from {table} where length({col})=17 order by 1"
                )
            ) == [(str(n), "text") for n in ids]


def test_b303_total_limit_and_rotation(ready, invoke):
    ready.write(ZSXQ_GROUP_IDS="111,222")
    ready.queue(page(post("1")), complete(post("2")), complete(post("3", minutes=2)))
    invoke("run", "--live-zsxq", "--max-pages", "1")
    assert len(ready.actions()) == 1
    assert "第2组" in rows(Run)[0].brief.split("①")[0]
    assert all(c.continuous_watermark_time is None for c in rows(Checkpoint))
    assert rows(Checkpoint)[0].lower == stamp(4320)
    invoke("run", "--live-zsxq", "--version", "2")
    assert [a[3] for a in ready.actions()] == ["111", "222", "111"]
    assert all(c.last_run_status == "OK" for c in rows(Checkpoint))


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ({"status": 429}, "RATE_LIMITED"),
        ({"code": 1059}, "RATE_LIMITED"),
        ({"status": 401}, "AUTH_EXPIRED"),
        ({"logged_in": False}, "AUTH_EXPIRED"),
        (page(post("1")), "CURSOR_STUCK"),
        ("timeout", "TIMEOUT"),
    ],
)
def test_b304_stop_and_resume(ready, invoke, failure, expected, monkeypatch):
    ready.write(ZSXQ_GROUP_IDS="", ZSXQ_GROUP_ID="111")
    put(Checkpoint(group_id="111", continuous_watermark_time=stamp(10)))
    ready.queue(
        page(post("1")),
        failure,
        page(post("2", minutes=14)),
        page(post("3", minutes=15)),
    )
    if failure == "timeout":
        run = subprocess.run

        def limited(*args, **kwargs):
            assert kwargs["shell"] is False and kwargs["timeout"] == 30
            return run(*args, **(kwargs | dict(timeout=1)))

        monkeypatch.setattr("backend.adapters.zsxq_setup.subprocess.run", limited)
    invoke("run", "--live-zsxq")
    (cp,) = rows(Checkpoint)
    assert (
        cp.continuous_watermark_time == stamp(10)
        and datetime.fromisoformat(cp.lower) == datetime.fromisoformat(stamp(15))
        and cp.gap_note == expected
    )
    assert len(ready.actions()) == 2
    brief = rows(Run)[0].brief
    assert expected in brief.split("①")[0] and expected in brief.split("④")[1]
    invoke("run", "--live-zsxq", "--version", "2")
    assert len(ready.actions()) == 4
    assert ("--cursor" in ready.actions()[2]) == (expected != "CURSOR_STUCK")
    (cp,) = rows(Checkpoint)
    assert (
        cp.continuous_watermark_time == stamp(0)
        and cp.last_run_status == "OK"
        and not cp.lower
    )


NOTE = "https://share.note.youdao.com/s/"
SIGN = "fabricated-temporary-secret"
IMAGE = "https://images.zsxq.com/synthetic?sign=" + SIGN
FILE = "https://files.zsxq.com/"
SENSITIVE = "\n".join(
    [
        MAIN,
        KEY,
        IMAGE,
        "联系人 synthetic-name",
        "我的持仓 synthetic-stock",
        "Bearer invented-access",
    ]
)


@pytest.fixture
def media(ready, api, monkeypatch):
    monkeypatch.setattr(enrich, "resolve", lambda _: [(("8.8.8.8", 443),)])
    monkeypatch.setattr(enrich, "local_ocr", lambda _: pytest.fail("缺少本地 OCR 桩"))
    return ready


def test_b305_multi_note_and_fallback(media, api, invoke):
    urls = [NOTE + x for x in ("alpha", "beta", "empty", "failed")]
    media.queue(
        complete(post("1", "#笔记链接# " + " ".join(urls))),
        {"content": "浏览器正文"},
        {"content": ""},
        "fail",
    )
    api.replies.update(
        {
            "/yws/public/note/alpha": [
                httpx.Response(
                    200, json=dict(tl="标题", content=[{"content": "模拟正文"}])
                )
            ],
            "/yws/public/note/beta": [httpx.Response(302, headers={"location": IMAGE})],
            "/yws/public/note/empty": [httpx.Response(200, json={"body": ""})],
            "/yws/public/note/failed": [
                httpx.Response(
                    200,
                    content=b"{}",
                    headers={"Content-Length": str(enrich.NOTE_LIMIT + 1)},
                )
            ],
        }
    )
    invoke("run", "--live-zsxq")
    assert len(api.requests) == 4
    for request, url in zip(api.requests, urls, strict=True):
        assert request.headers["Referer"] == url and request.method == "GET"
        assert request.url.scheme == "https" and request.headers["host"] == enrich.NOTES
        assert request.extensions["sni_hostname"] == enrich.NOTES
        assert request.url.params == httpx.QueryParams(sev="j1")
        assert min(request.extensions["timeout"].values()) > 0
    assert media.actions()[1:] == [
        [
            "youdao",
            "note",
            f"https://share.note.youdao.com/ynoteshare/index.html?id={nid}&type=note",
            "-f",
            "json",
        ]
        for nid in ("beta", "empty", "failed")
    ]
    assert len(media.waits) == 3 and all(0.5 <= s <= 1 for s in media.waits)
    assert {n.fetch_method for n in rows(Note) if n.fetch_status == "DONE"} == {
        "http_sev_j1",
        "opencli_browser",
    }
    assert rows(Topic)[0].enrichment_status == "PENDING_REVIEW"
    assert all(
        f"note_id={key}" in rows(Run)[0].brief.split("④")[1]
        for key in ("empty", "failed")
    )


@pytest.mark.parametrize(
    "path,fields,expected",
    [
        ("s/", {}, "分享标题"),
        ("web/#/note/", {"tl": ""}, "分享标题"),
        ("s/", {"tl": "原始标题"}, "原始标题"),
    ],
)
def test_b305_canonical_fallback_and_title(media, api, invoke, path, fields, expected):
    link = "https://share.note.youdao.com/" + path + "case_1-A"
    media.queue(
        complete(post("1", "#笔记链接# " + link)),
        [dict(title="分享标题", content="合成笔记正文", url=IMAGE, **fields)],
    )
    api.replies["/yws/public/note/case_1-A"] = [httpx.Response(500)]
    invoke("run", "--live-zsxq")
    (note,) = rows(Note)
    assert note.fetch_method == "opencli_browser" and note.fetch_status == "DONE"
    assert (note.note_title, note.extracted_text) == (expected, "合成笔记正文")
    assert note.source_url == link
    assert len(api.requests) == 1 and api.requests[0].headers["Referer"] == link
    assert media.actions()[1:] == [
        [
            "youdao",
            "note",
            "https://share.note.youdao.com/ynoteshare/index.html?id=case_1-A&type=note",
            "-f",
            "json",
        ]
    ]
    assert SIGN not in rows(Run)[0].html


def test_b305_no_unsafe_fallback(media, api, invoke):
    urls = [
        "http://share.note.youdao.com/s/x",
        "https://note.youdao.com/s/x",
        NOTE + "x?sig=" + SIGN,
        NOTE + "x#unexpected",
        "https://share.note.youdao.com/web/#/note/x?sig=" + SIGN,
        NOTE + MAIN,
        NOTE + "a/../b",
        NOTE + "-x;ls",
        NOTE + "%2f",
        "https://share.note.youdao.com.fake/s/y",
        "https://a@share.note.youdao.com/s/a",
    ]
    media.queue(complete(post("1", "#笔记链接# " + " ".join(urls))))
    invoke("run", "--live-zsxq")
    assert not api.requests and len(media.actions()) == 1
    assert all(n.source_url == "" for n in rows(Note))
    assert rows(Topic)[0].enrichment_status == "PENDING_REVIEW"


def test_b306_reject_hosts_addresses_and_limits(media, api, monkeypatch):
    for unsafe in [
        "http://files.zsxq.com/x",
        "https://127.0.0.1/x",
        "https://[::1]/",
        "https://10.1.1.1/x",
        "https://files.zsxq.com.fake/x",
        "https://files.zsxq.com:8080/x",
        "https://a@files.zsxq.com/x",
        "https://files.zsxq.com\\@x/a",
        "https://localhost/x",
        IMAGE,
    ]:
        with pytest.raises(ValueError, match="内容读取失败"):
            enrich.download(unsafe)
    for target in [
        "127.0.0.1",
        "192.168.1.1",
        "::1",
        "169.254.169.254",
        "fc00::1",
        "224.0.0.1",
    ]:
        monkeypatch.setattr(
            enrich,
            "resolve",
            lambda _, target=target: [(("8.8.8.8", 443),), ((target, 443),)],
        )
        with pytest.raises(ValueError):
            enrich.download(FILE + "synthetic")
    assert not api.requests
    monkeypatch.setattr(enrich, "resolve", lambda _: [(("8.8.8.8", 443),)])
    api.replies["/synthetic"] = [
        httpx.Response(302, headers={"location": IMAGE}),
        httpx.Response(200, content=b"toolong"),
        httpx.ReadTimeout(IMAGE),
    ]
    for _ in range(3):
        with pytest.raises(ValueError) as err:
            enrich.read(FILE + "synthetic", enrich.FILE_HOSTS, 5)
        assert SIGN not in str(err.value) and err.value.__context__ is None
    assert len(api.requests) == 3


def test_b306_image_cleanup_and_no_implicit_vision(
    data, media, api, invoke, monkeypatch
):
    media.queue(
        complete(
            *[
                post(
                    str(i),
                    text,
                    images=[dict(image_id=str(i), original={"url": IMAGE})],
                )
                for i, text in enumerate(["长图", "低密度", "如下表", "复杂表格"])
            ]
        )
    )
    api.replies["/synthetic"] = [
        httpx.Response(200, content=str(i).encode()) for i in range(4)
    ]
    monkeypatch.setattr(
        enrich,
        "local_ocr",
        lambda raw: "短" if raw == b"1" else "合成文字长度足够只需使用本地识别",
    )
    invoke("run", "--live-zsxq", "--live-llm")
    before = rows(Attachment)
    assert [a.parse_status for a in before] == ["DONE"] + ["PENDING_REVIEW"] * 3
    assert all(
        a.parse_method == "local_ocr" and a.parse_version and a.parsed_text
        for a in before
    )
    assert all(
        data.path(a.local_cache_path).read_bytes() == a.image_id.encode()
        for a in before
    )
    assert len(list(data.path("cache").glob("*.image"))) == 4
    assert all(
        b"image_url" not in r.content and b"base64" not in r.content
        for r in calls(api, "open.bigmodel.cn")
    )
    api.day = "2027-01-18"
    media.queue(page())
    invoke("run", "--live-zsxq")
    assert not list(data.path("cache").glob("*.image"))
    assert [(a.parsed_text, a.parse_version) for a in rows(Attachment)] == [
        (a.parsed_text, a.parse_version) for a in before
    ]


def documents():
    import pymupdf

    book = openpyxl.Workbook()
    book.active.append(["合成表格"])
    for line in SENSITIVE.splitlines():
        book.active.append([line])
    output = io.BytesIO()
    book.save(output)
    with pymupdf.open() as doc:
        doc.new_page().insert_text((40, 40), "synthetic PDF\n" + MAIN + "\n" + IMAGE)
        return doc.tobytes(), output.getvalue()


def test_b307_on_demand_and_privacy(data, media, api, invoke, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    pdf, xlsx = documents()
    media.queue(
        complete(
            post(
                "1",
                "000001 项目甲中标\n#笔记链接# " + NOTE + "alpha\n" + SENSITIVE,
                images=[dict(image_id="8", large=dict(url=IMAGE))],
                files=[
                    dict(name="朗读.MP3"),
                    dict(file_id="1", name="合成.pdf"),
                    dict(file_id="2", name="合成.xlsx"),
                ],
                owner=dict(name=KEY),
            ),
            post(
                "2",
                "仅元数据",
                files=[dict(file_id="3", name="合成.pdf", header="首页索引")],
            ),
            post(
                "3",
                "",
                files=[
                    dict(file_id="4", name="模拟.pdf"),
                    dict(file_id="5", name="模拟.docx"),
                ],
            ),
            post("4", "简评", files=[dict(file_id="6", name="中标.xlsx")]),
        ),
        *(
            dict(resp_data=dict(download_url=FILE + kind + "?signature=" + SIGN))
            for kind in ("pdf", "xlsx", "broken", "xlsx")
        ),
    )
    monkeypatch.setattr(
        enrich, "local_ocr", lambda raw: "本地文字合成示例长度足够\n" + SENSITIVE
    )
    api.replies.update(
        {
            "/pdf": [httpx.Response(200, content=pdf)],
            "/xlsx": [httpx.Response(200, content=xlsx) for _ in range(2)],
            "/broken": [httpx.Response(200, content=b"not PDF")],
            "/synthetic": [httpx.Response(200, content=b"image")],
            "/yws/public/note/alpha": [
                httpx.Response(
                    200, json=dict(tl=MAIN, content="笔记正文\n" + SENSITIVE)
                )
            ],
        }
    )
    output = invoke("run", "--live-zsxq", "--live-llm")
    assert [x[3] for x in media.actions() if x[1] == "file-url"] == ["1", "2", "4", "6"]
    files = {a.file_id: a for a in rows(Attachment) if a.file_id}
    assert (
        files["1"].parse_method == "pymupdf"
        and "synthetic PDF" in files["1"].parsed_text
    )
    assert (
        files["2"].parse_method == "openpyxl" and "合成表格" in files["2"].parsed_text
    )
    assert "首页索引" in files["3"].index_text and len(files) == 6
    assert all(files[k].parse_status == "PENDING_REVIEW" for k in ("3", "4", "5"))
    assert "file:5" in rows(Run)[0].brief.split("④")[1]
    model = "\n".join(
        json.dumps(json.loads(r.content), ensure_ascii=False)
        for r in calls(api, "open.bigmodel.cn")
    )
    assert all(
        x in model
        for x in ("笔记正文", "本地文字", "合成表格", "synthetic PDF", "项目甲中标")
    )
    artifacts = [data.path("workbench.sqlite"), *data.path("reports").iterdir()]
    for secret in (
        MAIN,
        KEY,
        SIGN,
        "synthetic-name",
        "synthetic-stock",
        "invented-access",
        "?sign=",
        "?signature=",
    ):
        assert secret not in model + caplog.text + output
        assert all(secret.encode() not in path.read_bytes() for path in artifacts)


@pytest.mark.parametrize(
    "llm,market", [(False, False), (True, False), (False, True), (True, True)]
)
def test_b308_modes_inbox_tags_reports_api(data, media, api, invoke, llm, market):
    data.path("inbox/local.txt").write_text("东吴电新 000001 项目甲中标")
    media.queue(
        complete(
            *[
                post(str(i), text)
                for i, text in enumerate(
                    [
                        "#出处未知# 000001 项目甲中标",
                        "#小作文汇总# 000001 项目甲中标",
                        '<e type="hashtag" title="%23周观点%23"/> 项目甲中标',
                        "#产业链图谱# 模拟关系",
                        "#笔记链接# " + NOTE + "alpha",
                        "浙商新兴产业 000001 项目甲中标",
                    ]
                )
            ]
        )
    )
    api.replies["/yws/public/note/alpha"] = [
        httpx.Response(200, json={"content": "测算"})
    ]
    invoke(
        "run",
        "--live-zsxq",
        *(["--live-market"] if market else []),
        *(["--live-llm"] if llm else []),
    )
    (run,) = rows(Run)
    coverage = json.loads(run.coverage_json)
    assert coverage["inputs"] == 7 and coverage["market_ready"] is (
        True if market else None
    )
    assert bool(calls(api, "open.bigmodel.cn")) is llm
    assert bool(calls(api)) is market
    assert {t.source_channel for t in rows(Topic)} == {"zsxq", "manual_inbox"}
    assert {t.credibility_tag for t in rows(Topic)} == {
        "NORMAL",
        "UNVERIFIED_SOURCE",
        "RUMOR_ONLY",
        "SUPPLY_CHAIN_REF",
        "BACKGROUND",
    }
    assert rows(Note)[0].fetch_status == "DONE" and list(
        data.path("memory/supply_chains").glob("*.md")
    )
    assert any(e.status == "RUMOR_ONLY" and e.signal_score == 0 for e in rows(Event))
    assert data.path(f"reports/{run.run_id}.html").read_text() == run.html
    assert data.path(f"reports/{run.run_id}.txt").read_text() == run.brief
    with TestClient(create_app(), base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/runs").json()[0]["run_id"] == run.run_id


def test_b306_explicit_vision_budget_and_hash(media, api, invoke, monkeypatch):
    images = [b"\x89PNG\r\n\x1a\n" + bytes([i]) for i in range(5)]
    images.append(images[0] + MAIN.encode() + bytes([5]))
    options = dict(
        ZSXQ_VISION_ENABLED="true",
        FAST_LLM_BASE_URL=DS,
        FAST_LLM_MODEL="deepseek-flash",
        REASONING_LLM_API_KEY=KEY,
    )
    media.write(**options)
    invoke("run", "--live-zsxq", "--live-llm", code=2)
    media.write(
        **options,
        ZSXQ_VISION_SHA256=",".join(
            hashlib.sha256(raw).hexdigest() for raw in images[:4] + images[5:]
        ),
    )
    invoke("run", "--live-zsxq", code=2)
    assert not media.calls()
    media.queue(
        complete(
            *[
                post(str(i), text, images=[dict(image_id=str(i), url=IMAGE)])
                for i, text in enumerate(
                    ["长图", "长图", "如下表", "复杂表格", "未授权", "元数据异常"]
                )
            ]
        )
    )
    monkeypatch.setattr(
        enrich,
        "local_ocr",
        lambda raw: [
            "高密度合成文字足够长无需外送",
            "短",
            "高密度合成文字表格需要核验",
            "我的持仓 私人信息",
            "短",
            "短",
        ][raw[-1]],
    )
    api.replies["/synthetic"] = [httpx.Response(200, content=raw) for raw in images]
    api.replies["/chat/completions"] = [
        answer({"text": "视觉合成文字"}),
        httpx.Response(429),
    ] + [answer(SCREEN) for _ in images]
    invoke("run", "--live-zsxq", "--live-llm")
    assert [a.parse_status for a in rows(Attachment)] == ["DONE", "DONE"] + [
        "PENDING_REVIEW"
    ] * 4
    assert [u.status for u in rows(Usage) if u.stage == "vision"] == [
        "OK",
        "HTTP_ERROR",
    ]
    sent = [r for r in calls(api, "api.deepseek.com") if b"image_url" in r.content]
    assert len(sent) == 2 and all(
        b"base64" in r.content and SIGN.encode() not in r.content for r in sent
    )


@pytest.mark.parametrize("via", ["http", "file-url", "note"])
def test_b304_no_bypass_on_enrichment_denial(media, api, invoke, via):
    media.write(ZSXQ_GROUP_IDS="111,222")
    first = (
        post("1", "", files=[dict(name="附件.pdf", file_id="1")])
        if via == "file-url"
        else post("1", NOTE + "alpha")
    )
    media.queue(
        complete(first, post("2", images=[dict(image_id="2", url=IMAGE)])),
        {"code": 1059},
    )
    api.replies["/yws/public/note/alpha"] = [
        httpx.Response(429 if via == "http" else 500)
    ]
    invoke("run", "--live-zsxq")
    assert len(media.actions()) == (1 if via == "http" else 2)
    assert len(api.requests) == int(via != "file-url")
    assert all(not cp.continuous_watermark_time for cp in rows(Checkpoint))
    assert "RATE_LIMITED" in rows(Run)[0].brief.split("①")[0]


def test_b303_hard_limit_and_sticky_floor(ready, invoke):
    ready.queue(
        *(
            page(post(str(i), minutes=i), post("900", minutes=5000, sticky=True))
            for i in range(1, 17)
        )
    )
    invoke("run", "--live-zsxq")
    cp = rows(Checkpoint)[0]
    assert cp.pages_fetched == len(ready.actions()) == 15
    assert not cp.continuous_watermark_time and cp.resume_cursor == stamp(15)
    assert len(ready.waits) == 14 and all(2.5 <= s <= 5 for s in ready.waits)
    assert len(rows(Topic)) == 15
