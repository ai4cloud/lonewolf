"""Replay in effective-day, entry-id order. Cost means remaining average book cost."""

import csv
import io
import json
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator
from sqlmodel import select

from backend.store import Event, Trade


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: str
    ticker: str = Field(
        pattern=r"^(?:00[0-3]|30[01]|60[0135]|68[89]|[48][0-9]{2}|92[0-9])[0-9]{3}$"
    )
    action: Literal["BUY", "SELL", "BONUS", "DIVIDEND"]
    quantity: StrictInt = Field(default=0, ge=0, le=10**10)
    price: Decimal = Field(default=Decimal(0), ge=0, max_digits=16, decimal_places=6)
    fee: Decimal = Field(default=Decimal(0), ge=0, max_digits=16, decimal_places=6)
    event_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def check(self):
        if (
            date.fromisoformat(self.day).isoformat() != self.day
            or self.ticker == "000000"
        ):
            raise ValueError
        if (self.action != "DIVIDEND") != bool(self.quantity) or (
            self.action != "BONUS"
        ) != bool(self.price):
            raise ValueError
        if (
            self.action in ("BONUS", "DIVIDEND")
            and self.fee
            or self.event_id
            and self.action != "BUY"
        ):
            raise ValueError
        return self


def parse_csv(value):
    reader = csv.DictReader(io.StringIO(value), strict=True)
    if (
        not reader.fieldnames
        or len(set(reader.fieldnames)) != len(reader.fieldnames)
        or not set(reader.fieldnames) <= Entry.model_fields.keys()
    ):
        raise ValueError
    result = []
    for row in reader:
        if None in row or None in row.values():
            raise ValueError
        record = {k: v for k, v in row.items() if v}
        if "quantity" in record:
            record["quantity"] = int(record["quantity"])
        result.append(Entry.model_validate(record))
    return result


def amount(x):
    return format(Decimal(x.numerator) / Decimal(x.denominator), "f")


def portfolio(session, day="9999-12-31"):
    trades = session.exec(
        select(Trade).where(Trade.day <= day).order_by(Trade.day, Trade.id)
    ).all()
    positions = {}
    for row in trades:
        p = positions.setdefault(
            row.ticker,
            dict(
                ticker=row.ticker,
                quantity=0,
                cost=Fraction(),
                realized=Fraction(),
                event_id=None,
                since=None,
            ),
        )
        n = p["quantity"]
        q = row.quantity
        price, fee = Fraction(row.price), Fraction(row.fee)
        if row.action == "BUY":
            if not n:
                p.update(since=row.day, event_id=row.event_id)
            if row.event_id:
                event = session.get(Event, row.event_id)
                if (
                    not event
                    or row.ticker not in json.loads(event.tickers_json)
                    or event.created_at[:10] > row.day
                ):
                    raise ValueError
                p["event_id"] = row.event_id
            p["cost"] += q * price + fee
            p["quantity"] += q
        elif not n:
            raise ValueError
        elif row.action == "BONUS":
            p["quantity"] += q
        elif row.action == "DIVIDEND":
            p["cost"] -= n * price
        elif row.action == "SELL":
            if q > n:
                raise ValueError
            released = p["cost"] * q / n
            p["realized"] += q * price - fee - released
            p["cost"] -= released
            p["quantity"] -= q
            if q == n:
                p.update(since=None, event_id=None)
    for p in positions.values():
        p["average"] = amount(p["cost"] / p["quantity"]) if p["quantity"] else None
        for k in ("cost", "realized"):
            p[k] = amount(p[k])
    return dict(
        positions=list(positions.values()), trades=[t.model_dump() for t in trades]
    )


def change(session, entries, ident=None):
    if ident is not None:
        current = session.get(Trade, ident)
        if not current:
            raise ValueError
        session.delete(current)
        session.flush()
    elif not entries:
        raise ValueError
    for item in entries:
        session.add(Trade(id=ident, **item.model_dump(mode="json")))
    session.flush()
    result = portfolio(session)
    session.commit()
    return result
