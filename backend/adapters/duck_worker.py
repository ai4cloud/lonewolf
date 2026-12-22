"""Isolated DuckDB interpreter. Fixed SQL, no extension downloads or arbitrary file scans."""

import json
import math
import os
import socket
import sys
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")


class InvalidDump(Exception):
    pass


def forbidden(*args):
    raise PermissionError("offline")


def shanghai_day(ms):
    if ms is None or ms % 1000:
        return None
    try:
        local = datetime.fromtimestamp(ms // 1000, SHANGHAI)
    except (ValueError, OverflowError, OSError):
        return None
    return local.date() if local.time() == time.min else None


def load_parquet(db, reason, sql, params):
    from duckdb import (
        BinderException,
        ConversionException,
        InvalidInputException,
        IOException,
    )

    try:
        db.execute(sql, params)
    except (BinderException, ConversionException, InvalidInputException, IOException):
        raise InvalidDump(reason) from None


def ingest(db, files, spec):
    """Load only local dumps. Keep ten years of bars out of Python and IPC."""
    day = spec["day"]
    db.create_function(
        "shanghai_day", shanghai_day, ["BIGINT"], "DATE", null_handling="special"
    )
    load_parquet(
        db,
        "incoming_invalid",
        """create temp table incoming as
        with dates as materialized (
            select date_ms, shanghai_day(date_ms) trade_date
            from (select distinct date_ms from read_parquet(?) where date_ms is not null)
        )
        select left(thscode,6) ticker, dates.trade_date,
          open_price::double as open, high_price::double as high,
          low_price::double as low, close_price::double as close,
          volume::bigint volume, turnover::double/10000 amount_wan,
          case when volume=0 then 'SUSPENDED'
            when low_price=high_price and thscode in (select unnest(?::varchar[]))
                 and dates.trade_date = ?::date then 'LIMIT_UP'
            else 'NORMAL' end status,
          (regexp_full_match(thscode,'[0-9]{6}[.](SH|SZ|BJ)')
            and currency='CNY' and "interval"='1d' and adjusted='none'
            and dates.trade_date is not null and volume=trunc(volume)
            and isfinite(volume) and volume>=0 and turnover>=0 and isfinite(turnover)
            and low_price>0 and low_price<=open_price and low_price<=close_price
            and high_price>=open_price and high_price>=close_price
            and isfinite(high_price)) as valid
        from read_parquet(?) p left join dates using(date_ms)""",
        [files[0], spec["limit_codes"], day, files[0]],
    )
    if db.execute(
        """select exists(select 1 from incoming where valid is not true
           or trade_date>?::date) or exists(select 1 from incoming
           group by ticker,trade_date having count(*)>1)""",
        [day],
    ).fetchone()[0]:
        raise InvalidDump("incoming_invalid")
    if spec["delta"]:
        if not db.execute("""select min(trade_date) <= (select max(trade_date) from wb_raw_daily)
                from incoming""").fetchone()[0]:
            raise InvalidDump("incoming_invalid")
        # Refresh overlapping days, retaining status known only to earlier pools.
        db.execute(
            """update incoming i set status='LIMIT_UP' from wb_raw_daily b
            where b.trade_date=i.trade_date and b.ticker=i.ticker and i.trade_date<?::date
              and b.status='LIMIT_UP' and i.high=i.low and i.volume>0""",
            [day],
        )
        db.execute("""insert into incoming
            select ticker, trade_date,open,high,low,close,volume,amount_wan,status,true
            from wb_raw_daily where trade_date<(select min(trade_date) from incoming)""")
    db.execute(
        """delete from incoming where trade_date<=?::date - to_years(?::int)""",
        [day, spec["years"]],
    )
    amounts = db.execute("""select trade_date,sum(amount_wan)/100000
        from incoming group by trade_date order by trade_date desc limit 20""").fetchall()
    if (
        len(amounts) != 20
        or amounts[0][0].isoformat() != day
        or any(not math.isfinite(amount) for _, amount in amounts)
    ):
        raise InvalidDump("incoming_invalid")
    load_parquet(
        db,
        "actions_invalid",
        """create temp table raw_actions as
        with dates as materialized (
            select ex_date_ms, shanghai_day(ex_date_ms) ex_day
            from (select distinct ex_date_ms from read_parquet(?) where ex_date_ms is not null)
        )
        select left(thscode,6) ticker, dates.ex_day,
          dividend_per_share::double cash, per_share_bonus::double bonus,
          allotment_ratio::double rights, allotment_price::double price,
          (regexp_full_match(thscode,'[0-9]{6}[.](SH|SZ|BJ)') and currency='CNY'
            and dates.ex_day is not null) as valid
        from read_parquet(?) p left join dates using(ex_date_ms)""",
        [files[1], files[1]],
    )
    if db.execute("""select exists(select 1 from raw_actions where valid is not true or
             (cash>=0 and bonus>-1 and rights>=0 and price>=0 and
             isfinite(cash) and isfinite(bonus) and isfinite(rights)
             and isfinite(price)) is not true)""").fetchone()[0]:
        raise InvalidDump("actions_invalid")
    db.execute("""create temp table actions as
        select ticker, ex_day, sum(cash) cash, sum(bonus) bonus,
            sum(rights) rights, sum(rights*price) rights_proceeds
        from (select distinct ticker, ex_day, cash, bonus, rights, price from raw_actions)
        group by ticker, ex_day""")
    if db.execute("""select exists(select 1 from actions where not (
        isfinite(cash) and isfinite(bonus) and isfinite(rights)
        and isfinite(rights_proceeds) and isfinite(1+bonus+rights)
        and 1+bonus+rights>0))""").fetchone()[0]:
        raise InvalidDump("factors_invalid")
    # For each ex-date P_ex=(P_prev-cash+rights_proceeds)/(1+bonus+rights).
    # Rebuild even on incremental refreshes. No future events or suspended quotes.
    db.execute(
        """create temp table action_factors as
        select a.ticker, ex_day, close-cash+rights_proceeds reference,
            close*(1+bonus+rights)/reference factor
        from actions a asof join (select ticker,trade_date,close from incoming where volume>0) b
          on a.ticker=b.ticker and a.ex_day>b.trade_date
        where ex_day<=?::date""",
        [day],
    )
    if db.execute("""select exists(select 1 from action_factors where not (
        isfinite(reference) and reference>0 and isfinite(factor) and factor>0))""").fetchone()[
        0
    ]:
        raise InvalidDump("factors_invalid")
    db.execute("""create temp table factors as
        select ticker, ex_day, product(factor) over(partition by ticker order by ex_day) factor
        from action_factors""")
    if db.execute("""select exists(select 1 from factors
        where not isfinite(factor) or factor<=0)""").fetchone()[0]:
        raise InvalidDump("factors_invalid")
    db.execute("""create or replace table wb_raw_daily as
        select b.* exclude(valid),coalesce(f.factor,1.0) factor
        from incoming b asof left join factors f
        on b.ticker=f.ticker and b.trade_date>=f.ex_day""")
    if db.execute("""select count(*) from wb_raw_daily
        where not isfinite(factor) or factor<=0""").fetchone()[0]:
        raise InvalidDump("factors_invalid")
    db.execute(
        "create or replace table wb_live as select max(trade_date) as latest from wb_raw_daily"
    )
    latest = db.execute("select latest from wb_live").fetchone()[0]
    cur = db.execute("select * from wb_raw_daily where trade_date=?::date", [day])
    names = [col[0] for col in cur.description]
    return dict(
        latest=latest,
        amounts=amounts[::-1],
        bars=[dict(zip(names, row, strict=True)) for row in cur.fetchall()],
    )


def latest(db):
    if db.execute(
        "select count(*) from information_schema.tables where table_name='wb_live'"
    ).fetchone()[0]:
        return db.execute("select latest from wb_live").fetchone()[0]
    return None


def write(db, package, prepared=False):
    if not prepared:
        db.execute("drop table if exists wb_live")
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


def main():
    socket.socket.connect = socket.socket.connect_ex = socket.socket.sendto = (
        socket.getaddrinfo
    ) = forbidden
    import duckdb

    payload = json.load(sys.stdin)
    path = Path(sys.argv[1])
    root = Path(os.environ["LONEWOLF_DATA_DIR"]).resolve()
    writing = "write" in payload or "ingest" in payload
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
    files = []
    if "ingest" in payload:
        for name in ("daily.parquet", "actions.parquet"):
            f = path.with_name(name)
            if f.resolve() != f or not f.is_file() or f.stat().st_nlink != 1:
                raise ValueError
            files.append(str(f))
    with duckdb.connect(
        sys.argv[1],
        read_only=not writing,
        config={
            "enable_external_access": "true" if files else "false",
            "autoinstall_known_extensions": "false",
            "autoload_known_extensions": "false",
            "threads": "2",
            "temp_directory": "",
        },
    ) as db:
        if files:
            db.execute("SET allowed_paths = ?", [files])
            db.execute("SET enable_external_access = false")
            try:
                output = ingest(db, files, payload["ingest"])
            except InvalidDump as error:
                print(error)
                sys.exit(2)
        elif "write" in payload:
            write(db, payload["write"], payload.get("prepared", False))
            sys.exit(0)
        elif "latest" in payload:
            output = latest(db)
        else:
            output = read(db, payload["tickers"])
        print(json.dumps(output, default=str, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(1)
