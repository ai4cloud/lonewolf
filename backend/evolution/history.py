"""Publish by replacing one file last. Only its manifest defines committed versions."""

import hashlib
import json
import os
import re
from copy import deepcopy
from datetime import date, datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml

from backend.adapters.model import Strict, Text
from backend.store import PROJECT, dump, safe_path, uid

TZ = ZoneInfo("Asia/Shanghai")
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
SOURCE = r"[\w·-]{1,48}::[\w·-]{1,48}"


class Lesson(Strict):
    status: Literal["APPROVED"]
    context: Literal["major_order", "price_hike", "earnings_surprise", "capacity_ramp"]
    support: Text
    counterexample: Text
    correction: Literal["missed", "noise"]
    reason: Text
    invalidation: Text
    effective_from: Text
    approved_at: Text


def root():
    return safe_path(
        Path(os.getenv("LONEWOLF_DATA_DIR", "~/.local/share/lonewolf")).expanduser()
    )


def template():
    return yaml.safe_load((PROJECT / "config/rules.yaml").read_text())


def validate(cfg):
    # Every non-mutable subtree, including all units and MA888 dependencies,
    # must match the shipped schema AND values, including JSON scalar types.
    expected = template()
    g = expected["evolution_guardrails"]
    if (
        g["require_human_approval"] is not True
        or g["require_walk_forward_oos"] is not True
        or g["min_samples_l1_weight_update"] < 15
        or g["min_samples_l3_param_search"] < 30
        or g["max_l3_mutations_per_run"] != 1
        or not 0 < g["max_single_weight_shift_pct"] <= 15
        or expected["source_weights"]["tag_multipliers"]["#小作文汇总#"] != 0
    ):
        raise ValueError
    if not re.fullmatch(VERSION, cfg["version"]):
        raise ValueError
    expected.update(
        version=cfg["version"],
        updated_at=date.fromisoformat(cfg["updated_at"]).isoformat(),
    )
    for key, w in cfg["source_weights"]["broker_overrides"].items():
        if (
            not re.fullmatch(SOURCE, key)
            or "UNKNOWN" in key
            or type(w) not in (int, float)
            or not 0.5 <= w <= 1.5
        ):
            raise ValueError
        expected["source_weights"]["broker_overrides"][key] = w
    bias = cfg["technical_gate"]["max_bias_ma20_pct"]
    if type(bias) not in (int, float) or not 5 <= bias <= 25:
        raise ValueError
    expected["technical_gate"]["max_bias_ma20_pct"] = bias
    if "playbook" in cfg:
        expected["playbook"] = []
        for row in cfg["playbook"]:
            lesson = Lesson.model_validate(row)
            if (
                lesson.support == lesson.counterexample
                or not datetime.fromisoformat(lesson.approved_at).tzinfo
            ):
                raise ValueError
            date.fromisoformat(lesson.effective_from)
            expected["playbook"].append(lesson.model_dump())
    if dump(expected) != dump(cfg):
        raise ValueError


def retrieve(cfg, context, day, cutoff):
    return [
        r
        for r in cfg.get("playbook", [])
        if r["status"] == "APPROVED"
        and r["context"] == context
        and r["effective_from"] <= day
        and datetime.fromisoformat(r["approved_at"]) <= cutoff
        and datetime.fromisoformat(r["approved_at"]).astimezone(TZ).date().isoformat()
        <= day
    ]


def sha(content):
    return hashlib.sha256(content).hexdigest()


def atomic(path, content):
    safe_path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stage = safe_path(path.with_name(uid() + ".tmp"))
    try:
        with stage.open("xb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        stage.replace(path)
    finally:
        stage.unlink(missing_ok=True)


def snapshot(base, entry):
    v = entry["version"]
    if not re.fullmatch(VERSION, v):
        raise ValueError
    content = safe_path(base / f"rules/versions/{v}.yaml").read_bytes()
    if sha(content) != entry["sha256"]:
        raise ValueError
    cfg = yaml.safe_load(content)
    if cfg["version"] != v:
        raise ValueError
    validate(cfg)
    return cfg


def load(base=None):
    base = base or root()
    active = safe_path(base / "rules/active.yaml")
    if not active.exists():
        cfg = template()
        validate(cfg)
        return cfg, []
    doc = yaml.safe_load(active.read_bytes())
    history = doc.pop("history", None) if isinstance(doc, dict) else None
    if not history or dump(doc) != dump(snapshot(base, history[-1])):
        raise ValueError
    start = template()["version"]
    prefix, patch = start.rsplit(".", 1)
    for index, entry in enumerate(history):
        if entry["version"] != f"{prefix}.{int(patch) + index}":
            raise ValueError
    if history[0]["action"] != "TEMPLATE":
        raise ValueError
    return doc, history


def historical(version):
    cfg, history = load()
    if cfg["version"] == version:
        return cfg
    for entry in history:
        if entry["version"] == version:
            return snapshot(root(), entry)
    raise ValueError


def catalog(base):
    path = safe_path(base / "rules/catalog.json")
    return (
        json.loads(path.read_bytes()) if path.exists() else {"cards": [], "audit": []}
    )


def files(base):
    _, history = load(base)
    result = []
    if safe_path(base / "rules/catalog.json").exists():
        catalog(base)
        result.append("rules/catalog.json")
    if history:
        if not result:
            raise ValueError
        result.append("rules/active.yaml")
    for entry in history:
        snapshot(base, entry)
        result.append(f"rules/versions/{entry['version']}.yaml")
    return result


def encode(cfg):
    return yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False).encode()


def publish(current, history, proposed, now, action):
    from backend.pipeline.technical import shape

    cfg = deepcopy(proposed)
    prefix, minor = current["version"].rsplit(".", 1)
    cfg.update(version=f"{prefix}.{int(minor) + 1}", updated_at=now.date().isoformat())
    validate(cfg)
    rule = cfg["technical_gate"]
    for days, price, state in [
        (0, 100, "ON_LINE_NEUTRAL"),
        (10, 95, "SHALLOW_BREAK"),
        (11, 95, "PROLONGED_OR_DEEP_BELOW"),
        (1, 94.99, "PROLONGED_OR_DEEP_BELOW"),
    ]:
        bars = [{"close": 100} for _ in range(910 - days)]
        if days:
            bars[-1] = {"close": 101}
            bars[22] = {"close": round(99 + days * (100 - price), 4)}
        bars.extend([{"close": price}] * days)
        if shape(bars, rule)[0] != "MA888_" + state:
            raise ValueError
    base = root() / "rules"
    entries = list(history)

    def save(value, details):
        content = encode(value)
        version = value["version"]
        atomic(base / f"versions/{version}.yaml", content)
        entries.append(dict(version=version, sha256=sha(content), **details))

    if not entries:
        save(current, dict(action="TEMPLATE"))
    save(cfg, action | dict(approved_at=now.isoformat()))
    atomic(base / "active.yaml", encode(cfg | dict(history=entries)))
    return entries[-1]
