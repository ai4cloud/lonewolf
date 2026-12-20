"""Isolated DuckDB interpreter. Fixed SQL, no extension downloads or file scans."""

import json
import os
import socket
import sys
from pathlib import Path


def forbidden(*args):
    raise PermissionError("offline")


def write(db, package):
    # The port supplies a complete rolling dump. Factor is cumulative as of each bar.
    db.execute(
        """create or replace table wb_raw_daily as
        select unnest(?::struct(ticker varchar, trade_date date, open double, high double,
        low double, close double, volume bigint, amount_wan double, factor double,
        status varchar)[], recursive:=true)""",
        [package["bars"]],
    )
    if db.execute("""select count(*) from wb_raw_daily
            where trade_date is null or ticker is null or close is null
            or factor is null or not regexp_full_match(ticker,'[0-9]{6}')""").fetchone()[
        0
    ]:
        raise ValueError("invalid daily row")
    db.execute("""create or replace view v_symbol as select distinct ticker,
        case when ticker[1] in ('6','5') or ticker[:3]='900' then 'SH' when ticker[1] in ('4','8') or ticker[:2]='92'
        then 'BJ' else 'SZ' end exchange_code from wb_raw_daily""")
    db.execute("""create or replace view v_daily as select * from wb_raw_daily""")
    db.execute("""create or replace view v_daily_qfq as
        select * exclude(open,high,low,close), open*k as open,high*k as high,
          low*k as low,close*k as close from (
        select *, factor / first_value(factor) over
          (partition by ticker order by trade_date desc) k from v_daily
        ) where status in ('NORMAL','LIMIT_UP','RESUMED')""")
    for name, schema in {
        "index_daily": "trade_date date, ticker varchar, open double, close double",
        "macro_series": "trade_date date, ticker varchar, value double",
        "futures_daily": "trade_date date, ticker varchar, open double, close double",
        "market_breadth_daily": """trade_date date,ticker varchar, turnover_billion double,
        turnover_ratio double,seal_rate double,limit_up bigint,limit_down bigint,
        limit_ratio double,index_close double,index_ma double,regime varchar,low_turnover boolean""",
    }.items():
        db.execute(
            f"create table if not exists wb_{name} ({schema},primary key(trade_date,ticker))"
        )
        if package[name]:
            db.execute(
                f"insert or replace into wb_{name} select unnest(?::struct({schema})[],recursive:=true)",
                [package[name]],
            )
    db.execute("checkpoint")


def read(db, tickers):
    result = {}
    for name in [
        "v_symbol",
        "v_daily_qfq",
        "v_daily",
        "wb_index_daily",
        "wb_market_breadth_daily",
        "wb_macro_series",
        "wb_futures_daily",
    ]:
        query = f"select * from {name}"
        args = []
        if name in ("v_daily", "v_daily_qfq") and tickers is not None:
            query += " where ticker in (select unnest(?::varchar[]))"
            args = [tickers]
        query += (
            " order by ticker" if name == "v_symbol" else " order by trade_date,ticker"
        )
        cursor = db.execute(query, args)
        keys = [c[0] for c in cursor.description]
        result[name] = [dict(zip(keys, row, strict=True)) for row in cursor.fetchall()]
    return result


if __name__ == "__main__":
    socket.socket.connect = socket.socket.connect_ex = socket.socket.sendto = (
        socket.getaddrinfo
    ) = forbidden
    import duckdb

    payload = json.load(sys.stdin)
    path = Path(sys.argv[1])
    root = Path(os.environ["LONEWOLF_DATA_DIR"]).resolve()
    writing = "write" in payload
    if (
        path.resolve() != path
        or not path.is_relative_to(root)
        or path.name
        not in ({"stage.duckdb"} if writing else {"stage.duckdb", "market.duckdb"})
        or any(
            "synologydrive" in p.name.casefold() or (p / ".git").exists()
            for p in path.parents
        )
    ):
        raise ValueError("invalid market path")
    with duckdb.connect(
        sys.argv[1],
        read_only="write" not in payload,
        config={
            "enable_external_access": "false",
            "threads": "2",
            "temp_directory": "",
        },
    ) as db:
        if "write" in payload:
            write(db, payload["write"])
        else:
            print(
                json.dumps(read(db, payload["tickers"]), default=str, allow_nan=False)
            )
