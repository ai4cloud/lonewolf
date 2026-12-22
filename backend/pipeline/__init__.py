import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, text
from sqlmodel import Session, select

from backend.adapters.live_config import DS
from backend.adapters.model import Meter
from backend.adapters.ports import Ports, Settings
from backend.adapters.sync import collect
from backend.pipeline.batch import finish, recover, start
from backend.pipeline.enrich import Intake
from backend.pipeline.events import process
from backend.pipeline.report import DISCLAIMER, render
from backend.store import Data, Run, SourceDay, Topic, dump, rules


def report_files(data, run):
    for extension, value in [("html", run.html), ("txt", run.brief)]:
        dest = data.path(f"reports/{run.run_id}.{extension}")
        if not dest.exists():
            with dest.open("x") as output:
                output.write(value)


@contextmanager
def workspace(live):
    with ExitStack() as stack:
        if live and live.market_key:
            from backend.adapters.financial import exclusive

            stack.enter_context(exclusive(live.root))
        yield Data(root=live.root) if live else Data(), stack


def execute(
    *,
    now=None,
    settings=None,
    ports=None,
    session_type="close",
    report_version=1,
    technical=False,
    run_date=None,
    live=None,
):
    if live:
        if technical != bool(live.market_key) or ports or settings or now or run_date:
            raise ValueError("真实接入需明确授权对应模式")
        settings = Settings(
            announcements=live.announcements,
            zsxq=bool(live.groups),
            max_pages=live.pages,
        )
        ports = Ports(fast=live.fast, deep=live.deep)
    settings = settings or Settings.environment()
    ports = ports or Ports()
    tz = ZoneInfo("Asia/Shanghai")
    now = now or datetime.now(tz)
    if not now.tzinfo or report_version < 1 or session_type not in ("close", "morning"):
        raise ValueError("批次参数无效")
    now = now.astimezone(tz)
    day = run_date or now.date().isoformat()
    if technical:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("运行日期无效")
    elif run_date:
        raise ValueError("仅技术批次接受补跑日期")
    private = settings.private()
    financial = None
    with (
        workspace(live) as (data, stack),
        Session(data.engine, expire_on_commit=False) as session,
        ThreadPoolExecutor(max_workers=3 if live and live.groups else 2) as pool,
    ):
        session.exec(text("BEGIN IMMEDIATE"))
        config = rules()
        if technical and (
            day > now.date().isoformat()
            or now.isoformat() < day + "T" + config["market"][session_type + "_start"]
        ):
            raise ValueError("批次尚未到启动时间")
        prior = session.exec(
            select(Run).where(
                Run.run_date == day,
                Run.session_type == session_type,
                Run.report_version == report_version,
            )
        ).first()
        if prior:
            report_files(data, prior)
            return prior
        if live and technical:
            from backend.adapters.financial import Financial

            state = session.get(SourceDay, day) or SourceDay(day=day)
            session.add(state)
            session.flush()
            financial = Financial(live, day, config["market"], state.daily_limited)
            ports = financial.ports(data, stack, config)
        jobs = (
            start(pool, session, ports, day, config)
            if technical and session_type == "close"
            else None
        )
        run = Run(
            run_date=day,
            session_type=session_type,
            report_version=report_version,
            cutoff=now.isoformat(),
            rules_version=config["version"],
        )
        session.add(run)
        session.flush()
        gaps = []
        if settings.channel != "none" and not private:
            gaps.append("未通过单聊校验，仅留本地")
            run.notification = "REJECTED"
        if live and live.fast:
            from backend.adapters.live import LiveMeter

            meter = LiveMeter(
                session,
                live,
                config["event_filter"]["deep_research_budget_max"],
                run,
            )
            if live.vision_hashes:
                ports.vision = meter.vision
        else:
            meter = Meter(session, run, settings.budget)
        intake = Intake(
            session,
            data,
            ports,
            now,
            settings.group,
            gaps,
            live=live if live and live.groups else None,
            rule=config["event_filter"],
        )
        skew = config["sync"]["clock_skew_seconds"]
        if live and live.groups:
            from backend.adapters.zsxq import collect_groups

            checkpoints = collect_groups(
                session, settings, ports, now, intake, skew, live, pool
            )
            cp = next((item for item in checkpoints if item.gap_note), checkpoints[0])
        else:
            cp = collect(session, settings, ports, now, intake.ingest, skew)
            if cp.gap_note:
                gaps.append("星球缺页 " + cp.gap_note)
            checkpoints = [cp]
            intake.inbox(live)
        latest = select(func.max(Topic.id)).group_by(Topic.topic_id)
        for topic in session.exec(
            select(Topic).where(
                Topic.id.in_(latest), Topic.enrichment_status == "PENDING_REVIEW"
            )
        ):
            if topic.id not in intake.inputs:
                gaps.append(f"{topic.topic_id} 历史未读 v{topic.content_version}")
        events, coverage = process(
            session, intake.inputs, run, config, settings, ports, meter, now, gaps
        )
        if jobs and report_version > 1:
            recover(session, run, events)
        if technical and session_type == "morning":
            if financial and financial.rejected:
                gaps.append("拒绝 2004，公告未查全")
            if (
                not (live and live.groups)
                and not (financial and coverage["failed"])
                and not any(
                    e.event_direction == "NEGATIVE_UPDATE" or e.status == "RESEARCHED"
                    for e in events
                )
            ):
                return None
            if (
                now.strftime("%H:%M") >= config["market"]["open_time"]
                or now.date().isoformat() > day
            ):
                gaps.append("MISSED_OPEN 错过开盘，不计开盘成交")
        report = (
            finish(data, session, run, events, config, gaps, jobs, financial, ports)
            if technical
            else None
        )
        if financial:
            state.daily_limited = financial.limited
        run.coverage_json = dump(
            dict(
                announcements=coverage,
                market_ready=("background" in report) if jobs else None,
                checkpoint=cp.model_dump(),
                checkpoints=[c.model_dump() for c in checkpoints],
                inputs=len(intake.inputs),
                display=dict(
                    mode="live" if live else "demo",
                    zsxq=bool(live.groups) if live else settings.zsxq,
                    model=(
                        "DeepSeek"
                        if all(
                            route and route.base_url == DS
                            for route in (live.fast, live.deep)
                        )
                        else "标准模型"
                        if live.fast
                        else None
                    )
                    if live
                    else None,
                    market=technical,
                    market_as_of=day if jobs and "background" in report else None,
                    budget_cny=str(live.budget if live else settings.budget),
                    usage_day=getattr(meter, "day", day),
                ),
            )
        )
        run.gaps_json = dump(gaps)
        render(session, run, events, cp, gaps, config["event_filter"], report)
        session.commit()
        report_files(data, run)
        if private:
            # Only send an allowlisted local-summary simulation. No article strings.
            brief = "① 反证 ② 事件精选 ③ 技术拦截 M1b 启用 ④ 待核"
            if technical:
                brief = (
                    "① 反证 ② 今日精选 "
                    + str(len(report["picks"]))
                    + " 只 ③ 技术拦截 ④ 待核"
                )
            try:
                ports.notify(
                    settings.channel,
                    settings.target,
                    dict(
                        text=f"{day} · {len(events)} 条事件 · {len(json.loads(run.gaps_json))} 项待核，详见本地报告\n{brief}\n{DISCLAIMER}"
                    ),
                )
                run.notification = "SIMULATED"
            except Exception:
                run.notification = "FAILED"
            session.commit()
        return run
