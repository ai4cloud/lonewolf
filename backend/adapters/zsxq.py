"""One OpenCLI invocation per request. No shell, retries or untrusted diagnostics."""

import json
import random
import re
import time

from backend.adapters.live import unique
from backend.adapters.sync import instant, stop_reason
from backend.adapters.zsxq_enrich import AccessStop
from backend.adapters.zsxq_setup import command

CURSOR = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:?[0-9]{2})"
)


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9]+", value):
        raise ValueError("编号无效")
    return value


def timestamp(value):
    if not isinstance(value, str) or not CURSOR.fullmatch(value):
        raise ValueError("游标格式无效")
    return instant(value)


def validate_page(page):
    topics = page.get("resp_data", page)["topics"]
    if not isinstance(topics, list) or len(topics) > 20:
        raise ValueError
    previous = None
    for topic in topics:
        identifier(topic["topic_id"])
        stamp = timestamp(topic["create_time"])
        if type(topic.get("sticky", False)) is not bool:
            raise ValueError
        if not topic.get("sticky"):
            if previous and stamp > previous:
                raise ValueError
            previous = stamp
        talk = topic.get("talk", topic)
        if not isinstance(topic.get("title", ""), str):
            raise ValueError
        if not isinstance(talk.get("text", ""), str):
            raise ValueError
        for key in ("images", "files"):
            if not isinstance(talk.get(key, []), list):
                raise ValueError
            for item in talk.get(key, []):
                if not all(
                    isinstance(item.get(k, ""), str)
                    for k in ("name", "file_name", "first_page", "header")
                ):
                    raise ValueError
        for file in talk.get("files", []):
            name = file.get("name", file.get("file_name", ""))
            if not name.strip().lower().endswith(".mp3"):
                identifier(file["file_id"])
        for image in talk.get("images", []):
            identifier(image["image_id"])


class OpenCLI:
    def __init__(self, binary):
        self.binary = binary
        self.stopped = ""
        self.requests = 0
        self.files = 0

    def guarded(self, read):
        def call(*args):
            if self.stopped:
                raise RuntimeError("接入已停止")
            try:
                return read(*args)
            except AccessStop as exc:
                self.stopped = str(exc)
                raise

        return call

    def request(self, *args):
        if self.stopped:
            raise RuntimeError("已停止接入")
        try:
            raw = command(self.binary, *args, "-f", "json")
            value = json.loads(raw, object_pairs_hook=unique)
            if isinstance(value, list) and len(value) == 1:
                value = value[0]
            if not isinstance(value, dict):
                raise ValueError
            reason = stop_reason(value)
            if reason == "响应异常" and args[0] == "youdao":
                raise ValueError
            self.stopped = reason
            return value
        except TimeoutError:
            self.stopped = "TIMEOUT"
        except (ValueError, RuntimeError, RecursionError):
            if args[0] != "youdao":
                self.stopped = "响应异常"
        raise RuntimeError("接入中止")

    def page(self, group, cursor):
        args = ["zsxq", "sync", "--group", identifier(group)]
        if cursor is not None:
            timestamp(cursor)
            args.extend(["--cursor", cursor])
        self.requests += 1
        page = self.request(*args)
        if not self.stopped:
            validate_page(page)
        return page

    def file_url(self, path):
        if self.stopped:
            raise RuntimeError("接入已停止")
        matched = re.fullmatch(r"/v2/files/([0-9]+)/download_url", path)
        if not matched:
            raise ValueError("附件编号无效")
        if self.files:
            time.sleep(random.uniform(2.5, 5))
        self.files += 1
        response = self.request("zsxq", "file-url", "--id", matched[1])
        if self.stopped:
            raise ValueError("附件请求失败")
        return response.get("resp_data", response)["download_url"]


def probe_zsxq(config):
    client = OpenCLI(config.opencli)
    try:
        client.page(config.groups[0], None)
        if not client.stopped:
            print("通过 首组只读登录探测")
            return True
    except Exception:
        pass
    print("星球探测失败，请核对 Chrome 登录、桥接与访问权限，遇限流请停止")
    return False


def collect_groups(session, settings, ports, now, intake, skew, live, pool):
    """One shared page quota. Rotate groups by the last attempted run."""
    from dataclasses import replace

    from backend.adapters import zsxq_enrich as enrich
    from backend.adapters.sync import collect
    from backend.store import Checkpoint

    client = OpenCLI(live.opencli)
    ports = replace(
        ports,
        page=client.page,
        sleep=time.sleep,
        http_get=client.guarded(enrich.http_note),
        browser_note=lambda url: enrich.browser_note(client, url),
        image=client.guarded(enrich.image),
        download=client.guarded(enrich.download),
        ocr=enrich.local_ocr,
        file_url=client.file_url,
    )
    intake.ports = ports
    states = {
        g: session.get(Checkpoint, g) or Checkpoint(group_id=g) for g in live.groups
    }
    ordered = sorted(states.values(), key=lambda cp: cp.last_run_at)
    first = ordered[0]
    # Only the network call overlaps manual reading. All DB work and document
    # parsing stay on the single writer thread.
    pending = pool.submit(client.page, first.group_id, first.resume_cursor)
    intake.inbox(live)
    stopped = ""
    for index, prior in enumerate(ordered):
        group = prior.group_id
        remaining = settings.max_pages - client.requests
        if index and (stopped or remaining <= 0):
            cp = prior
            cp.last_run_status = "PARTIAL"
            cp.gap_note = "未拉取，" + (stopped or "触达总页限")
            cp.pages_fetched = cp.new_topics_count = cp.revisions = 0
            session.add(cp)
        else:
            intake.group = group
            if index:
                ports.sleep(random.uniform(2.5, 5))

            def page(group, cursor):
                nonlocal pending
                if pending is not None:
                    future, pending = pending, None
                    return future.result()
                return client.page(group, cursor)

            options = settings.model_copy(
                update=dict(
                    group=group, max_pages=remaining if index else settings.max_pages
                )
            )
            cp = collect(
                session,
                options,
                replace(ports, page=page),
                now,
                intake.ingest,
                skew,
                client=client,
            )
            if cp.gap_note:
                stopped = cp.gap_note
        states[group] = cp
        if cp.gap_note:
            intake.gaps.append(
                f"星球缺页 第{live.groups.index(group) + 1}组 {cp.gap_note}"
            )
    return list(states.values())
