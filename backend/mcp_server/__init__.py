"""Local stdio only. No Data() initialization, write endpoints or free-form queries."""

import hashlib
import json
import logging
import re
import sys
from datetime import date
from typing import Annotated

import duckdb
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.fastmcp.server import Settings
from pydantic import Field

from backend.adapters.model import Strict
from backend.evolution import pending
from backend.evolution.evidence import inspect, reader
from backend.evolution.history import VERSION, catalog, load, root
from backend.store import safe_path

Id = Annotated[str, Field(strict=True, pattern="^[a-f0-9]{32}$")]


class Empty(Strict):
    pass


class Batch(Strict):
    run_id: Id


TOOLS = {
    "batches": Empty,
    "summary": Batch,
    "research": Batch,
    "ab_stats": Empty,
    "diagnostics": Empty,
    "proposals": Empty,
}


class Local(FastMCP):
    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            tool.inputSchema = TOOLS[tool.name].model_json_schema()
        return tools

    async def call_tool(self, name, arguments):
        # The SDK can coerce arguments and include input in errors. Validate
        # before dispatch and return only a fixed message on the wire.
        try:
            args = TOOLS[name].model_validate(arguments, strict=True)
            result = await super().call_tool(name, args.model_dump())
        except Exception:
            print("tool rejected", file=sys.stderr)
            raise ToolError("请求无效或数据不可用") from None
        print(f"tool {name} ok", file=sys.stderr)
        return result


def checked(pattern, value):
    if not re.fullmatch(pattern, value):
        raise ValueError
    return value


def batches():
    """列出最近 100 批的编号、日期、时段与规则版本。"""
    with reader() as db:
        return [
            dict(
                run_id=checked("[a-f0-9]{32}", r[0]),
                day=date.fromisoformat(r[1]).isoformat(),
                session=checked("morning|close", r[2]),
                version=checked(VERSION, r[3]),
            )
            for r in db.execute(
                "select run_id,run_date,session_type,rules_version from pipeline_runs order by run_date desc limit 100"
            )
        ]


def summary(run_id: Id):
    """按批次汇总事件与当日指数记录数。"""
    with reader() as db:
        row = db.execute(
            "select run_date,rules_version from pipeline_runs where run_id=?", (run_id,)
        ).fetchone()
        day = date.fromisoformat(row[0]).isoformat()
        count = len(
            db.execute(
                "select event_id from extracted_events where run_id=?", (run_id,)
            ).fetchall()
        )
    market = safe_path(root() / "market.duckdb")
    bars = None
    if market.exists() and not safe_path(root() / "market.duckdb.wal").exists():
        with duckdb.connect(
            str(market),
            read_only=True,
            config={
                "enable_external_access": "false",
                "temp_directory": "",
                "threads": "2",
            },
        ) as db:
            bars = db.execute(
                "select count(*) from wb_index_daily where trade_date=?", [day]
            ).fetchone()[0]
    return dict(
        day=day, version=checked(VERSION, row[1]), events=count, index_rows=bars
    )


def research(run_id: Id):
    """仅返回不可信分类及反证与证伪条件数量。"""
    cards = []
    with reader() as db:
        for r in db.execute(
            """select category,verification_level,tickers_json,counterarguments_json,falsification_conditions
            from extracted_events where run_id=? and status='RESEARCHED'""",
            (run_id,),
        ):
            cards.append(
                dict(
                    untrusted_data=dict(
                        category=checked(
                            "major_order|price_hike|capacity_ramp|earnings_surprise",
                            r[0],
                        ),
                        verification=checked(
                            "VERIFIED_FILING|CROSS_VERIFIED|UNVERIFIED|PENDING", r[1]
                        ),
                        tickers=[checked("[0-9]{6}", t) for t in json.loads(r[2])],
                    ),
                    counterarguments=len(json.loads(r[3])),
                    invalidations=len(json.loads(r[4])),
                )
            )
    return cards


def stats():
    with reader() as db:
        return inspect(db, load()[0])[0]


def numeric(row, fields):
    result = {k: row[k] for k in fields}
    for v in result.values():
        if any(
            x is not None and type(x) not in (float, int)
            for x in (v if isinstance(v, list) else [v])
        ):
            raise ValueError
    return result


def ab_stats():
    """按两组统计 T+10 超额、成交率、错过数与下行分布。"""
    ab = stats()["ab"]
    return dict(
        **numeric(ab, ("delta", "fill_rate", "mae_bins", "paired", "round_trip_bps")),
        missed=len(ab["missed"]),
        **{k: numeric(ab[k], ("picks", "net_excess")) for k in "AB"},
    )


def diagnostics():
    """按匿名信源统计独立样本及 T+10、T+20 表现。"""
    d = stats()
    sources = {}
    for k, v in d["sources"].items():
        source = hashlib.sha256(k.encode()).hexdigest()[:16]
        sources[source] = numeric(
            v,
            (
                "total_topics",
                "verification_rate",
                "gap",
                "duplicates",
                "cross_cluster",
                "immature",
            ),
        )
        for horizon in ("t10", "t20"):
            sources[source][horizon] = numeric(
                v[horizon], ("n", "excess", "win_rate", "wilson95")
            )
    return dict(
        l3=numeric(d["l3"], ("n", "days", "gap", "immature", "available")),
        sources=sources,
    )


def proposals():
    """仅列出待审批层级、基线、过期状态和影响数量。"""
    cfg, history = load()
    return [
        dict(
            layer=checked("L[123]", c["layer"]),
            baseline=checked(VERSION, c["rules_version"]),
            stale=c["rules_version"] != cfg["version"],
            affected=len(c["affected"]),
        )
        for c in pending(history, catalog(root()))
    ]


def server():
    # SDK 1.30 hardcodes a dotenv source and exposes no constructor flag.
    # Disable it before Settings is instantiated, including in stdio children.
    previous = Settings.model_config["env_file"]
    Settings.model_config["env_file"] = None
    try:
        app = Local("LoneWolf", log_level="ERROR")
    finally:
        Settings.model_config["env_file"] = previous
    for fn in (batches, summary, research, ab_stats, diagnostics, proposals):
        app.add_tool(fn)
    return app


def serve():
    # Some protocol errors contain malformed user input in library logs.
    logging.disable(logging.CRITICAL)
    server().run(transport="stdio")
