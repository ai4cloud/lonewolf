import { useState } from "react";
import { api, Load, fmt } from "./api";
import { display, Raw, Structured } from "./presentation";

type Stats = {
  n: number;
  win_rate: number | null;
  excess: number | null;
  wilson95: number[] | null;
};
type Source = {
  total_topics: number;
  verification_rate: number | null;
  t10: Stats;
  t20: Stats;
  immature: number;
  duplicates: number;
  cross_cluster: number;
  gap: number;
};
type Arm = { picks: number; net_excess: number | null };
type Dashboard = {
  version: string;
  sources: Record<string, Source>;
  ab: {
    A: Arm;
    B: Arm;
    fill_rate: number | null;
    delta: number | null;
    paired: number;
    round_trip_bps: number;
    mae_bins: number[];
    missed: { ticker: string; event_id: string }[];
  };
  l3: {
    n: number;
    available: number;
    days: number;
    gap: number;
    immature: number;
  };
  history: {
    version: string;
    action: string;
    approved_at?: string;
    target?: string;
  }[];
  pending: {
    proposal_id: string;
    rules_version: string;
    layer: string;
    affected: string[];
    yaml_diff: string;
    evidence: unknown;
  }[];
  audit: unknown[];
  playbook: unknown[];
};
function percent(n: number | null) {
  return n === null ? "—" : fmt(n, 100) + "%";
}
function WindowStats({ label, value: v }: { label: string; value: Stats }) {
  return (
    <p>
      {label} · N={v.n} · 胜率 {percent(v.win_rate)} · 超额 {percent(v.excess)}
      <br />
      <small>Wilson 95% · {v.wilson95?.map(percent).join(" 至 ") ?? "—"}</small>
    </p>
  );
}
export function Evolution() {
  const [refresh, reload] = useState(0);
  const [busy, lock] = useState(false);
  const [message, tell] = useState("");
  async function send(action: string, body: object) {
    if (busy) return;
    lock(true);
    try {
      const result = await api<{ message?: string; version?: string }>(
        "evolution/" + action,
        body
      );
      tell(
        result.message ??
          (result.version
            ? "新批次将使用规则 " + result.version
            : "已生成提案，等待人工审批")
      );
      reload((v) => v + 1);
    } catch (e) {
      tell(e instanceof Error ? e.message : "操作失败，请刷新核对");
    } finally {
      lock(false);
    }
  }
  return (
    <>
      <p role="status">{message}</p>
      <Load<Dashboard> key={refresh} path="evolution">
        {(d) => (
          <>
            <p>
              当前规则 <b>{d.version}</b>·
              按独立原始证据和事件簇统计。审批与回滚仅影响后续批次。
            </p>
            <div className="grid gap-4 lg:grid-cols-2">
              <article>
                <h2>双组对照 · T+10</h2>
                <small>
                  按 {d.ab.paired}{" "}
                  个可估值配对机会等权。未选或未成交计零，模拟往返成本{" "}
                  {d.ab.round_trip_bps} 个基点。
                </small>
                {(["A", "B"] as const).map((k) => (
                  <p key={k}>
                    {k} 组精选 {d.ab[k].picks} · 次日开盘净超额{" "}
                    {percent(d.ab[k].net_excess)}
                  </p>
                ))}
                <p>
                  A − B · <b>{percent(d.ab.delta)}</b> · 可成交率{" "}
                  {percent(d.ab.fill_rate)}
                </p>
                <small>
                  最大不利变动幅度 · 低于 5% / 5% 至不足 10% / 至少 10%
                </small>
                <p>{d.ab.mae_bins.join(" / ")}</p>
                <details>
                  <summary>拦截后错过 {d.ab.missed.length} 个事件</summary>
                  {d.ab.missed.map((x) => (
                    <p key={x.event_id}>
                      {x.ticker} · {x.event_id}
                    </p>
                  ))}
                </details>
              </article>
              <article>
                <h2>经验与参数</h2>
                <p>L2 · 需要同类正反例与人工纠错</p>
                <button
                  disabled={busy}
                  onClick={() => send("generate", { layer: "L2" })}
                >
                  提炼 L2 条文
                </button>
                <p>
                  L3 · {d.l3.days} 个信号日，已结算 {d.l3.n}，未成熟{" "}
                  {d.l3.immature}，有结算记录日且可估值 {d.l3.available}
                </p>
                <p>
                  {d.l3.gap
                    ? "还差 " + d.l3.gap + " 个独立样本"
                    : "可检验 MA20 乖离上限下调 10%"}
                </p>
                <button
                  disabled={busy || !!d.l3.gap}
                  onClick={() => send("generate", { layer: "L3" })}
                >
                  运行 L3 样本外检验
                </button>
                <h3>已批 L2 条文</h3>
                <Structured value={d.playbook} />
                <h3>审计记录</h3>
                <Structured value={d.audit} />
                <Raw value={{ playbook: d.playbook, audit: d.audit }} />
              </article>
            </div>
            <h2>信源诊断 · L1</h2>
            <small>
              收益按信号收盘相对沪深 300 计算，超额为正计胜。未成熟数按 T+10
              统计。
            </small>
            {!Object.keys(d.sources).length && <p>暂无来源样本</p>}
            <div className="grid gap-4 lg:grid-cols-2">
              {Object.entries(d.sources).map(([key, s]) => (
                <article key={key}>
                  <h3>{key}</h3>
                  <p>
                    共 {s.total_topics} 帖 · 核实率{" "}
                    {percent(s.verification_rate)}
                  </p>
                  <WindowStats label="T+10" value={s.t10} />
                  <WindowStats label="T+20" value={s.t20} />
                  <p>
                    未成熟 {s.immature} · 重复 {s.duplicates} · 跨簇{" "}
                    {s.cross_cluster}
                  </p>
                  <button
                    disabled={busy || !!s.gap}
                    onClick={() =>
                      send("generate", { layer: "L1", source: key })
                    }
                  >
                    {s.gap
                      ? "还差 " + s.gap + " 个独立样本"
                      : "生成 L1 权重提案"}
                  </button>
                </article>
              ))}
            </div>
            <h2>人工审批</h2>
            {!d.pending.length && <p>暂无待审批提案</p>}
            {d.pending.map((c) => (
              <article key={c.proposal_id}>
                <h3>
                  {c.layer} · 基线 {c.rules_version} · 待审批
                </h3>
                <p>影响个股 · {c.affected.join("、")}</p>
                <pre>{c.yaml_diff}</pre>
                <details open>
                  <summary>归因与检验证据</summary>
                  <Structured value={c.evidence} />
                  <Raw value={c.evidence} />
                </details>
                {c.rules_version === d.version ? (
                  <button
                    className="primary"
                    disabled={busy}
                    onClick={() =>
                      send("approve", { proposal_id: c.proposal_id })
                    }
                  >
                    人工批准此提案
                  </button>
                ) : (
                  <strong>基线已过期，请重新生成差异</strong>
                )}
              </article>
            ))}
            <h2>规则历史</h2>
            {!d.history.length && <p>正在使用默认模板</p>}
            {[...d.history].reverse().map((h) => (
              <article key={h.version}>
                <h3>
                  {h.version} · {display(h.action)} {h.target}
                </h3>
                <p>{h.approved_at}</p>
                {h.version === d.version ? (
                  <b>当前生效</b>
                ) : (
                  <button
                    disabled={busy}
                    onClick={() =>
                      send("rollback", {
                        version: h.version,
                        baseline: d.version,
                      })
                    }
                  >
                    回滚到 {h.version} 并创建新版本
                  </button>
                )}
              </article>
            ))}
          </>
        )}
      </Load>
    </>
  );
}
