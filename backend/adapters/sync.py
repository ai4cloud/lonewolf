"""Single-writer replay. Checkpoint and imported records share a transaction."""

import random
from datetime import UTC, datetime, timedelta

from backend.store import Checkpoint


def instant(value):
    dt = datetime.fromisoformat(value)
    if not dt.tzinfo:
        raise ValueError("需要时区")
    return dt.astimezone(UTC)


def stop_reason(response):
    codes = {str(response.get(key)) for key in ("status", "code")}
    if codes & {"429", "1059"}:
        return "RATE_LIMITED"
    if codes & {"401", "403", "1001"} or response.get("logged_in") is False:
        return "AUTH_EXPIRED"
    if response.get("succeeded") is False or response.get("status", 200) != 200:
        return "响应异常"
    data = response.get("resp_data")
    if isinstance(data, dict) and data.get("logged_in") is False:
        return "AUTH_EXPIRED"
    return ""


def collect(session, settings, ports, now, ingest, skew_seconds, *, client=None):
    group = settings.group
    cp = session.get(Checkpoint, group) or Checkpoint(group_id=group)
    session.add(cp)
    cp.pages_fetched = cp.new_topics_count = cp.revisions = 0
    cp.last_run_at = now.isoformat()
    cp.gap_note = ""
    if not settings.zsxq:
        cp.last_run_status = "DISABLED"
        if cp.lower:
            cp.gap_note = "上轮缺页未补"
        return cp

    old = cp.continuous_watermark_time
    cp.lower = (
        cp.lower
        or (
            (instant(old) - timedelta(minutes=5)) if old else now - timedelta(days=3)
        ).isoformat()
    )
    cp.upper = cp.upper or now.isoformat()
    floor = instant(cp.lower)
    cp.last_run_status = "PARTIAL"
    cp.gap_note = "触达页限"
    for i in range(settings.max_pages):
        if i:
            ports.sleep(random.uniform(2.5, 5))
        try:
            response = ports.page(group, cp.resume_cursor)
            reason = stop_reason(response)
            if reason in ("RATE_LIMITED", "AUTH_EXPIRED"):
                cp.last_run_status = cp.gap_note = reason
                break
            if reason:
                raise ValueError
            page = response.get("resp_data", response)["topics"]
            if not isinstance(page, list):
                raise ValueError
            rows = [(instant(t["create_time"]), t) for t in page]
            for stamp, topic in rows:
                if (
                    stamp > now + timedelta(seconds=skew_seconds)
                    or not isinstance(topic.get("topic_id"), str)
                    or not topic["topic_id"]
                ):
                    raise ValueError
                talk = topic.get("talk", topic)
                if not isinstance(talk.get("text", ""), str):
                    raise ValueError
                for collection, key in (("images", "image_id"), ("files", "file_id")):
                    for item in talk.get(collection, []):
                        if key == "file_id" and item.get(
                            "name", item.get("file_name", "")
                        ).strip().lower().endswith(".mp3"):
                            continue
                        if not isinstance(item.get(key), str):
                            raise ValueError
            cp.pages_fetched += 1
        except Exception:
            cp.gap_note = (client and client.stopped) or "网络中断或响应异常"
            break
        for stamp, t in rows:
            if stamp >= floor:
                change = ingest(t)
                cp.new_topics_count += change == "new"
                cp.revisions += change == "revision"
        rows = [(stamp, t) for stamp, t in rows if not t.get("sticky")]
        if client and client.stopped:
            cp.gap_note = client.stopped
            if client.stopped in ("AUTH_EXPIRED", "RATE_LIMITED"):
                cp.last_run_status = client.stopped
            break
        if (rows and rows[-1][0] <= floor) or (not page and not old):
            cp.continuous_watermark_time = cp.upper
            cp.resume_cursor = cp.lower = cp.upper = None
            cp.last_run_status = "OK"
            cp.gap_note = ""
            break
        # Inclusive cursors can return another item in the same millisecond.
        # Process it before declaring a stall. Never subtract a millisecond.
        if not rows or (cp.resume_cursor and rows[-1][0] >= instant(cp.resume_cursor)):
            cp.last_run_status = cp.gap_note = "CURSOR_STUCK"
            cp.resume_cursor = None
            break
        cp.resume_cursor = rows[-1][1]["create_time"]
    return cp
