import { useState } from "react";
import { fmt, Load } from "./api";
type Metrics = {
  path: string;
  excess: number;
  mfe: number;
  mae: number;
  drawdown: number;
};
type Window = {
  horizon: number;
  valuation: string;
  close_metrics: Metrics | null;
  open_metrics: Metrics | null;
};
type Arm = {
  pool: string;
  execution: string;
  state: string;
  rank: number | null;
  signal_close: number;
  next_open: number | null;
  reasons: string[];
  windows: Window[];
};
type Pair = { ticker: string; event_id: string; group: string; A: Arm; B: Arm };
type Ledger = {
  pairs: Pair[];
  snapshot: { rules_version: string } | null;
  totals: Record<
    string,
    { total: number; missed: number; waiting: number; ratio: number | null }
  >;
};
const arms = ["A", "B"] as const;
export function Book({
  run,
  open,
}: {
  run: string;
  open: (t: string) => void;
}) {
  const [filter, set] = useState("全部");
  return (
    <Load<Ledger> path={"runs/" + run + "/ledger"}>
      {(data) => {
        const visible = data.pairs.filter(
          (p) =>
            filter === "全部" ||
            filter === p.group ||
            arms.some((a) => p[a].pool === filter)
        );
        return (
          <>
            <h2>双组观察 · 规则 {data.snapshot?.rules_version ?? "未冻结"}</h2>
            <div className="grid gap-3 md:grid-cols-2">
              {Object.entries(data.totals).map(([k, t]) => (
                <p key={k}>
                  {k[0]} 组 · {k.endsWith("all") ? "全部观察" : "精选"}
                  &emsp;未成交 {t.missed}/{t.total}（{fmt(t.ratio, 100)}
                  %）&emsp;等待 {t.waiting}
                </p>
              ))}
            </div>
            <nav className="flex flex-wrap gap-2">
              {[
                "全部",
                "共同",
                "仅A",
                "仅B",
                "反事实",
                "EDGE",
                "BLOCKED",
                "DUPLICATE",
              ].map((k) => (
                <button
                  key={k}
                  aria-pressed={k === filter}
                  onClick={() => set(k)}
                >
                  {k}
                </button>
              ))}
            </nav>
            {!visible.length && <p>此范围暂无配对记录</p>}
            {visible.map((p) => (
              <article key={p.event_id}>
                <h3>
                  <button className="primary" onClick={() => open(p.ticker)}>
                    {p.ticker} ↗
                  </button>
                  &emsp;{p.group}
                </h3>
                {arms.map((k) => {
                  const a = p[k];
                  return (
                    <section key={k}>
                      <h3>
                        {k} 组 · {a.pool}&emsp;排名 {a.rank ?? "—"}&emsp;
                        {a.state}
                      </h3>
                      <p>
                        {a.reasons.join(" / ")}&emsp;信号收盘{" "}
                        {fmt(a.signal_close)}
                        &emsp;次日开盘 {fmt(a.next_open)}&emsp;执行{" "}
                        {a.execution}
                      </p>
                      <div className="scroll">
                        <table>
                          <thead>
                            <tr>
                              {[
                                "窗口",
                                "估值状态",
                                "轨道",
                                "超额 %",
                                "MFE %",
                                "MAE %",
                                "峰值回撤 %",
                                "路径",
                              ].map((h) => (
                                <th key={h}>{h}</th>
                              ))}
                            </tr>
                          </thead>
                          <tbody>
                            {[1, 3, 5, 10, 20].flatMap((h) => {
                              const w = a.windows.find((x) => x.horizon === h);
                              return (
                                ["close_metrics", "open_metrics"] as const
                              ).map((track) => {
                                const m = w?.[track];
                                return (
                                  <tr key={h + track}>
                                    <td>T+{h}</td>
                                    <td>
                                      {w?.valuation === "STALE"
                                        ? "停牌 · 估值陈旧"
                                        : w?.valuation === "VALUED"
                                        ? "已估值"
                                        : w?.valuation ?? "待结算"}
                                    </td>
                                    <td>
                                      {track === "close_metrics"
                                        ? "signal_close"
                                        : "next_open"}
                                    </td>
                                    <td>{fmt(m?.excess, 100)}</td>
                                    <td>{fmt(m?.mfe, 100)}</td>
                                    <td>{fmt(m?.mae, 100)}</td>
                                    <td>{fmt(m?.drawdown, 100)}</td>
                                    <td>{m?.path ?? "—"}</td>
                                  </tr>
                                );
                              });
                            })}
                          </tbody>
                        </table>
                      </div>
                    </section>
                  );
                })}
              </article>
            ))}
            {data.snapshot && (
              <details>
                <summary>只读回放 · 冻结输入</summary>
                <pre>{JSON.stringify(data.snapshot, null, 2)}</pre>
              </details>
            )}
          </>
        );
      }}
    </Load>
  );
}
