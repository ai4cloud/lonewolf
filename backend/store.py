"""Versioned inputs, append-only batch outputs and mutable operational state."""

import json
import os
from pathlib import Path
from uuid import uuid4

from sqlalchemy import URL, UniqueConstraint, event
from sqlalchemy.pool import NullPool
from sqlmodel import Field, SQLModel, create_engine

PROJECT = Path(__file__).resolve().parents[1]


def rules(version=None):
    from backend.evolution.history import historical, load

    return historical(version) if version else load()[0]


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def uid():
    return uuid4().hex


def safe_path(path):
    path = Path(path)
    if (
        not path.is_absolute()
        or ".." in path.parts
        or path in (Path.home(), Path("/"))
        or path.is_relative_to(PROJECT)
    ):
        raise ValueError("需要独立绝对路径")
    for p in reversed((path, *path.parents)):
        if (
            p.is_symlink()
            or "synologydrive" in p.name.casefold()
            or p.name.casefold() == ".git"
            or (p / ".git").exists()
            or (
                (p / "HEAD").is_file()
                and (p / "objects").is_dir()
                and (p / "refs").is_dir()
            )
            or (p / ".git").is_symlink()
        ):
            raise ValueError("禁止链接、同步区或仓库")
        if (
            p.exists()
            and not p.is_dir()
            and (not p.is_file() or p.stat().st_nlink != 1)
        ):
            raise ValueError("禁止特殊文件")
    return path


class Data:
    def __init__(self, *, root=None, existing=False):
        self.root = safe_path(
            root
            if root is not None
            else Path(
                os.getenv("LONEWOLF_DATA_DIR", "~/.local/share/lonewolf")
            ).expanduser()
        )
        if not existing:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            for directory in ("inbox", "cache", "memory/supply_chains", "reports"):
                self.path(directory).mkdir(mode=0o700, parents=True, exist_ok=True)
        for suffix in ("-journal", "-wal", "-shm"):
            self.path("workbench.sqlite" + suffix)
        db = self.path("workbench.sqlite")
        url = (
            URL.create(
                "sqlite", database=db.as_uri(), query={"mode": "rw", "uri": "true"}
            )
            if existing
            else URL.create("sqlite", database=str(db))
        )
        self.engine = create_engine(url, poolclass=NullPool)

        @event.listens_for(self.engine, "connect")
        def memory_temp(connection, _):
            connection.execute("PRAGMA temp_store=MEMORY")
            connection.execute("PRAGMA foreign_keys=ON")

        if existing:
            return
        SQLModel.metadata.create_all(self.engine)
        with self.engine.begin() as conn:
            # create_all leaves pre-fingerprint Health tables untouched. A NULL
            # fingerprint forces a refresh on first use, including restored backups.
            def needs_upgrade():
                return not any(
                    row[1] == "input_fingerprint"
                    for row in conn.exec_driver_sql("pragma table_info(health)")
                )

            if needs_upgrade():
                conn.exec_driver_sql("begin immediate")
                if needs_upgrade():
                    conn.exec_driver_sql(
                        "alter table health add column input_fingerprint varchar"
                    )

            # Probes and crash-recovered charges have no business run. Rebuild
            # the old NOT NULL foreign key atomically, preserving legacy rows.
            def legacy_usage():
                return not any(
                    row[1] == "exact_cny"
                    for row in conn.exec_driver_sql("pragma table_info(llm_usage_log)")
                )

            if legacy_usage():
                if not conn.connection.driver_connection.in_transaction:
                    conn.exec_driver_sql("begin immediate")
                if legacy_usage():
                    conn.exec_driver_sql(
                        "alter table llm_usage_log rename to legacy_usage"
                    )
                    conn.exec_driver_sql("drop index if exists ix_llm_usage_log_day")
                    Usage.__table__.create(conn)
                    columns = "id,run_id,day,item,stage,model,status,tokens,cost_cny"
                    conn.exec_driver_sql(
                        f"insert into llm_usage_log ({columns}) select {columns} from legacy_usage"
                    )
                    conn.exec_driver_sql("drop table legacy_usage")
            for operation in ("update", "delete"):
                conn.exec_driver_sql(f"""create trigger if not exists freeze_snapshot_{operation}
                    before {operation} on snapshot begin
                    select raise(abort, 'immutable candidate snapshot'); end""")

    def path(self, relative):
        p = self.root / relative
        if not p.is_relative_to(self.root):
            raise ValueError("非法路径")
        return safe_path(p)


class Run(SQLModel, table=True):
    __tablename__ = "pipeline_runs"
    __table_args__ = (UniqueConstraint("run_date", "session_type", "report_version"),)
    run_id: str = Field(default_factory=uid, primary_key=True)
    run_date: str
    cutoff: str
    session_type: str
    report_version: int
    rules_version: str
    coverage_json: str = "{}"
    gaps_json: str = "[]"
    brief: str = ""
    html: str = ""
    notification: str = "LOCAL"


class SourceDay(SQLModel, table=True):
    day: str = Field(primary_key=True)
    daily_limited: bool = False
    risks: str | None = None


class StockName(SQLModel, table=True):
    __tablename__ = "stock_names"
    ticker: str = Field(primary_key=True)
    day: str = Field(primary_key=True)
    name: str


class Snapshot(SQLModel, table=True):
    run_id: str = Field(primary_key=True, foreign_key="pipeline_runs.run_id")
    inputs: str


class Observation(SQLModel, table=True):
    run_id: str = Field(primary_key=True, foreign_key="pipeline_runs.run_id")
    arm: str = Field(primary_key=True)
    event_id: str = Field(primary_key=True, foreign_key="extracted_events.event_id")
    ticker: str
    day: str
    rank: int | None
    pool: str
    reasons: str
    state: str
    signal_score: float
    ma888_bonus: int
    total_score: float
    atr_stop: float
    structural_stop: float | None
    signal_close: float
    next_open: float | None = None
    execution: str = "WAITING"
    terms: str


class Settlement(SQLModel, table=True):
    run_id: str = Field(primary_key=True)
    arm: str = Field(primary_key=True)
    event_id: str = Field(primary_key=True)
    horizon: int = Field(primary_key=True)
    as_of: str
    status: str
    close_metrics: str
    open_metrics: str


class Checkpoint(SQLModel, table=True):
    __tablename__ = "zsxq_sync_checkpoints"
    group_id: str = Field(primary_key=True)
    continuous_watermark_time: str | None = None
    resume_cursor: str | None = None
    upper: str | None = None
    lower: str | None = None
    last_run_at: str = ""
    last_run_status: str = "DISABLED"
    pages_fetched: int = 0
    new_topics_count: int = 0
    revisions: int = 0
    gap_note: str = ""


class Topic(SQLModel, table=True):
    __tablename__ = "zsxq_raw_topics"
    __table_args__ = (UniqueConstraint("topic_id", "content_version"),)
    id: int | None = Field(default=None, primary_key=True)
    topic_id: str = Field(index=True)
    content_version: int
    group_id: str
    source_channel: str
    create_time: str
    first_seen_at: str
    sticky: bool = False
    raw_text: str
    clean_text: str
    content_hash: str
    hashtags_json: str
    credibility_tag: str
    broker_org: str
    analyst_team: str
    enrichment_status: str
    screen_status: str = "PENDING"
    raw_payload_json: str


class Note(SQLModel, table=True):
    __tablename__ = "zsxq_external_notes"
    id: str = Field(primary_key=True)
    provider: str
    note_id: str
    source_url: str
    note_title: str = ""
    extracted_text: str = ""
    fetch_method: str = ""
    fetch_status: str = "PENDING_REVIEW"
    fetched_at: str
    parse_version: str = "1"


class Attachment(SQLModel, table=True):
    __tablename__ = "zsxq_attachments"
    attachment_id: str = Field(primary_key=True)
    file_id: str | None = None
    image_id: str | None = None
    kind: str
    file_name: str
    file_size: int = 0
    local_cache_path: str = ""
    cached_at: str = ""
    index_text: str = ""
    parsed_text: str = ""
    parse_method: str = "index"
    parse_version: str = "1"
    parse_status: str = "PENDING_REVIEW"


class TopicAttachment(SQLModel, table=True):
    topic_pk: int = Field(foreign_key="zsxq_raw_topics.id", primary_key=True)
    attachment_id: str = Field(
        foreign_key="zsxq_attachments.attachment_id", primary_key=True
    )


class TopicNote(SQLModel, table=True):
    topic_pk: int = Field(foreign_key="zsxq_raw_topics.id", primary_key=True)
    id: str = Field(foreign_key="zsxq_external_notes.id", primary_key=True)


class Filing(SQLModel, table=True):
    __tablename__ = "announcements"
    id: str = Field(default_factory=uid, primary_key=True)
    announcement_id: str = Field(index=True)
    run_id: str = Field(foreign_key="pipeline_runs.run_id")
    ticker: str
    title: str
    body: str = ""
    anchor: str = ""
    official: bool = False
    published_at: str
    fetched_at: str


class Event(SQLModel, table=True):
    __tablename__ = "extracted_events"
    event_id: str = Field(default_factory=uid, primary_key=True)
    run_id: str = Field(foreign_key="pipeline_runs.run_id", index=True)
    rules_version: str
    created_at: str
    cluster_key: str = Field(index=True)
    parent_event_id: str | None = Field(
        default=None, foreign_key="extracted_events.event_id"
    )
    event_direction: str
    category: str
    tickers_json: str
    fact_summary: str
    facts_json: str = "[]"
    inferred_impact_and_assumptions: str = ""
    elasticity: str = ""
    verification_level: str
    pending_fields_json: str = "[]"
    independent_source_count: int
    source_count: int
    source_keys_json: str
    topic_ids_json: str
    announcement_ids_json: str
    evidence_refs_json: str
    counterarguments_json: str = "[]"
    falsification_conditions: str = "[]"
    signal_score: float
    status: str
    priority: bool = False


class Decision(SQLModel, table=True):
    __tablename__ = "topic_decisions"
    run_id: str = Field(foreign_key="pipeline_runs.run_id", primary_key=True)
    topic_pk: int = Field(foreign_key="zsxq_raw_topics.id", primary_key=True)
    reason: str
    scores_json: str
    refs_json: str


class Watch(SQLModel, table=True):
    __tablename__ = "watchlist_positions"
    ticker: str = Field(primary_key=True)
    kind: str = Field(primary_key=True)


class Usage(SQLModel, table=True):
    __tablename__ = "llm_usage_log"
    id: str = Field(default_factory=uid, primary_key=True)
    run_id: str | None = Field(default=None, foreign_key="pipeline_runs.run_id")
    day: str = Field(index=True)
    item: str
    stage: str
    model: str
    status: str
    tokens: int = 0
    cost_cny: float = 0
    exact_cny: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class Feedback(SQLModel, table=True):
    __tablename__ = "user_feedback"
    run_id: str = Field(foreign_key="pipeline_runs.run_id", primary_key=True)
    item: str = Field(primary_key=True)
    action: str
    detail: str = ""
    seconds: int = 0
    recorded_at: str


class SourceProfile(SQLModel, table=True):
    __tablename__ = "zsxq_source_profiles"
    source_key: str = Field(primary_key=True)
    total_topics: int = 0
    hard_catalyst_hits: int = 0


class Trade(SQLModel, table=True):
    __table_args__ = {"sqlite_autoincrement": True}
    id: int | None = Field(default=None, primary_key=True)
    day: str
    ticker: str
    action: str
    quantity: int
    price: str
    fee: str
    event_id: str | None = Field(default=None, foreign_key="extracted_events.event_id")


class Health(SQLModel, table=True):
    run_id: str = Field(primary_key=True, foreign_key="pipeline_runs.run_id")
    result: str
    input_fingerprint: str | None = None
