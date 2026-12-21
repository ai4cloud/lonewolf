import argparse
import json
import os
import re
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


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if not re.match(r"[\u4e00-\u9fff]", message):
            message = "参数无效，请使用完整选项并核对取值"
        self.exit(2, "错误 " + message + "\n")


def main():
    parser = Parser(allow_abbrev=False)
    cmds = parser.add_subparsers(dest="action", required=True)
    batch = cmds.add_parser("run", allow_abbrev=False)
    batch.add_argument(
        "--live-zsxq", action="store_true", help="启用授权星球及本地富化"
    )
    batch.add_argument("--max-pages", action="append", help="仅可收紧本轮星球总页数")
    cmds.add_parser("setup-zsxq", allow_abbrev=False)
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
        "--check-zsxq", action="store_true", help="检查星球扩展并只读探测首组登录"
    )
    doctor.add_argument(
        "--static-only", action="store_true", help="只检查星球配置、版本与扩展"
    )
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
    setup = args.action == "setup-zsxq"
    zsxq = args.check_zsxq if checking else args.action == "run" and args.live_zsxq
    pages = None
    if args.action == "run":
        if args.version < 1 or args.version >= 2**63:
            parser.error("版本必须为正整数且在存储范围内")
        if args.max_pages:
            if (
                not zsxq
                or len(args.max_pages) != 1
                or not re.fullmatch("[1-9]|1[0-5]", args.max_pages[0])
            ):
                parser.error("页数须与完整 --live-zsxq 合用，取 1 到 15")
            pages = int(args.max_pages[0])
        if os.getenv("NOTIFIER_CHANNEL", "none").lower() != "none":
            parser.error("通知必须关闭")
    if (
        checking
        and args.static_only
        and (not zsxq or args.check_market or args.check_llm)
    ):
        parser.error("仅单独检查星球时可跳过登录探测")
    if (
        checking
        or setup
        or (args.action == "run" and (args.live_llm or args.live_market or zsxq))
    ):
        from backend.adapters.live_config import load_live
        from backend.adapters.zsxq_setup import SetupError, prepare

        try:
            market = args.check_market if checking else not setup and args.live_market
            llm = args.check_llm if checking else not setup and args.live_llm
            static = checking and not (market or llm or zsxq)
            config = load_live(
                print,
                market=market,
                llm=llm or static,
                static=static,
                zsxq=zsxq,
                setup=setup,
                max_pages=pages,
            )
            if config is None:
                parser.error("配置检查失败，已停止")
            if setup or zsxq:
                prepare(config.opencli, install=setup)
                if setup:
                    return
            if checking:
                if zsxq and not args.static_only:
                    from backend.adapters.zsxq import probe_zsxq

                    if not probe_zsxq(config):
                        parser.exit(1)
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
                if zsxq:
                    for gap in json.loads(run.gaps_json):
                        if gap.startswith("星球缺页"):
                            print(gap)
                if market:
                    print("行情批次 · " + ("标准模型" if llm else "本地模拟阅读"))
                    for gap in json.loads(run.gaps_json):
                        if "暂停技术精选" in gap or "公告未查全" in gap:
                            print(gap)
                print(f"报告位于数据目录 reports/{run.run_id}.html")
        except SetupError as exc:
            parser.error(str(exc))
        except Exception:
            parser.error("本地执行失败，请核对目录、依赖、账本及批次参数")
        return
    if args.action in ("mcp", "diagnose", "propose", "approve", "rollback"):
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
        from backend.adapters.ports import Settings

        try:
            settings = Settings.environment().model_copy(
                update=dict(zsxq=False, group="offline")
            )
            run = execute(
                session_type=args.session,
                report_version=args.version,
                settings=settings,
            )
        except (OSError, ValueError):
            parser.error("请核对离线保护、参数和本地目录")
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
