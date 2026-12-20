"""Screen, query the coverage union, cluster, then research once per event."""

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from pydantic import Field
from sqlalchemy import literal_column
from sqlmodel import select

from backend.adapters.model import Research, Screen, Strict, simulated_research
from backend.adapters.sync import instant
from backend.pipeline.enrich import PENDING
from backend.positions import portfolio
from backend.store import Decision, Event, Filing, SourceProfile, Watch, dump


class Announcement(Strict):
    announcement_id: str = Field(min_length=1)
    ticker: str = Field(pattern=r"^\d{6}$")
    title: str = Field(min_length=1)
    published_at: str
    body: str = ""
    anchor: str = ""
    official: bool = False


def keywords(text, rule, ticker=""):
    negative = any(word in text for word in rule["negative_update_keywords"])
    expressions = {
        "earnings_surprise": "业绩预告|业绩快报|超预期|业绩下修",
        "price_hike": "涨价|提价|价格上调",
        "major_order": "订单|大单|中标|合同",
        "capacity_ramp": "投产|产能|扩产|达产",
    }
    category = next(
        (k for k in rule["allowed_categories"] if re.search(expressions[k], text)),
        "other",
    )
    if category == "other" and "项目" in text and negative:
        category = "major_order"
    code = re.search(r"(?<!\d)(\d{6})(?!\d)", text)
    obj = re.search(
        r"(?:项目|产品|品种)[：:\s]*([A-Za-z0-9]+|[甲乙丙丁戊己庚辛壬癸]|[\u4e00-\u9fff]{2,8}?(?=中标|取消|涨价|延期|\s|$))",
        text,
    )
    if not obj:
        obj = re.search(r"([甲乙丙丁戊己庚辛壬癸]|[A-Za-z0-9]+)(?:项目|产品)", text)
    if not obj:
        obj = re.search(r"(?:中标|取消|撤回|终止|延期)([甲乙丙丁戊己庚辛壬癸])", text)
    base = rule["fallback_base_scores"][
        "negative" if negative else "other" if category == "other" else "hard"
    ]
    return dict(
        category=category,
        ticker=ticker or (code[1] if code else ""),
        project=obj[1] if obj else "",
        negative=negative,
        base_score=base,
    )


@dataclass
class Signal:
    screen: Screen
    refs: list
    date: str
    breakdown: dict
    source: str = ""
    tag: str = "NORMAL"
    unread: bool = False
    decision: Decision | None = None

    @property
    def key(self):
        s = self.screen
        return dump([s.ticker or self.refs[0].get("topic_id"), s.category, s.project])

    @property
    def score(self):
        return self.breakdown["signal_score"]


def score(base, tags, source, weights):
    factors = weights["tag_multipliers"]
    mult = min((factors[t] for t in tags if t in factors), default=1)
    broker = weights["broker_overrides"].get(source, weights["default_broker_weight"])
    return dict(
        base_score=base,
        tag_multiplier=mult,
        broker_override=broker,
        signal_score=min(100, base * mult * broker),
    )


def screen_topics(session, inputs, run, rules, ports, meter, gaps):
    rule = rules["event_filter"]
    signals = []
    for topic, refs in inputs.values():
        text = "\n".join(r["text"] for r in refs)
        baseline = keywords(text, rule)
        result, status = meter.call(
            ports.fast, topic.topic_id, Screen, refs, lambda baseline=baseline: baseline
        )
        if not result:
            result = Screen(**baseline)
        # Models can add leads, never suppress literal reversals or invent codes.
        if result.ticker and result.ticker not in text:
            status = "INVALID"
            result = Screen(**baseline)
        result.negative |= baseline["negative"]
        result.ticker = result.ticker or baseline["ticker"]
        if not result.project or result.project not in text:
            result.project = baseline["project"]
        if result.category == "other":
            result.category = baseline["category"]
        source = topic.broker_org + "::" + topic.analyst_team
        if topic.screen_status == "PENDING":
            profile = session.get(SourceProfile, source) or SourceProfile(
                source_key=source
            )
            profile.total_topics += 1
            profile.hard_catalyst_hits += result.category in rule["allowed_categories"]
            session.add(profile)
        scores = score(
            result.base_score,
            json.loads(topic.hashtags_json),
            source,
            rules["source_weights"],
        )
        unread = topic.enrichment_status == PENDING or (
            status != "OK" and (meter.inbox_only or status != "BUDGET")
        )
        if status != "OK":
            gaps.append(f"{topic.topic_id} 初筛 {status} 关键词兜底")
        topic.screen_status = PENDING if unread else "DONE"
        d = Decision(
            run_id=run.run_id,
            topic_pk=topic.id,
            reason="",
            scores_json=dump(scores),
            refs_json=dump(refs),
        )
        session.add(d)
        sig = Signal(
            result,
            refs,
            topic.create_time,
            scores,
            source,
            topic.credibility_tag,
            unread,
            d,
        )
        if result.negative:
            d.reason = "NEGATIVE_UPDATE"
        elif sig.tag in ("SUPPLY_CHAIN_REF", "BACKGROUND", "RUMOR_ONLY"):
            d.reason = sig.tag
        elif result.category == "other":
            d.reason = "无硬催化"
        elif sig.score < rule["min_signal_score"]:
            d.reason = "低分留档"
        else:
            d.reason = "硬催化"
        if unread:
            d.reason += " " + PENDING
        if result.negative or result.category != "other" or unread:
            signals.append(sig)
    return signals


def filings(session, run, signals, watch, settings, ports, rule, now, gaps):
    targets = watch | {
        s.screen.ticker
        for s in signals
        if s.screen.ticker
        and not s.screen.negative
        and s.screen.category in rule["allowed_categories"]
        and s.score >= rule["min_signal_score"]
        and s.tag not in ("RUMOR_ONLY", "BACKGROUND", "SUPPLY_CHAIN_REF")
    }
    since = (now - timedelta(days=rule["cluster_window_days"])).isoformat()
    for tickers in session.exec(
        select(Event.tickers_json).where(
            Event.created_at >= since,
            Event.created_at <= run.cutoff,
            Event.event_direction == "POSITIVE",
            Event.status.in_(["RESEARCHED", "PENDING_REVIEW"]),
        )
    ):
        targets.update(json.loads(tickers))
    coverage = dict(
        targets=sorted(targets),
        tracking_since=since,
        until=run.cutoff,
        enabled=settings.announcements,
        failed=[],
    )
    if not settings.announcements:
        if targets:
            gaps.append("公告未启用 " + ",".join(sorted(targets)))
        return coverage
    seen = set()
    for ticker in sorted(targets):
        try:
            for raw in ports.announcements(ticker, run.cutoff):
                a = Announcement.model_validate(raw)
                unlocated = a.anchor.strip() in ("", "标题", "全文", "未定位")
                if not a.body.strip() or unlocated:
                    a.official = False
                if a.ticker != ticker:
                    raise ValueError
                if instant(a.published_at) > now or a.announcement_id in seen:
                    continue
                seen.add(a.announcement_id)
                previous = session.exec(
                    select(Filing)
                    .where(Filing.announcement_id == a.announcement_id)
                    .order_by(Filing.fetched_at.desc())
                ).first()
                if previous and all(
                    getattr(previous, k) == v for k, v in a.model_dump().items()
                ):
                    continue
                session.add(
                    Filing(**a.model_dump(), run_id=run.run_id, fetched_at=run.cutoff)
                )
                text = a.title + "\n" + a.body
                result = Screen(**keywords(text, rule, ticker))
                ref = dict(
                    announcement_id=a.announcement_id,
                    anchor=(a.anchor or "未定位") if a.body.strip() else "标题",
                    text=text,
                    official=a.official,
                    title_only=not a.body.strip() or unlocated,
                    unlocated=bool(a.body.strip() and unlocated),
                )
                if result.negative or result.category != "other":
                    signals.append(
                        Signal(
                            result,
                            [ref],
                            a.published_at,
                            dict(
                                base_score=result.base_score,
                                signal_score=result.base_score,
                                broker_override=1,
                                tag_multiplier=1,
                            ),
                        )
                    )
        except Exception:
            gaps.append(ticker + " 公告未查全")
            coverage["failed"].append(ticker)
    return coverage


def groups(signals, days):
    buckets = defaultdict(list)
    for sig in sorted(signals, key=lambda s: instant(s.date)):
        # Keep rumor/background out of corroborating groups even at identical scores.
        tag = (
            sig.tag
            if sig.tag in ("RUMOR_ONLY", "BACKGROUND", "SUPPLY_CHAIN_REF")
            else ""
        )
        key = (sig.key, sig.screen.negative, tag)
        clusters = buckets[key]
        if not clusters or instant(sig.date) - instant(
            clusters[-1][0].date
        ) > timedelta(days=days):
            clusters.append([])
        clusters[-1].append(sig)
    return sorted(
        (g for clusters in buckets.values() for g in clusters),
        key=lambda g: g[0].screen.negative,
    )


def build(session, run, group, watch, rule, *, inbox_only=False):
    first = group[0]
    s = first.screen
    score = max(i.score for i in group)
    blocked = first.tag in ("RUMOR_ONLY", "BACKGROUND", "SUPPLY_CHAIN_REF")
    refs = [
        dict(
            r,
            breakdown=i.breakdown,
            source=i.source,
            tag=i.tag,
            published_at=i.date,
            unread=i.unread,
        )
        for i in group
        for r in i.refs
    ]
    parent = None
    if not blocked and s.ticker:
        previous = session.exec(
            select(Event)
            .where(
                Event.cluster_key == first.key,
                Event.event_direction == "POSITIVE",
                Event.created_at <= run.cutoff,
                Event.status.not_in(["RUMOR_ONLY", "BACKGROUND", "SUPPLY_CHAIN_REF"]),
            )
            .order_by(Event.created_at.desc(), literal_column("rowid").desc())
        ).first()
        if previous:
            if s.negative:
                parent = previous.event_id
            else:
                # Only carry still-current evidence within the original time
                # window. A revised topic or filing replaces its previous text.
                newest = max(instant(i.date) for i in group)
                earliest = newest - timedelta(days=rule["cluster_window_days"])
                old = json.loads(previous.evidence_refs_json)
                current = {(r.get("topic_id"), r.get("announcement_id")) for r in refs}
                eligible = [
                    r for r in old if earliest <= instant(r["published_at"]) <= newest
                ]
                if eligible and not inbox_only:
                    parent = previous.event_id
                    refs.extend(
                        r
                        for r in eligible
                        if (r.get("topic_id"), r.get("announcement_id")) not in current
                    )
    topics = sorted({r["topic_id"] for r in refs if "topic_id" in r})
    ids = sorted({r["announcement_id"] for r in refs if "announcement_id" in r})
    sources = sorted(
        {
            r["source"]
            for r in refs
            if r["source"] and not r["source"].endswith("UNKNOWN_TEAM")
        }
    )
    reliable = {
        r["source"].split("::")[0].removesuffix("证券")
        for r in refs
        if r["source"] in sources and r["tag"] == "NORMAL"
    }
    unknown = any(r["tag"] == "UNVERIFIED_SOURCE" for r in refs)
    official = any(r.get("official") for r in refs)
    pending = []
    if any(r["unread"] for r in refs):
        pending.append("未读或初筛失败")
    if any(r.get("title_only") for r in refs):
        pending.extend(["金额", "期间"])
    if any(
        "announcement_id" in r
        and (r.get("unlocated") or not r.get("title_only"))
        and not r.get("official")
        for r in refs
    ):
        pending.append("正式披露及定位")
    if not s.ticker:
        pending.append("标的")
    if not pending and official and not blocked:
        level = "VERIFIED_FILING"
    elif pending:
        level = "PENDING"
    elif not blocked and len(reliable) >= 2:
        level = "CROSS_VERIFIED"
    else:
        level = "UNVERIFIED"
    if s.negative:
        status = "NEGATIVE_UPDATE"
    elif blocked:
        status = first.tag
    elif pending or (level == "UNVERIFIED" and unknown):
        status = PENDING
        if not pending:
            pending.append("出处未交叉验证")
    elif score < rule["min_signal_score"] or s.category == "other":
        status = "ARCHIVED"
    else:
        status = "READY"
    main = next(
        (r for r in refs if r.get("official")), max(refs, key=lambda r: len(r["text"]))
    )
    summary = main["text"][:180]
    if s.negative:
        # An attachment or the end of a long article may contain the only
        # reversal. Keep the offending phrase in the mobile preview.
        for ref in sorted(refs, key=lambda r: not r.get("official")):
            match = re.search(
                "|".join(map(re.escape, rule["negative_update_keywords"])), ref["text"]
            )
            if match:
                summary = ref["text"][max(0, match.start() - 75) : match.end() + 90]
                break
    return Event(
        run_id=run.run_id,
        rules_version=run.rules_version,
        created_at=run.cutoff,
        cluster_key=first.key,
        parent_event_id=parent,
        event_direction="NEGATIVE_UPDATE" if s.negative else "POSITIVE",
        category=s.category,
        tickers_json=dump([s.ticker] if s.ticker else []),
        fact_summary=summary,
        verification_level=level,
        pending_fields_json=dump(pending),
        source_count=len(sources),
        independent_source_count=len(ids) or 1,
        source_keys_json=dump(sources),
        topic_ids_json=dump(topics),
        announcement_ids_json=dump(ids),
        evidence_refs_json=dump(refs),
        signal_score=score,
        status=status,
        priority=s.ticker in watch,
    )


def research(event, meter, ports, rule, lessons):
    refs = json.loads(event.evidence_refs_json)
    if meter.calls >= rule["deep_research_budget_max"]:
        result, error = None, "精研名额已满"
    else:
        result, error = meter.call(
            ports.deep,
            event.event_id,
            Research,
            refs,
            lambda: simulated_research(refs, event.category),
            lessons=lessons,
        )
    if not result:
        event.status = PENDING
        event.pending_fields_json = dump(
            [*json.loads(event.pending_fields_json), error]
        )
        return
    facts = []
    for fact in result.facts:
        ref = refs[fact.evidence_ref]
        level = "VERIFIED_FILING" if ref.get("official") else "UNVERIFIED"
        if ref.get("title_only"):
            level = "PENDING"
        facts.append(dict(**fact.model_dump(), level=level))
    if not ports.deep:
        result.counterarguments.extend(item["reason"] for item in lessons)
    event.facts_json = dump(facts)
    event.elasticity = result.elasticity
    event.inferred_impact_and_assumptions = dump(result.assumptions)
    event.counterarguments_json = dump(result.counterarguments)
    event.falsification_conditions = dump(result.falsification_conditions)
    event.status = "RESEARCHED"


def process(session, inputs, run, rules, settings, ports, meter, now, gaps):
    rule = rules["event_filter"]
    watch = set(session.exec(select(Watch.ticker)).all())
    watch.update(
        p["ticker"]
        for p in portfolio(session, run.run_date)["positions"]
        if p["quantity"]
    )
    signals = screen_topics(session, inputs, run, rules, ports, meter, gaps)
    coverage = filings(session, run, signals, watch, settings, ports, rule, now, gaps)
    pairs = []
    for group in groups(signals, rule["cluster_window_days"]):
        e = build(session, run, group, watch, rule, inbox_only=meter.inbox_only)
        session.add(e)
        session.flush()
        pairs.append((e, group))
    pairs.sort(
        key=lambda pair: (
            pair[0].event_direction != "NEGATIVE_UPDATE",
            not pair[0].priority,
            -pair[0].signal_score,
        )
    )
    for e, group in pairs:
        if e.status == "READY":
            from backend.evolution.history import retrieve

            research(
                e,
                meter,
                ports,
                rule,
                []
                if meter.inbox_only
                else retrieve(rules, e.category, run.run_date, now),
            )
        if e.verification_level == "UNVERIFIED" and e.status in (
            "RESEARCHED",
            "NEGATIVE_UPDATE",
        ):
            e.pending_fields_json = dump(["事实未交叉核实"])
        if e.pending_fields_json != "[]" or e.status == PENDING:
            gaps.append(
                f"{e.tickers_json} {e.event_id[:8]} 待核 {e.pending_fields_json}"
            )
        for sig in group:
            if sig.decision:
                sig.decision.reason += f" → {e.status} {e.event_id[:8]}"
    return [e for e, g in pairs], coverage
