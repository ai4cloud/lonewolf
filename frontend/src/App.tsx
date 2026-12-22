import { useState } from "react";
import { Evolution } from "./Evolution";
import { Room } from "./Room";
import { Book } from "./Book";
import { Portfolio } from "./Portfolio";
import { Chart, Draw } from "./Chart";
import { Load, Run, fmt } from "./api";
import { Metric } from "./presentation";

type Day = {
  seconds: number;
  inputs: number;
  useful: number;
  noise: number;
  missed: number;
  useful_rate: number | null;
};
function Stats() {
  return (
    <Load<Record<string, Day>> path="stats">
      {(values) => (
        <>
          <div className="metrics three">
            <Metric
              label="累计阅读时长"
              value={Math.round(
                Object.values(values).reduce((n, d) => n + d.seconds, 0) / 60
              )}
              detail="分钟"
            />
            <Metric
              label="平均有用率"
              value={
                Object.values(values).some((d) => d.useful_rate !== null)
                  ? fmt(
                      Object.values(values).reduce(
                        (n, d) => n + (d.useful_rate ?? 0),
                        0
                      ) /
                        Object.values(values).filter(
                          (d) => d.useful_rate !== null
                        ).length,
                      100
                    ) + "%"
                  : "—"
              }
              detail="按有用率可计算的日期平均"
            />
            <Metric
              label="总处理篇数"
              value={Object.values(values).reduce((n, d) => n + d.inputs, 0)}
            />
          </div>
          <h2>每日阅读记录</h2>
          {!Object.keys(values).length && <p>暂无阅读记录</p>}
          {Object.keys(values)
            .sort()
            .reverse()
            .map((day) => {
              const d = values[day];
              return (
                <article key={day}>
                  <h3>
                    {day}&emsp;·&emsp;{d.seconds} 秒
                  </h3>
                  <p>
                    输入 {d.inputs}&emsp;有用 {d.useful}&emsp;噪音 {d.noise}
                    &emsp;漏报 {d.missed}&emsp;有用率{" "}
                    {d.useful_rate === null
                      ? "—"
                      : fmt(d.useful_rate, 100) + "%"}
                  </p>
                </article>
              );
            })}
          <small>每批按最后提交的阅读秒数累计。有用率只统计有用与噪音。</small>
        </>
      )}
    </Load>
  );
}
const pages = [
  "今日作战室",
  "K 线与 MA888",
  "持仓与体检",
  "A/B 账本",
  "阅读效率",
  "进化诊断",
];
export function App({ draw }: { draw: Draw }) {
  const [page, go] = useState(0);
  const [selected, choose] = useState("");
  const [ticker, set] = useState("");
  const open = (code: string) => {
    set(code);
    go(1);
  };
  const navigation = (
    <nav aria-label="工作台页面" className="wrap tabs">
      {pages.map((name, i) => (
        <button aria-pressed={i === page} key={name} onClick={() => go(i)}>
          {name}
        </button>
      ))}
    </nav>
  );
  return (
    <Load<Run[]> path="runs">
      {(runs) => {
        const current = runs.find((x) => x.run_id === selected) ?? runs[0];
        const run = current?.run_id ?? "";
        return (
          <>
            <header className="masthead">
              <div className="wrap brand-row">
                <div className="brand-group">
                  <b className="wordmark">
                    <span aria-hidden="true" className="brand-mark" /> LONEWOLF
                  </b>
                  <span className="mode">
                    {current?.mode_label ??
                      (current ? "历史批次 · 来源待核" : "暂无批次")}
                  </span>
                </div>
                {current && (
                  <div className="batch-controls">
                    <select
                      aria-label="批次"
                      value={run}
                      onChange={(e) => {
                        choose(e.target.value);
                        set("");
                      }}
                    >
                      {runs.map((r) => (
                        <option key={r.run_id} value={r.run_id}>
                          {r.run_date} ·{" "}
                          {r.session_type === "close" ? "盘后" : "盘前增量"} v
                          {r.report_version} · 规则 {r.rules_version}
                        </option>
                      ))}
                    </select>
                    <small className="market-date">
                      {current.market_as_of
                        ? "行情截至 " + current.market_as_of
                        : current.market_enabled === false
                        ? "未启用行情"
                        : "行情日期待核"}
                    </small>
                  </div>
                )}
              </div>
              {navigation}
            </header>
            <main className="wrap workbench">
              <div className="page-heading">
                <h1>{pages[page]}</h1>
                {page === 0 && current && (
                  <small>
                    {current.run_date} ·{" "}
                    {current.session_type === "close" ? "盘后复盘" : "盘前增量"}
                  </small>
                )}
              </div>
              <div key={run}>
                {page === 5 ? (
                  <Evolution />
                ) : page === 2 ? (
                  <Portfolio run={run} />
                ) : page === 4 ? (
                  <Stats />
                ) : !run ? (
                  <p className="empty">暂无批次，请先运行离线演示</p>
                ) : page === 0 ? (
                  <Room run={run} open={open} />
                ) : page === 1 ? (
                  <Chart draw={draw} initial={ticker} run={run} open={open} />
                ) : (
                  <Book run={run} open={open} />
                )}
              </div>
              <footer>
                仅供个人本地研究与复盘学习，不构成投资建议。无实盘交易功能。
              </footer>
            </main>
          </>
        );
      }}
    </Load>
  );
}
