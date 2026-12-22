"""Display-only stock names. The web never populates the official cache."""

import json
import re
from collections import defaultdict
from pathlib import Path

from sqlalchemy import inspect
from sqlmodel import select

from backend.store import Decision, Filing, StockName, Topic

CODE = re.compile(r"[0-9]{6}")
CHINESE = r"[\u3400-\u9fff]"
SYMBOLS = r"\u3400-\u9fffA-Za-z0-9Ａ-Ｚ·"
NAME = rf"(?=[{SYMBOLS}* ]*{CHINESE})[\*{SYMBOLS} ]{{2,20}}(?:-(?:U|W|UW))?"
MENTION_NAME = rf"(?:\*?ST[ 　]*)?(?=[{SYMBOLS}]*{CHINESE})[{SYMBOLS}]{{2,13}}"
MENTION = re.compile(
    rf"(?:^|[\s：:，,；;。！、【「])(?P<name>{MENTION_NAME})[ \t]*[（(](?P<code>[0-9]{{6}})[）)]",
    re.M,
)


def valid_name(value):
    return (
        isinstance(value, str) and len(value) <= 20 and bool(re.fullmatch(NAME, value))
    )


def resolve(s, codes, run=None):
    codes = {code for code in codes if CODE.fullmatch(code)}
    if not codes:
        return {}
    official = {}
    if inspect(s.connection()).has_table(StockName.__tablename__):
        query = select(StockName).where(StockName.ticker.in_(sorted(codes)))
        if run:
            query = query.where(StockName.day <= run.run_date)
        for row in s.exec(query.order_by(StockName.day.desc())):
            official.setdefault(row.ticker, row.name)

    mentions = defaultdict(set)
    if run and codes - official.keys():
        topics = s.exec(
            select(Topic.clean_text)
            .join(Decision, Decision.topic_pk == Topic.id)
            .where(Decision.run_id == run.run_id)
        )
        filings = s.exec(
            select(Filing.title, Filing.ticker).where(Filing.run_id == run.run_id)
        )

        def collect(text, expected=None):
            for match in MENTION.finditer(text):
                name, code = match.group("name", "code")
                if code in codes and (expected is None or code == expected):
                    mentions[code].add(name.strip())

        for topic in topics:
            collect(topic)
        for title, ticker in filings:
            collect(title, ticker)
    static_file = Path(__file__).with_name("stock_names.json")
    fallback = json.loads(static_file.read_text(encoding="utf-8"))
    result = {}
    for code in sorted(codes):
        name = official.get(code)
        if not name and len(mentions[code]) == 1:
            name = next(iter(mentions[code]))
        if name := name or fallback.get(code):
            result[code] = name
    return result
