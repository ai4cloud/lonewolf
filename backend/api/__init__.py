"""Loopback only, same-origin JSON. No static access to the data tree."""

import csv
import json
import re
import sqlite3
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import Field
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from backend import evolution
from backend.adapters.model import Strict
from backend.api.read import (
    book,
    chart,
    checkup,
    project,
    run_names,
    stored_checkup,
)
from backend.cli import Submission, Vote, feedback, stats
from backend.positions import Entry, change, parse_csv, portfolio
from backend.research_view import metadata
from backend.stock_names import resolve
from backend.store import Data, Run

CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


class FeedbackInput(Strict):
    run_id: str
    event_id: str = "batch"
    action: Literal["useful", "noise", "missed"]
    seconds: int = Field(ge=0, le=86400)
    detail: str = Field(default="", max_length=4000)


class CSV(Strict):
    csv: str = Field(max_length=1000000)


def authorize(action, table, *_):
    if action in (
        sqlite3.SQLITE_INSERT,
        sqlite3.SQLITE_UPDATE,
        sqlite3.SQLITE_DELETE,
    ) and table not in ("trade", "health", "user_feedback"):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class ErrorBoundary:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def forward(message):
            nonlocal started
            started = True
            await send(message)

        try:
            await self.app(scope, receive, forward)
        except Exception:
            if started:
                raise
            await JSONResponse({"detail": "本地数据不可用"}, 503)(scope, receive, send)


def create_app():
    data = Data(existing=True)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @event.listens_for(data.engine, "connect")
    def protect(db, _):
        db.set_authorizer(authorize)

    def session(request: Request):
        for suffix in ("", "-journal", "-shm", "-wal"):
            data.path("workbench.sqlite" + suffix)
        with Session(data.engine) as s:
            if request.method not in ("GET", "HEAD"):
                s.exec(text("BEGIN IMMEDIATE"))
            yield s

    DB = Annotated[Session, Depends(session)]

    def selected(run_id: str, s: DB):
        run = s.get(Run, run_id)
        if not run:
            raise HTTPException(404)
        return run

    Batch = Annotated[Run, Depends(selected)]

    def invalid(*_):
        return JSONResponse({"detail": "参数无效，请核对批次、输入和持仓余量"}, 422)

    for exc in (ValueError, csv.Error, IntegrityError, RequestValidationError):
        app.add_exception_handler(exc, invalid)

    app.add_middleware(ErrorBoundary)

    @app.middleware("http")
    async def secure(request, call_next):
        host = request.headers.get("host", "")
        if (
            not re.fullmatch(r"127\.0\.0\.1(?::[0-9]{1,5})?", host)
            or request.headers.get("origin", "http://" + host) != "http://" + host
            or request.headers.get("sec-fetch-site", "none")
            not in ("none", "same-origin")
        ):
            response = JSONResponse({"detail": "仅限本机同源访问"}, 403)
        elif (
            request.method in ("POST", "PUT")
            and request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != "application/json"
        ):
            response = invalid()
        else:
            response = await call_next(request)
        response.headers.update(
            {
                "Content-Security-Policy": CSP,
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
            }
        )
        return response

    @app.get("/")
    def home():
        index = data.path("web/index.html")
        if not index.is_file():
            raise HTTPException(503, "尚未构建工作台")
        return Response(index.read_bytes(), media_type="text/html")

    @app.get("/assets/{name}")
    def asset(name: str):
        if not re.fullmatch(r"[\w-]+\.(js|css)", name):
            raise HTTPException(404)
        path = data.path("web/assets/" + name)
        if not path.is_file():
            raise HTTPException(404)
        return Response(
            path.read_bytes(),
            media_type="text/css" if name.endswith(".css") else "text/javascript",
        )

    @app.get("/api/runs")
    def runs(s: DB):
        return [
            r.model_dump(
                include={
                    "run_id",
                    "run_date",
                    "session_type",
                    "report_version",
                    "rules_version",
                    "cutoff",
                }
            )
            | metadata(r, json.loads(r.coverage_json))
            | {"ticker_names": run_names(s, r)}
            for r in s.exec(
                select(Run).order_by(
                    Run.run_date.desc(), Run.session_type, Run.report_version.desc()
                )
            )
        ]

    @app.get("/api/runs/{run_id}")
    def detail(run: Batch, s: DB):
        return project(s, run)

    @app.get("/api/runs/{run_id}/ledger")
    def ledger(run: Batch, s: DB):
        return book(s, run)

    @app.get("/api/runs/{run_id}/chart/{ticker}")
    def candles(ticker: str, run: Batch, s: DB):
        if not re.fullmatch("[0-9]{6}", ticker):
            raise ValueError
        return chart(s, data, ticker, run)

    @app.get("/api/portfolio")
    def positions(s: DB, run_id: str | None = None):
        result = portfolio(s)
        batch = s.get(Run, run_id) if run_id else None
        codes = {p["ticker"] for p in result["positions"] + result["trades"]}
        return result | {"ticker_names": resolve(s, codes, batch)}

    @app.post("/api/trades")
    def add(entry: Entry, s: DB):
        return change(s, [entry])

    @app.post("/api/import")
    def bulk(batch: list[Entry] | CSV, s: DB):
        return change(s, parse_csv(batch.csv) if isinstance(batch, CSV) else batch)

    @app.put("/api/trades/{ident}")
    def edit(ident: int, entry: Entry, s: DB):
        return change(s, [entry], ident)

    @app.delete("/api/trades/{ident}")
    def remove(ident: int, s: DB):
        return change(s, [], ident)

    @app.get("/api/runs/{run_id}/health")
    def saved_health(run: Batch, s: DB):
        return stored_checkup(s, data, run)

    @app.post("/api/runs/{run_id}/health")
    def health(run: Batch, s: DB):
        return checkup(s, data, run)

    @app.post("/api/feedback")
    def submit(entry: FeedbackInput, s: DB):
        feedback(
            s,
            Submission(
                run_id=entry.run_id,
                seconds=entry.seconds,
                votes=[
                    Vote(item=entry.event_id, action=entry.action, detail=entry.detail)
                ],
            ),
        )
        return stats(s)

    @app.get("/api/stats")
    def statistics(s: DB, run_id: str | None = None):
        return stats(s, run_id)

    @app.exception_handler(evolution.Conflict)
    async def conflict(_, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.get("/api/evolution")
    def dashboard():
        return evolution.dashboard()

    @app.post("/api/evolution/generate")
    def generate(request: evolution.Generate):
        return evolution.command(request)

    @app.post("/api/evolution/approve")
    def approve(request: evolution.Approval):
        return evolution.command(request)

    @app.post("/api/evolution/rollback")
    def rollback(request: evolution.Rollback):
        return evolution.command(request)

    return app
