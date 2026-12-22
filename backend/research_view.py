"""Read models shared by the workbench and batch report."""

import json
import re
from collections import Counter
from decimal import Decimal, localcontext

from sqlalchemy import text
from sqlmodel import select

from backend.stock_names import resolve
from backend.store import Decision, Feedback, Observation, Snapshot, Topic

VERIFIED = {"VERIFIED_FILING", "CROSS_VERIFIED"}
LABELS = {
    "PENDING_REVIEW": "待核",
    "PENDING": "待核",
    "ARCHIVED": "留档",
    "READY": "待精研",
    "UNVERIFIED_SOURCE": "出处未知",
    "RATE_LIMITED": "触达频率限制",
    "DUPLICATE": "同股重复",
    "NO_MA888": "关闭 MA888",
    "UNKNOWN_TEAM": "团队待核",
    "manual_inbox": "本地收件箱",
    "zsxq": "知识星球",
    "base_score": "基础分",
    "tag_multiplier": "标签系数",
    "broker_override": "券商权重",
    "signal_score": "初筛分",
    "UNKNOWN_PENDING": "排雷资料待核",
    "REJECT_BELOW_MA888": "MA888 深破或长期破位",
    "NEGATIVE_UPDATE": "反向变化",
    "VERIFIED_FILING": "正式披露",
    "CROSS_VERIFIED": "交叉验证",
    "UNVERIFIED": "未核验",
    "POSITIVE": "正向催化",
    "RESEARCHED": "已精研",
    "SUPPLY_CHAIN_REF": "供应链旁证",
    "BACKGROUND": "背景资料",
    "RUMOR_ONLY": "传闻",
    "NORMAL": "常规",
    "OFFENSE": "进攻",
    "DEFENSE": "防守",
    "NEUTRAL": "中性",
    "PICK": "精选",
    "EDGE": "备选",
    "BLOCKED": "拦截",
    "MA888_INSTANT_BOUNCE": "点刹",
    "MA888_BASE_BREAKOUT": "蓄势突破",
    "MA888_APPROACHING": "上方逼近",
    "MA888_SHALLOW_BREAK": "浅破",
    "MA888_PROLONGED_OR_DEEP_BELOW": "深破或长期破位",
    "INSUFFICIENT_HISTORY": "历史不足",
    "MA888_ON_LINE_NEUTRAL": "贴线中性",
    "MA888_ABOVE_NORMAL": "线上常态",
    "MISSED_OPEN": "错过开盘",
    "PARTIAL": "部分完成",
    "CURSOR_STUCK": "分页游标停滞",
    "DISABLED": "未启用",
    "BUDGET": "预算限制",
    "INVALID": "校验失败",
    "ERROR": "处理失败",
    "OK": "已完成",
    "FAILED": "处理失败",
    "TIMEOUT": "超时",
    "UNKNOWN_ORG": "机构待核",
    "major_order": "订单与中标",
    "earnings_surprise": "业绩变化",
    "price_hike": "产品涨价",
    "capacity_ramp": "产能放量",
    "other": "其他变化",
}
ENUM = re.compile(r"\b(" + "|".join(LABELS) + r")\b")


def label(value):
    return ENUM.sub(lambda match: LABELS[match[0]], value)


def display_items(value):
    """Historical summaries serialized lists into strings. Keep raw API fields intact."""
    if not isinstance(value, str) or not value.startswith("["):
        return value
    try:
        parsed = json.loads(value)
    except ValueError:
        return value
    return parsed if isinstance(parsed, list) else value


def gap_text(value):
    parts = []
    decoder = json.JSONDecoder()
    rest = value
    while "[" in rest:
        before, tail = rest.split("[", 1)
        parts.append(before)
        try:
            items, end = decoder.raw_decode("[" + tail)
        except ValueError:
            parts.append("[")
            rest = tail
            continue
        parts.append("、".join(str(item) for item in items))
        rest = tail[end - 1 :]
    return "".join(parts) + rest


def event_view(event):
    result = {
        key.removesuffix("_json"): (
            json.loads(value)
            if key.endswith("_json") or key == "falsification_conditions"
            else value
        )
        for key, value in event.model_dump().items()
    }

    # The historical field counts distinct announcement IDs or one event cluster.
    # Keep it intact for existing clients and expose its display meaning separately.
    facts = result["independent_source_count"]
    announcements = result["announcement_ids"]
    if announcements and facts == len(set(announcements)):
        fact_basis = "按公告编号去重"
    elif not announcements and facts == 1:
        fact_basis = "暂无公告编号，按合并事件记 1"
    else:
        fact_basis = "计数依据待核"
    return result | dict(
        original_fact_count=facts,
        original_fact_basis=fact_basis,
        assumptions=display_items(result["inferred_impact_and_assumptions"]),
    )


def decisions(s, run, events):
    related = {
        (ref.get("topic_id"), ref.get("version"))
        for event in events
        for ref in event["evidence_refs"]
        if ref.get("topic_id")
    }
    items = []
    for d, t in s.exec(
        select(Decision, Topic)
        .join(Topic, Topic.id == Decision.topic_pk)
        .where(Decision.run_id == run.run_id)
        .order_by(Decision.topic_pk)
    ):
        entered = (t.topic_id, t.content_version) in related
        pending = (
            "PENDING_REVIEW" in d.reason or t.enrichment_status == "PENDING_REVIEW"
        )
        noise = (
            not entered
            and not pending
            and d.reason.partition(" → ")[0]
            in {"无硬催化", "低分留档", "SUPPLY_CHAIN_REF", "BACKGROUND", "RUMOR_ONLY"}
        )
        items.append(
            dict(
                reason=d.reason,
                refs=json.loads(d.refs_json),
                scores=json.loads(d.scores_json),
                broker_org=t.broker_org,
                analyst_team=t.analyst_team,
                credibility_tag=t.credibility_tag,
                source_channel=t.source_channel,
                entered=entered,
                pending=pending or not entered and not noise,
                noise=noise,
            )
        )
    return items


def metadata(run, coverage):
    record = coverage.get("display") or {}
    mode = record.get("mode")
    if mode == "demo":
        title = "离线演示"
    elif mode == "live":
        sources = [
            source
            for source in (
                "星球" if record.get("zsxq") else None,
                record.get("model"),
                "行情" if record.get("market") else None,
            )
            if source
        ]
        title = "真实数据"
        if sources:
            title += " · " + ("全量三源" if len(sources) == 3 else " + ".join(sources))
    else:
        title = "历史批次 · 来源待核"
    return dict(
        mode=mode or "unknown",
        mode_label=title,
        market_enabled=record.get("market"),
        market_as_of=record.get("market_as_of")
        or (run.run_date if coverage.get("market_ready") is True else None),
    )


def summary(s, run, coverage, events, routes, gaps):
    record = coverage.get("display") or {}
    cutoff = record.get("usage_day") or run.cutoff[:10]
    columns = {r[1] for r in s.exec(text("pragma table_info(llm_usage_log)"))}
    exact = "exact_cny" if "exact_cny" in columns else "null"
    with localcontext() as ctx:
        ctx.prec = 80
        charges = list(
            s.execute(
                text(
                    f"select run_id, day, cost_cny, {exact} from llm_usage_log "
                    "where day = :day or run_id = :run"
                ),
                {"day": cutoff, "run": run.run_id},
            )
        )
        totals = [
            sum(
                (Decimal(row[3] or str(row[2])) for row in charges if row[i] == key),
                Decimal(0),
            )
            for i, key in ((0, run.run_id), (1, cutoff))
        ]
        budget = Decimal(record["budget_cny"]) if "budget_cny" in record else None
        remaining = budget - totals[1] if budget is not None else None
    count = coverage.get("inputs", len(routes))
    noise = sum(d["noise"] for d in routes)
    directions = Counter(
        e["event_direction"] for e in events if e["status"] == "RESEARCHED"
    )
    checkpoints = coverage.get("checkpoints") or [coverage.get("checkpoint") or {}]
    missing = any(cp.get("gap_note") for cp in checkpoints)
    status = {cp.get("last_run_status") for cp in checkpoints}
    zsxq = (
        "有缺页"
        if missing
        else (
            "无缺页"
            if status == {"OK"}
            else "未启用"
            if status == {"DISABLED"}
            else "状态待核"
        )
    )
    return metadata(run, coverage) | dict(
        inputs=count,
        noise=noise,
        noise_rate=noise / count if count else None,
        researched=sum(directions.values()),
        positive=directions["POSITIVE"],
        negative=directions["NEGATIVE_UPDATE"],
        reverse_alerts=sum(e["event_direction"] == "NEGATIVE_UPDATE" for e in events),
        run_cost_cny=format(totals[0], "f")
        if any(r[0] == run.run_id for r in charges) or record
        else None,
        day_cost_cny=format(totals[1], "f")
        if any(r[1] == cutoff for r in charges) or record
        else None,
        budget_cny=format(budget, "f") if budget is not None else None,
        remaining_cny=format(remaining, "f") if remaining is not None else None,
        usage_day=cutoff,
        zsxq_status=zsxq,
        zsxq_has_gap=missing,
        pending=len(gaps),
    )


def observations(s, run):
    return list(
        s.exec(
            select(Observation)
            .where(Observation.run_id == run.run_id, Observation.arm == "A")
            .order_by(Observation.rank, Observation.ticker, Observation.event_id)
        )
    )


def structured(s, run, events, gaps, coverage):
    by_id = {e["event_id"]: e for e in events}
    obs = observations(s, run)
    snap = s.get(Snapshot, run.run_id)
    snapshot = json.loads(snap.inputs) if snap else {}
    rejected = snapshot.get("rejected", {})

    def short(event):
        return {
            k: event[k]
            for k in (
                "event_id",
                "tickers",
                "fact_summary",
                "verification_level",
                "priority",
            )
        }

    technical_ready = coverage.get("market_ready") is True or bool(snap)
    picks = (
        [
            short(by_id[o.event_id]) | {"state": o.state}
            for o in obs
            if o.pool == "PICK" and o.event_id in by_id
        ]
        if technical_ready
        else [
            short(e)
            for e in events
            if e["status"] == "RESEARCHED"
            and e["verification_level"] in VERIFIED
            and e["event_direction"] == "POSITIVE"
        ]
    )
    blocked = [
        short(by_id[o.event_id]) | {"reasons": json.loads(o.reasons)}
        for o in obs
        if o.pool == "BLOCKED" and o.event_id in by_id
    ] + [
        short(by_id[event_id]) | {"reasons": entry["reasons"]}
        for event_id, entry in rejected.items()
        if event_id in by_id
    ]
    grouped = group_gaps(gaps)
    return dict(
        negatives=[
            short(e) for e in events if e["event_direction"] == "NEGATIVE_UPDATE"
        ],
        picks=picks,
        technical_ready=technical_ready,
        market_context=snapshot.get("breadth"),
        blocked=blocked,
        gaps=[
            dict(category=category, items=items) for category, items in grouped.items()
        ],
    )


def group_gaps(gaps):
    categories = {}
    for gap in gaps:
        category = (
            "星球与缺页"
            if "星球缺页" in gap
            else "附件与图片"
            if any(word in gap for word in ("附件", "图片", "OCR"))
            else "外链与公告"
            if any(word in gap for word in ("外链", "公告"))
            else "行情与规则"
            if any(word in gap for word in ("行情", "marketdb", "精选", "排雷", "开盘"))
            else "内容与核验"
        )
        categories.setdefault(category, []).append(gap_text(gap))
    return categories


def ticker_codes(events):
    return {code for event in events for code in event["tickers"]}


def event_feedback(s, run):
    return {
        row.item: row.action
        for row in s.exec(select(Feedback).where(Feedback.run_id == run.run_id))
    }


def named(s, run, events):
    return resolve(s, ticker_codes(events), run)
