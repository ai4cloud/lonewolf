import json
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, text
from sqlmodel import Session, select

from backend.adapters.model import Meter
from backend.adapters.ports import Ports, Settings
from backend.adapters.sync import collect
from backend.pipeline.enrich import Intake
from backend.pipeline.events import process
from backend.pipeline.report import DISCLAIMER, render
from backend.store import Data, Run, Topic, dump, rules


def report_files(data, run):
    for extension, value in [("html", run.html), ("txt", run.brief)]:
        dest = data.path(f"reports/{run.run_id}.{extension}")
        if not dest.exists():
            with dest.open("x") as output:
                output.write(value)


def execute(
    *, now=None, settings=None, ports=None, session_type="close", report_version=1
):
    settings = settings or Settings.environment()
    ports = ports or Ports()
    tz = ZoneInfo("Asia/Shanghai")
    now = now or datetime.now(tz)
    if not now.tzinfo or report_version < 1 or session_type not in ("close", "morning"):
        raise ValueError("批次参数无效")
    now = now.astimezone(tz)
    day = now.date().isoformat()
    private = settings.private()
    data = Data()
    with Session(data.engine, expire_on_commit=False) as session:
        session.exec(text("BEGIN IMMEDIATE"))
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
        config = rules()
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
        meter = Meter(session, run, settings.budget)
        intake = Intake(session, data, ports, now, settings.group, gaps)
        cp = collect(session, settings, ports, now, intake.ingest)
        if cp.gap_note:
            gaps.append("星球缺页 " + cp.gap_note)
        intake.inbox()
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
        run.coverage_json = dump(
            dict(
                announcements=coverage,
                checkpoint=cp.model_dump(),
                inputs=len(intake.inputs),
            )
        )
        run.gaps_json = dump(gaps)
        render(session, run, events, cp, gaps, config["event_filter"])
        session.commit()
        report_files(data, run)
        if private:
            # Only send an allowlisted local-summary simulation. No article strings.
            brief = "① 反证 ② 事件精选 ③ 技术拦截 M1b 启用 ④ 待核"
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
