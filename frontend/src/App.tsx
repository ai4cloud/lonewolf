import { useState } from "react";
import { Evolution } from "./Evolution";
import { Room } from "./Room";
import { Book } from "./Book";
import { Portfolio } from "./Portfolio";
import { Chart, Draw } from "./Chart";
import { Load, Run, fmt } from "./api";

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
          <h2>每日阅读效率</h2>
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
  const [ticker, set] = useState("000001");
  const open = (code: string) => {
    set(code);
    go(1);
  };
  return (
    <>
      <header>
        <div className="wrap flex flex-wrap gap-4 justify-between items-center">
          <b>◢ LONEWOLF</b>
          <small>本地研究&emsp; /&emsp;离线模拟</small>
        </div>
      </header>
      <main className="wrap">
        <nav className="flex flex-wrap gap-2">
          {pages.map((name, i) => (
            <button aria-pressed={i === page} key={i} onClick={() => go(i)}>
              {name}
            </button>
          ))}
        </nav>
        <Load<Run[]> path="runs">
          {(runs) => {
            const current = runs.find((x) => x.run_id === selected) ?? runs[0];
            const run = current?.run_id ?? "";
            return (
              <>
                <div className="flex flex-wrap gap-3 items-center justify-between">
                  <h1>{pages[page]}</h1>
                  {!!run && page !== 5 && (
                    <select
                      aria-label="批次"
                      value={run}
                      onChange={(e) => choose(e.target.value)}
                    >
                      {runs.map((r) => (
                        <option key={r.run_id} value={r.run_id}>
                          {r.run_date} ·{" "}
                          {r.session_type === "close" ? "盘后" : "盘前增量"} v
                          {r.report_version}&emsp;规则 {r.rules_version}
                        </option>
                      ))}
                    </select>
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
                    <p>暂无批次，请先运行离线演示</p>
                  ) : page === 0 ? (
                    <Room run={run} open={open} />
                  ) : page === 1 ? (
                    <Chart draw={draw} initial={ticker} run={run} />
                  ) : (
                    <Book run={run} open={open} />
                  )}
                </div>
              </>
            );
          }}
        </Load>
        <footer>
          仅供个人本地研究与复盘学习，不构成投资建议。无实盘交易功能。
        </footer>
      </main>
    </>
  );
}
