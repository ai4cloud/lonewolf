"""Deterministic proposals. Rebuild the entire card under the writer lock at approval."""

import difflib
import json
from copy import deepcopy
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from statistics import mean

from backend.evolution.evidence import ROUND_TRIP_BPS, net
from backend.evolution.history import encode, sha
from backend.pipeline.technical import rank


def weight(rows, cfg, source):
    g = cfg["evolution_guardrails"]
    n = len(rows)
    if n < g["min_samples_l1_weight_update"]:
        return (
            None,
            f"L1 独立 T+10 样本 {n}，还差 {g['min_samples_l1_weight_update'] - n} 个",
        )
    weights = cfg["source_weights"]
    old = Decimal(
        str(weights["broker_overrides"].get(source, weights["default_broker_weight"]))
    )
    wins = sum(r["windows"][10]["close"]["excess"] > 0 for r in rows)
    posterior = Decimal(wins + 2) / (n + 4)
    limit = Decimal(str(g["max_single_weight_shift_pct"])) / 100
    target = min(Decimal("1.5"), max(Decimal(".5"), 2 * posterior))
    value = min(old * (1 + limit), max(old * (1 - limit), target))
    value = value.quantize(
        Decimal(".000001"), rounding=ROUND_DOWN if value > old else ROUND_UP
    )
    if value == old:
        return None, "后验目标与当前权重一致"
    weights["broker_overrides"][source] = float(value)
    return dict(
        prior="Beta(2,2)",
        posterior=float(posterior),
        n=n,
        wins=wins,
        old=float(old),
        unit="multiplier",
        source=source,
    ), ""


def lesson(rows, cfg, day):
    for correction in reversed(rows):
        if correction["action"] not in ("noise", "missed"):
            continue
        context = correction["category"]
        if context in {r["context"] for r in cfg.get("playbook", [])}:
            continue
        group = [r for r in rows if r["category"] == context]
        win = next((r for r in group if r["windows"][10]["close"]["excess"] > 0), None)
        loss = next(
            (r for r in group if r["windows"][10]["close"]["excess"] <= 0), None
        )
        if not (win and loss):
            continue
        reason = "可能原因 · " + (
            "低估催化，复核遗漏的兑现窗口"
            if correction["action"] == "missed"
            else "高估兑现概率，核对披露与履约进度"
        )
        item = dict(
            support=win["event_id"],
            counterexample=loss["event_id"],
            correction=correction["action"],
            context=context,
            effective_from=day,
            invalidation="后续披露否定催化或兑现条件改变时停止沿用",
            reason=reason,
        )
        cfg.setdefault("playbook", []).append(item)
        return dict(**item, feedback_event=correction["event_id"]), group
    return None, []


def walk_forward(samples):
    days = sorted({s["day"] for s in samples})
    folds = []
    # Reserve the last two fifths as two unseen blocks. Never recycle an
    # earlier validation observation into training, even in a later fold.
    if len(days) < 5:
        return folds
    start, mid = len(days) * 3 // 5, len(days) * 4 // 5
    for left, right in [(start, mid), (mid, len(days))]:
        train = [r for r in samples if r["day"] < days[start] and r["end"] < days[left]]
        valid = [r for r in samples if days[left] <= r["day"] <= days[right - 1]]
        if (
            not train
            or not valid
            or {r["cluster"] for r in train} & {r["cluster"] for r in valid}
        ):
            return []
        folds.append(
            dict(
                train_n=len(train),
                validation_n=len(valid),
                train_end=max(r["end"] for r in train),
                validation_start=days[left],
                validation_end=days[right - 1],
                train_delta=mean(r["delta"] for r in train),
                oos_delta=mean(r["delta"] for r in valid),
            )
        )
    return folds


def search(db, rows, base, candidate):
    g = base["evolution_guardrails"]
    threshold = g["min_samples_l3_param_search"]
    if len(rows) < threshold:
        return (
            None,
            [],
            f"L3 独立 T+10 样本 {len(rows)}，还差 {threshold - len(rows)} 个",
        )
    field = "max_bias_ma20_pct"
    old = base["technical_gate"][field]
    new = round(old * 0.9, 6)
    if (
        new < 5
        or abs(new / old - 1) > 0.15
        or not g["require_walk_forward_oos"]
        or g["max_l3_mutations_per_run"] != 1
    ):
        return None, [], "超出单变量范围"
    candidate["technical_gate"][field] = new
    samples = []
    changed = []
    lookup = {r["event_id"]: r for r in rows}
    for rec in db.execute("select run_id,inputs from snapshot order by run_id"):
        frozen = json.loads(rec["inputs"])
        items = frozen["candidates"]
        if not items:
            continue
        regime = frozen["breadth"]["regime"]
        before, after = [
            {r["event_id"]: r["pool"] for r in rank(items, regime, cfg, "A")}
            for cfg in (base, candidate)
        ]
        for key, pool in before.items():
            row = lookup.get(key)
            if not row or row["run_id"] != rec["run_id"] or net(row) is None:
                continue
            # M2 froze endpoint dates but not delayed settlement availability.
            # Keep these observations in diagnostics only.
            if not row["windows"][10]["close"].get("settled_on"):
                continue
            if after[key] != pool:
                changed.append(row)
            samples.append(
                dict(
                    cluster=row["cluster_key"],
                    day=row["day"],
                    end=max(
                        row["windows"][10]["as_of"],
                        row["windows"][10]["close"]["settled_on"],
                    ),
                    delta=net(row) * (int(after[key] == "PICK") - int(pool == "PICK")),
                )
            )
    folds = walk_forward(samples)
    passed = (
        len(samples) >= threshold
        and len(folds) == 2
        and all(f["train_delta"] > 0 and f["oos_delta"] > 0 for f in folds)
    )
    evidence = dict(
        n=len(samples),
        folds=folds,
        passed=passed,
        unit="pct",
        attempts=1,
        metric="T+10 next_open net excess / opportunity",
        round_trip_bps=ROUND_TRIP_BPS,
        frequency="Asia/Shanghai 自然月一次",
    )
    return (
        evidence,
        changed,
        ""
        if passed
        else (
            f"OOS 未通过，可回放样本还差 {threshold - len(samples)} 个"
            if len(samples) < threshold
            else "OOS 未通过，须两轮训练和验证均改善"
        ),
    )


def build(db, base, rows, layer, source, day):
    cfg = deepcopy(base)
    if layer == "L1":
        rows = [r for r in rows if r["origin"] == source]
        evidence, error = weight(rows, cfg, source)
    elif layer == "L2":
        evidence, rows = lesson(rows, cfg, day)
        error = "" if evidence else "需要同类已结算正反例及事件级噪音或漏报纠错"
    elif layer == "L3":
        evidence, rows, error = search(db, rows, base, cfg)
    else:
        raise ValueError
    if error:
        return None, None, dict(message=error, evidence=evidence)
    diff = "".join(
        difflib.unified_diff(
            encode(base).decode().splitlines(True),
            encode(cfg).decode().splitlines(True),
            fromfile="baseline",
            tofile="proposal",
        )
    )
    card = dict(
        layer=layer,
        source=source,
        day=day,
        rules_version=base["version"],
        baseline_sha256=sha(encode(base)),
        yaml_diff=diff,
        evidence=evidence,
        affected=sorted({r["ticker"] for r in rows}),
        status="PENDING_APPROVAL",
    )
    return card, cfg, None
