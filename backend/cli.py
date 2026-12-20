import argparse
import json
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field
from sqlmodel import Session, select

from backend.adapters.model import Strict
from backend.pipeline import execute
from backend.store import Data, Event, Feedback, Run, dump


class Vote(Strict):
    item: str
    action: Literal["useful", "noise", "missed"]
    detail: str = ""


class Submission(Strict):
    run_id: str
    votes: list[Vote]
    seconds: int = Field(ge=0)


def feedback(session, entry):
    if not session.get(Run, entry.run_id):
        raise ValueError("批次不存在")
    stamp = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    for vote in entry.votes:
        event = session.get(Event, vote.item)
        if vote.item != "batch" and (not event or event.run_id != entry.run_id):
            raise ValueError("事件不属于本批")
        if vote.action == "missed" and not vote.detail.strip():
            raise ValueError("缺少补录内容")
        session.merge(
            Feedback(run_id=entry.run_id, recorded_at=stamp, **vote.model_dump())
        )
    session.merge(
        Feedback(
            run_id=entry.run_id,
            item="reading",
            action="read",
            seconds=entry.seconds,
            recorded_at=stamp,
        )
    )
    session.commit()


def stats(session, run_id=None):
    by_day = {}
    for run in session.exec(select(Run)):
        if run_id and run.run_id != run_id:
            continue
        day = by_day.setdefault(
            run.run_date, dict(inputs=0, seconds=0, useful=0, noise=0, missed=0)
        )
        day["inputs"] += json.loads(run.coverage_json)["inputs"]
        for item in session.exec(select(Feedback).where(Feedback.run_id == run.run_id)):
            if item.action == "read":
                day["seconds"] += item.seconds
            else:
                day[item.action] += 1
        count = day["useful"] + day["noise"]
        day["useful_rate"] = day["useful"] / count if count else None
    return by_day


def main():
    parser = argparse.ArgumentParser()
    cmds = parser.add_subparsers(dest="action", required=True)
    batch = cmds.add_parser("run")
    batch.add_argument("--session", choices=["morning", "close"], default="close")
    batch.add_argument("--version", type=int, default=1)
    cmds.add_parser("m1b-demo")
    cmds.add_parser("feedback")
    cmds.add_parser("stats").add_argument("--run-id")
    args = parser.parse_args()
    if args.action == "m1b-demo":
        from backend.demo import demo

        try:
            run = demo()
        except ValueError as exc:
            parser.error(str(exc))
        print(run.brief)
        if not json.loads(run.coverage_json)["market_ready"]:
            parser.error("行情依赖未就绪，已保留事件摘要")
        print(Data().path(f"reports/{run.run_id}.html"))
        return
    if args.action == "run":
        run = execute(session_type=args.session, report_version=args.version)
        print(Data().path(f"reports/{run.run_id}.html"))
        return
    with Session(Data().engine) as session:
        if args.action == "feedback":
            try:
                feedback(session, Submission.model_validate_json(input()))
            except (ValueError, EOFError):
                parser.error("反馈内容或批次无效")
        else:
            print(dump(stats(session, args.run_id)))


if __name__ == "__main__":
    main()
