"""Explicit human commands only. SQLite's existing batch lock serializes publication."""

import re
import sqlite3
from contextlib import closing
from datetime import datetime
from typing import Literal

from pydantic import Field

from backend.adapters.model import Strict
from backend.evolution.evidence import inspect, reader
from backend.evolution.history import (
    SOURCE,
    TZ,
    VERSION,
    atomic,
    catalog,
    load,
    publish,
    root,
    sha,
    snapshot,
)
from backend.evolution.proposals import build
from backend.store import dump, safe_path


class Generate(Strict):
    layer: Literal["L1", "L2", "L3"]
    source: str = Field(default="", max_length=98)


class Approval(Strict):
    proposal_id: str = Field(pattern="^[a-f0-9]{64}$")


class Rollback(Strict):
    version: str = Field(pattern=f"^{VERSION}$")
    baseline: str = Field(pattern=f"^{VERSION}$")


class Conflict(ValueError):
    pass


def pending(history, book):
    done = {h.get("proposal_id") for h in history}
    return [c for c in book["cards"] if c["proposal_id"] not in done]


def dashboard():
    with reader() as db:
        cfg, history = load()
        stats, _ = inspect(db, cfg)
        book = catalog(root())
        return dict(
            **stats,
            version=cfg["version"],
            history=history,
            pending=pending(history, book),
            audit=book["audit"],
            playbook=cfg.get("playbook", []),
        )


def command(request):
    base = root()
    for suffix in ("-shm", "-wal", "-journal"):
        safe_path(base / ("workbench.sqlite" + suffix))
    path = safe_path(base / "workbench.sqlite")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as lock:
        lock.execute("begin immediate")
        now = datetime.now(TZ)
        cfg, history = load()
        book = catalog(base)
        version = cfg["version"]
        if isinstance(request, Rollback):
            if request.baseline != version:
                raise Conflict("基线已变化，请重新核对差异")
            target = next(
                (h for h in history[:-1] if h["version"] == request.version), None
            )
            if not target:
                raise ValueError
            return publish(
                cfg,
                history,
                snapshot(base, target),
                now,
                dict(action="ROLLBACK", target=request.version),
            )
        with reader() as db:
            stats, rows = inspect(db, cfg)
            if isinstance(request, Generate):
                layer, source = request.layer, request.source
                if layer == "L1":
                    if (
                        not re.fullmatch(SOURCE, source)
                        or "UNKNOWN" in source
                        or source not in stats["sources"]
                    ):
                        raise ValueError
                elif source:
                    raise ValueError
                card, _, failure = build(
                    db, cfg, rows, layer, source, now.date().isoformat()
                )
                if failure:
                    if layer != "L3" or not failure["evidence"]:
                        return failure
                    book["audit"].append(
                        dict(layer=layer, at=now.isoformat(), **failure)
                    )
                else:
                    card["proposal_id"] = sha(dump(card).encode())
                    if card not in book["cards"]:
                        book["cards"].append(card)
                atomic(base / "rules/catalog.json", dump(book).encode())
                return failure or card
            if not isinstance(request, Approval):
                raise ValueError
            card = next(
                (
                    c
                    for c in pending(history, book)
                    if c["proposal_id"] == request.proposal_id
                ),
                None,
            )
            if not card or card["rules_version"] != version:
                raise Conflict("已审批或基线过期，请重新计算差异")
            layer = card["layer"]
            if layer == "L3" and any(
                h["action"] == "L3" and h["approved_at"][:7] == now.strftime("%Y-%m")
                for h in history
            ):
                raise Conflict("本自然月已有 L3 生效")
            rebuilt, proposed, _ = build(
                db, cfg, rows, layer, card["source"], card["day"]
            )
            if (
                not rebuilt
                or sha(dump(rebuilt).encode()) != request.proposal_id
                or dump(rebuilt | request.model_dump()) != dump(card)
            ):
                raise Conflict("证据或提案已变化，请重新计算差异")
            if layer == "L2":
                proposed["playbook"][-1].update(
                    status="APPROVED", approved_at=now.isoformat()
                )
            details = dict(action=layer, **request.model_dump())
            if layer == "L3":
                details["oos"] = card["evidence"]
            return publish(cfg, history, proposed, now, details)
