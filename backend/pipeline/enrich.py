"""Stage 0. Normalise every channel into a versioned topic and located text."""

import hashlib
import html
import io
import random
import re
from datetime import timedelta
from urllib.parse import parse_qs, unquote, urlsplit

from sqlmodel import select

from backend.adapters.ports import missing, redact
from backend.adapters.sync import instant
from backend.store import Attachment, Note, Topic, TopicAttachment, TopicNote, dump

PENDING = "PENDING_REVIEW"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def decode(text):
    def replace(match):
        attrs = dict(re.findall(r"""(\w+)=["']([^"']*)["']""", match.group()))
        return (
            " "
            + unquote(attrs.get("title", ""))
            + " "
            + unquote(attrs.get("href", ""))
            + " "
        )

    return html.unescape(re.sub(r"<e\s[^>]*>", replace, text))


def signature(text):
    named = re.search(r"([\u4e00-\u9fa5]{2,6}证券)[·:：\s]*([\w]{1,12}团队)", text)
    short = re.search(r"(天风|东吴|浙商)(医药[\w]{0,6}团队|电新|新兴产业)", text)
    found = named or short
    return found.groups() if found else ("UNKNOWN", "UNKNOWN_TEAM")


def document(data, kind):
    if kind in ("txt", "md"):
        return data.decode("utf-8-sig"), "utf8"
    if kind == "pdf":
        import pymupdf

        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            pages = [p.get_text().strip() for p in pdf]
            if not all(pages):
                raise ValueError("含未读页面")
            return "\n".join(f"p{i} {p}" for i, p in enumerate(pages, 1)), "pymupdf"
    if kind == "xlsx":
        import openpyxl

        book = openpyxl.load_workbook(
            io.BytesIO(data), read_only=True, data_only=True, keep_links=False
        )
        try:
            lines = []
            for sheet in book:
                for i, row in enumerate(sheet.values, 1):
                    values = " ".join(str(c) for c in row if c is not None)
                    if values:
                        lines.append(f"{sheet.title}!{i} {values}")
            return "\n".join(lines), "openpyxl"
        finally:
            book.close()
    raise ValueError("不支持全文解析")


def note_fields(response):
    if isinstance(response, str):
        return response.strip(), ""
    body = response.get("content", response.get("body", ""))
    if isinstance(body, list):
        body = "\n".join(note_fields(x)[0] for x in body)
    if isinstance(body, dict):
        body = note_fields(body)[0]
    return body.strip(), response.get("tl") or response.get("title") or ""


URL = re.compile(r'https?://[^\s<>"，。；]+', re.I)


def links(text, strict=False):
    for url in dict.fromkeys(URL.findall(text)):
        if strict:
            from backend.adapters.zsxq_enrich import note_id

            try:
                yield "youdao", note_id(url), url
            except ValueError:
                yield "other_web", digest(url), ""
            continue
        parts = urlsplit(url)
        params = parse_qs(parts.query)
        params.update(parse_qs(parts.fragment.split("?")[-1]))
        key = params.get("id", [parts.path.rstrip("/").split("/")[-1]])[0]
        provider = (
            "youdao"
            if parts.netloc.lower() in ("note.youdao.com", "share.note.youdao.com")
            and re.fullmatch(r"[\w-]+", key)
            else "other_web"
        )
        yield provider, key if provider == "youdao" else digest(url), url


class Intake:
    def __init__(self, session, data, ports, now, group, gaps, *, live=None, rule=None):
        self.session, self.data, self.ports = session, data, ports
        self.now, self.group, self.gaps = now, group, gaps
        self.live, self.rule = live, rule
        self.inputs = {}
        self.notes = set()
        self.files = set()
        self.seen = set()
        for item in session.exec(
            select(Attachment).where(Attachment.local_cache_path != "")
        ):
            if instant(item.cached_at) <= now - timedelta(days=30):
                expected = "cache/" + digest(item.attachment_id) + ".image"
                if item.local_cache_path == expected:
                    self.data.path(expected).unlink(missing_ok=True)
                    item.local_cache_path = ""

    def clean(self, value):
        if not self.live:
            return value
        return redact(self.live.scrub(URL.sub("[链接]", value)))

    def note(self, provider, key, url):
        ident = provider + ":" + key
        n = self.session.get(Note, ident) or Note(
            id=ident,
            note_id=key,
            provider=provider,
            source_url=url,
            fetched_at=self.now.isoformat(),
        )
        if n.fetch_status == "DONE" or ident in self.notes:
            return n
        if provider == "youdao":
            if self.notes:
                self.ports.sleep(random.uniform(0.5, 1))
            for method, get in [
                (
                    "http_sev_j1",
                    lambda: self.ports.http_get(
                        f"https://share.note.youdao.com/yws/public/note/{key}?sev=j1",
                        {"Referer": url},
                    ),
                ),
                ("opencli_browser", lambda: self.ports.browser_note(url)),
            ]:
                try:
                    body, title = note_fields(get())
                    body, title = self.clean(body), self.clean(title)
                    if body:
                        n.extracted_text, n.note_title = body, title
                        n.fetch_status, n.fetch_method = "DONE", method
                        n.fetched_at = self.now.isoformat()
                        break
                except Exception:
                    continue
        self.notes.add(ident)
        self.session.add(n)
        self.session.flush()
        return n

    def attachment(self, obj, image, text):
        key = str(obj["image_id" if image else "file_id"])
        name = self.clean(obj.get("name", obj.get("file_name", "")).strip())
        kind = "image" if image else name.rsplit(".", 1)[-1].lower()
        ident = ("image:" if image else "file:") + key
        a = self.session.get(Attachment, ident) or Attachment(
            attachment_id=ident,
            image_id=key if image else None,
            file_id=None if image else key,
            file_name=name,
            file_size=obj.get("size", 0)
            if type(obj.get("size")) is int and 0 <= obj["size"] < 2**63
            else 0,
            kind=kind,
            index_text=self.clean(
                "\n".join(
                    [name, obj.get("first_page", ""), obj.get("header", "")]
                ).strip()
            ),
        )
        if a.parse_status == "DONE" or ident in self.files:
            return a
        if self.live and not image:
            from backend.pipeline.events import keywords

            signal = keywords(text + "\n" + a.index_text, self.rule)
            if kind not in ("pdf", "xlsx") or (
                text.strip()
                and signal["category"] == "other"
                and not signal["negative"]
                and not re.search("详见附|如下表", text)
            ):
                self.session.add(a)
                self.session.flush()
                return a
        try:
            if image:
                raw = self.ports.image(obj)
                path = "cache/" + digest(ident) + ".image"
                self.data.path(path).write_bytes(raw)
                a.cached_at = self.now.isoformat()
                a.local_cache_path = path
                a.parse_method = "local_ocr"
                recognized = ""
                try:
                    recognized = self.ports.ocr(raw).strip()
                    a.parsed_text = self.clean(recognized)
                except Exception:
                    a.parsed_text = ""
                if len(re.sub(r"\s", "", a.parsed_text)) < 12 or re.search(
                    "复杂表格|如下表", text
                ):
                    if self.ports.vision is not missing and recognized == a.parsed_text:
                        a.parsed_text = (
                            self.clean(self.ports.vision(raw).strip()) or a.parsed_text
                        )
                        a.parse_method = "vision"
                    else:
                        raise ValueError
            elif kind in ("pdf", "xlsx", "md", "txt"):
                url = self.ports.file_url(f"/v2/files/{key}/download_url")
                a.parsed_text, a.parse_method = document(self.ports.download(url), kind)
                a.parsed_text = self.clean(a.parsed_text)
                a.index_text += "\n" + a.parsed_text.partition("\n")[0]
            if a.parsed_text.strip():
                a.parse_status = "DONE"
        except Exception:
            a.parse_status = PENDING
        self.files.add(ident)
        self.session.add(a)
        self.session.flush()
        return a

    def inbox(self, live=None):
        for path in sorted(self.data.path("inbox").iterdir()):
            kind = path.suffix[1:].lower()
            if kind not in ("txt", "md", "pdf", "xlsx"):
                continue
            path = self.data.path(path)
            try:
                text, _ = document(path.read_bytes(), kind)
            except Exception:
                text = ""
            self.ingest(
                dict(
                    topic_id="inbox-" + digest(path.name),
                    title=live.scrub(decode(path.name)) if live else path.name,
                    text=live.scrub(decode(text)) if live else text,
                    create_time=self.now.isoformat(),
                ),
                manual=True,
                inbox_only=bool(live),
            )

    def ingest(self, payload, manual=False, inbox_only=False):
        key = str(payload["topic_id"])
        talk = payload.get("talk", payload)
        raw = (payload.get("title", "") + "\n" + talk.get("text", "")).strip()
        text = raw if inbox_only else decode(raw)
        images = talk.get("images", [])
        files = [
            f
            for f in talk.get("files", [])
            if not f.get("name", f.get("file_name", ""))
            .strip()
            .lower()
            .endswith(".mp3")
        ]
        strict = bool(self.live and not manual)
        urls = None
        if strict:
            urls = [
                (provider, nid, url)
                if self.clean(nid) == nid
                else ("other_web", digest(url), "")
                for provider, nid, url in links(text, strict=True)
            ]
            raw = text = self.clean(text)
            # Signed URLs, profile data and unused upstream fields never reach SQL.
            payload = dict(
                topic_id=key,
                title=self.clean(decode(payload.get("title", ""))),
                create_time=payload["create_time"],
                sticky=payload.get("sticky", False),
                text=text,
                notes=[nid for _, nid, _ in urls],
                images=[item["image_id"] for item in images],
                files=[item["file_id"] for item in files],
            )
        fingerprint = digest(
            dump(
                [
                    re.sub(
                        r"\?(?:sign|token|expires)=[^\s]+",
                        "",
                        text,
                        flags=re.IGNORECASE,
                    ),
                    [
                        (
                            str(x["file_id"]),
                            self.clean(x.get("name", x.get("file_name", ""))),
                        )
                        for x in files
                    ],
                    [str(x["image_id"]) for x in images],
                    *([payload["notes"]] if strict else []),
                ]
            )
        )
        if (key, fingerprint) in self.seen:
            return "duplicate"
        self.seen.add((key, fingerprint))
        last = self.session.exec(
            select(Topic)
            .where(Topic.topic_id == key)
            .order_by(Topic.content_version.desc())
        ).first()
        same = last and last.content_hash == fingerprint
        if same and last.enrichment_status == "DONE" and last.screen_status == "DONE":
            return "duplicate"
        tags = re.findall(r"#[^#\n]+#", text)
        tag = next(
            (
                v
                for k, v in [
                    ("#小作文汇总#", "RUMOR_ONLY"),
                    ("#出处未知#", "UNVERIFIED_SOURCE"),
                    ("#产业链图谱#", "SUPPLY_CHAIN_REF"),
                    ("#周观点#", "BACKGROUND"),
                ]
                if k in tags
            ),
            "NORMAL",
        )
        if "#产业链图谱#" in tags:
            self.data.path("memory/supply_chains/" + fingerprint + ".md").write_text(
                text
            )
        t = (
            last
            if same
            else Topic(
                topic_id=key,
                content_version=last.content_version + 1 if last else 1,
                group_id="manual" if manual else self.group,
                source_channel="manual_inbox" if manual else "zsxq",
                create_time=payload["create_time"],
                first_seen_at=self.now.isoformat(),
                sticky=payload.get("sticky", False),
                raw_text=raw,
                clean_text=text,
                content_hash=fingerprint,
                hashtags_json=dump(tags),
                credibility_tag=tag,
                raw_payload_json=dump(payload),
                broker_org=signature(text)[0],
                analyst_team=signature(text)[1],
                enrichment_status="DONE",
            )
        )
        self.session.add(t)
        self.session.flush()
        refs = [
            dict(
                topic_id=key,
                version=t.content_version,
                anchor=payload.get("title") or "正文",
                text=text,
            )
        ]
        unread = []
        try:
            if urls is None:
                urls = list(links(text))
        except ValueError:
            urls = []
            unread.append("链接无效")
        if inbox_only and urls:
            self.gaps.append(f"{key} 仅处理本地正文，未读取外部链接")
            urls = []
        if "#笔记链接#" in tags and not urls:
            unread.append("笔记链接空")
        for provider, nid, url in urls:
            n = self.note(provider, nid, url)
            self.session.merge(TopicNote(topic_pk=t.id, id=n.id))
            refs.append(
                dict(
                    topic_id=key,
                    note_id=nid,
                    anchor=n.note_title or "笔记正文",
                    text=n.extracted_text,
                )
            )
            if n.fetch_status != "DONE":
                unread.append("note_id=" + nid)
        for image, objects in [(True, images), (False, files)]:
            for obj in objects:
                a = self.attachment(obj, image, text)
                self.session.merge(
                    TopicAttachment(topic_pk=t.id, attachment_id=a.attachment_id)
                )
                refs.append(
                    dict(
                        topic_id=key,
                        attachment_id=a.attachment_id,
                        anchor=a.file_name or "图像 OCR",
                        text=a.index_text + "\n" + a.parsed_text,
                    )
                )
                if a.parse_status != "DONE":
                    unread.append("attachment_id=" + a.attachment_id)
        if (manual and not talk.get("text", "").strip()) or (
            not text.strip() and len(refs) == 1
        ):
            unread.append("正文空或未解析")
        t.enrichment_status = PENDING if unread else "DONE"
        self.gaps.extend(f"{key} 未读 {x}" for x in unread)
        if t.analyst_team == "UNKNOWN_TEAM":
            t.broker_org, t.analyst_team = signature("\n".join(r["text"] for r in refs))
        self.inputs[t.id] = (t, refs)
        return "duplicate" if same else "revision" if last else "new"
