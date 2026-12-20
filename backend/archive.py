"""Offline disaster recovery. No arbitrary import/export paths or archive extraction."""

import fcntl
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from backend.evolution.history import files as rule_files
from backend.store import dump, safe_path

DB = "workbench.sqlite"
MARKET = "market.duckdb"
FORMAT = "lonewolf-m2-1"


def digest(path):
    with safe_path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def folder(data, name):
    if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", name):
        raise ValueError
    return data.path("backups/" + name)


def backup(data, name):
    for suffix in ("-wal", "-shm", "-journal"):
        data.path(DB + suffix)
    dest = folder(data, name)
    if dest.exists():
        raise ValueError
    dest.parent.mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)
        (stage / "reports").mkdir()
        # Same lock order as the batch. The second connection sees only committed state.
        with closing(sqlite3.connect(data.path(DB))) as guard:
            guard.execute("begin immediate")
            with data.path("market.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH)
                if data.path(MARKET + ".wal").exists():
                    raise ValueError
                with (
                    closing(sqlite3.connect(data.path(DB))) as source,
                    closing(sqlite3.connect(stage / DB)) as target,
                ):
                    source.backup(target)
                files = [DB]
                for item in rule_files(data.root):
                    (stage / item).parent.mkdir(parents=True, exist_ok=True)
                    copyfile(data.path(item), stage / item)
                    files.append(item)
                if data.path(MARKET).exists():
                    copyfile(data.path(MARKET), stage / MARKET)
                    files.append(MARKET)
                for ident, html, brief in guard.execute(
                    "select run_id,html,brief from pipeline_runs"
                ):
                    if not re.fullmatch("[a-f0-9]{32}", ident):
                        raise ValueError
                    for ext, value in [("html", html), ("txt", brief)]:
                        item = f"reports/{ident}.{ext}"
                        report = data.path(item)
                        if report.exists() and report.read_bytes() != value.encode():
                            raise ValueError
                        (stage / item).write_bytes(value.encode())
                        files.append(item)
        manifest = dict(version=FORMAT, sha256={f: digest(stage / f) for f in files})
        (stage / "manifest.json").write_text(dump(manifest))
        stage.rename(dest)
    return manifest


def restore(data, name, target):
    src = folder(data, name)
    dest = safe_path(Path(target))
    if (
        dest.is_relative_to(data.root)
        or data.root.is_relative_to(dest)
        or any((p / DB).exists() or (p / MARKET).exists() for p in dest.parents)
        or dest.exists()
        and (not dest.is_dir() or any(dest.iterdir()))
    ):
        raise ValueError
    manifest = json.loads(safe_path(src / "manifest.json").read_text())
    if not isinstance(manifest, dict) or manifest.get("version") != FORMAT:
        raise ValueError
    files = manifest.get("sha256")
    if not isinstance(files, dict) or DB not in files:
        raise ValueError
    actual = {p.name for p in src.iterdir()}
    versions = {item for item in files if item.startswith("rules/")}
    if versions:
        folder_path = safe_path(src / "rules")
        found = set()
        for path in folder_path.iterdir():
            if path.name == "versions":
                found.update(
                    "rules/versions/" + p.name for p in safe_path(path).iterdir()
                )
            else:
                found.add("rules/" + path.name)
        if found != versions:
            raise ValueError
    if actual != ({"rules"} if versions else set()) | {
        "manifest.json",
        "reports",
        DB,
    } | ({MARKET} if MARKET in files else set()):
        raise ValueError
    if {"reports/" + p.name for p in safe_path(src / "reports").iterdir()} != set(
        files
    ) - {DB, MARKET} - versions:
        raise ValueError
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)
        (stage / "reports").mkdir()
        for item, checksum in files.items():
            if item in versions:
                if not re.fullmatch(
                    r"rules/(catalog\.json|active\.yaml|versions/[0-9]+\.[0-9]+\.[0-9]+\.yaml)",
                    item,
                ):
                    raise ValueError
                (stage / item).parent.mkdir(parents=True, exist_ok=True)
            elif item not in (DB, MARKET) and not re.fullmatch(
                r"reports/[a-f0-9]{32}\.(html|txt)", item
            ):
                raise ValueError
            copyfile(safe_path(src / item), stage / item)
            if digest(stage / item) != checksum:
                raise ValueError
        if versions != set(rule_files(stage)):
            raise ValueError
        with closing(
            sqlite3.connect((stage / DB).as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as db:
            db.execute("pragma trusted_schema=off")
            if db.execute("pragma integrity_check").fetchone() != ("ok",):
                raise ValueError
            expected = {
                f"reports/{ident}.{ext}"
                for (ident,) in db.execute("select run_id from pipeline_runs")
                for ext in ("html", "txt")
            }
            if expected != set(files) - {DB, MARKET} - versions:
                raise ValueError
        if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
            raise ValueError
        stage.rename(dest)
    return manifest
