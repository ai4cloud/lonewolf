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
    batch = cmds.add_parser("run", allow_abbrev=False)
    batch.add_argument(
        "--live-llm",
        action="store_true",
        help="使用标准模型处理授权材料，会外送并可能收费",
    )
    batch.add_argument(
        "--live-market", action="store_true", help="接入同花顺和东财，按配置查询公告"
    )
    doctor = cmds.add_parser("doctor", allow_abbrev=False)
    doctor.add_argument(
        "--check-market", action="store_true", help="轻量只读探测同花顺行情"
    )
    doctor.add_argument(
        "--check-llm", action="store_true", help="探测两阶段模型，会联网且可能收费"
    )
    batch.add_argument("--session", choices=["morning", "close"], default="close")
    batch.add_argument("--version", type=int, default=1)
    cmds.add_parser("m1b-demo")
    cmds.add_parser("m3-demo")
    cmds.add_parser("feedback")
    cmds.add_parser("stats").add_argument("--run-id")
    web = cmds.add_parser("web")
    web.add_argument("--host", choices=["127.0.0.1"], default="127.0.0.1")
    web.add_argument("--port", type=int, default=8765)
    cmds.add_parser("backup").add_argument("name")
    restore_parser = cmds.add_parser("restore")
    restore_parser.add_argument("name")
    restore_parser.add_argument("target")
    cmds.add_parser("mcp")
    cmds.add_parser("diagnose")
    generate = cmds.add_parser("propose")
    generate.add_argument("layer", choices=["L1", "L2", "L3"])
    generate.add_argument("--source", default="")
    cmds.add_parser("approve").add_argument("proposal_id")
    rollback = cmds.add_parser("rollback")
    rollback.add_argument("version")
    rollback.add_argument("--baseline", required=True)
    args = parser.parse_args()
    checking = args.action == "doctor"
    if checking or (args.action == "run" and (args.live_llm or args.live_market)):
        from backend.adapters.live_config import load_live

        try:
            market = args.check_market if checking else args.live_market
            llm = args.check_llm if checking else args.live_llm
            static = checking and not (market or llm)
            config = load_live(print, market=market, llm=llm or static, static=static)
            if config is None:
                parser.error("配置检查失败，已停止")
            if checking:
                if args.check_market:
                    from backend.adapters.financial import probe_market

                    if not probe_market(config):
                        parser.exit(1)
                if args.check_llm:
                    from backend.adapters.live import probe

                    if not probe(config):
                        parser.exit(1)
            else:
                run = execute(
                    session_type=args.session,
                    report_version=args.version,
                    live=config,
                    technical=market,
                )
                if run is None:
                    print("盘前无新增事件")
                    return
                if market:
                    print("行情批次 · " + ("标准模型" if llm else "本地模拟阅读"))
                    for gap in json.loads(run.gaps_json):
                        if "暂停技术精选" in gap or "公告未查全" in gap:
                            print(gap)
                print(f"报告位于数据目录 reports/{run.run_id}.html")
        except Exception:
            parser.error("本地执行失败，请核对目录、依赖、账本及批次参数")
        return
    if args.action in ("mcp", "diagnose", "propose", "approve", "rollback"):
        import os

        from backend import evolution

        if not os.getenv("LONEWOLF_DATA_DIR"):
            parser.error("需要独立数据目录")
        try:
            if args.action == "mcp":
                from backend.mcp_server import serve

                serve()
            elif args.action == "diagnose":
                print(dump(evolution.dashboard()))
            else:
                schema = {
                    "propose": evolution.Generate,
                    "approve": evolution.Approval,
                    "rollback": evolution.Rollback,
                }[args.action]
                print(
                    dump(
                        evolution.command(
                            schema(
                                **{k: v for k, v in vars(args).items() if k != "action"}
                            )
                        )
                    )
                )
        except evolution.Conflict as exc:
            parser.error(str(exc))
        except Exception:
            parser.error("请核对参数、规则和本地数据")
        return
    if args.action in ("web", "backup", "restore"):
        import os

        if not os.getenv("LONEWOLF_DATA_DIR"):
            parser.error("需要独立数据目录")
        try:
            if args.action == "web":
                import uvicorn

                from backend.api import create_app

                if not 1 <= args.port <= 65535:
                    raise ValueError
                # The launcher verifies this per-process nonce on GET /.
                nonce = os.environ.get("LONEWOLF_TRY_NONCE", "")
                headers = (
                    [("x-lonewolf-try", nonce)]
                    if len(nonce) == 32 and nonce.isascii() and nonce.isalnum()
                    else []
                )
                uvicorn.run(
                    create_app(),
                    headers=headers,
                    host=args.host,
                    port=args.port,
                    proxy_headers=False,
                    access_log=False,
                    ws="none",
                )
            else:
                from backend.archive import backup, restore

                print(
                    dump(
                        backup(Data(), args.name)
                        if args.action == "backup"
                        else restore(Data(), args.name, args.target)
                    )
                )
        except Exception:
            parser.error("本地操作失败，请检查离线依赖、路径和完整性")
        return
    if args.action in ("m1b-demo", "m3-demo"):
        from backend.demo import demo, m3_demo

        try:
            if args.action == "m3-demo":
                m3_demo()
                print("已生成 30 组离线合成样本，提案须手动审批")
                return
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
