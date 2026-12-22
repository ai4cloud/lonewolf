import { useEffect, useRef, useState } from "react";
import { Load, api, fmt } from "./api";
import { display, Metric, Names, stock } from "./presentation";
const names: Record<string, string> = {
  BUY: "买入",
  SELL: "卖出",
  BONUS: "送股",
  DIVIDEND: "分红",
};
type Trade = {
  id: number;
  day: string;
  ticker: string;
  quantity: number;
  price: string;
  fee: string;
  event_id: string | null;
  action: string;
};
type Position = {
  ticker: string;
  quantity: number;
  average: string | null;
  cost: string;
  realized: string;
};
type Report = {
  items: {
    ticker: string;
    age: number | null;
    price_day: string | null;
    risk_day: string | null;
    close: number | null;
    alerts: string[];
    negative: { text: string }[];
    stops: { atr_stop?: number | null; structural_stop?: number | null };
  }[];
};
const labels: Record<string, string> = {
  NEGATIVE_UPDATE: "公告或事件反证",
  atr_stop: "ATR 止损触发",
  structural_stop: "结构止损触发",
};
export function Portfolio({ run }: { run: string }) {
  const [editing, edit] = useState<Trade>();
  const [message, tell] = useState("");
  const [version, bump] = useState(0);
  const [report, show] = useState<Report | null>();
  const [checking, setChecking] = useState(false);
  const [readError, setReadError] = useState(false);
  const [busy, lock] = useState(false);
  const generation = useRef(0);
  useEffect(() => {
    if (!run) return;
    const current = ++generation.current;
    setChecking(true);
    setReadError(false);
    api<Report | null>("runs/" + run + "/health")
      .then(
        (data) => {
          if (current === generation.current) show(data);
        },
        () => {
          if (current === generation.current) setReadError(true);
        }
      )
      .finally(() => {
        if (current === generation.current) setChecking(false);
      });
    return () => {
      generation.current++;
    };
  }, [run]);

  async function operate(task: () => Promise<unknown>, health = false) {
    const current = ++generation.current;
    lock(true);
    setChecking(false);
    setReadError(false);
    tell("处理中…");
    try {
      const result = await task();
      if (current !== generation.current) return;
      if (health) show(result as Report);
      else {
        show(undefined);
        bump((v) => v + 1);
        edit(undefined);
      }
      tell(health ? "已读取本批体检" : "流水已保存");
    } catch {
      if (current === generation.current)
        tell("操作失败，请核对输入、日期顺序与可用余量");
    } finally {
      if (current === generation.current) lock(false);
    }
  }
  return (
    <Load<{ positions: Position[]; trades: Trade[]; ticker_names?: Names }>
      key={version}
      path={run ? "portfolio?run_id=" + encodeURIComponent(run) : "portfolio"}
    >
      {(p) => (
        <>
          <div className="metrics">
            <Metric
              label="持有标的"
              value={p.positions.filter((x) => x.quantity > 0).length}
            />
            <Metric
              label="持仓总成本"
              value={
                "¥" +
                p.positions.reduce((n, x) => n + Number(x.cost), 0).toFixed(2)
              }
            />
            <Metric
              label="已实现盈亏"
              value={
                "¥" +
                p.positions
                  .reduce((n, x) => n + Number(x.realized), 0)
                  .toFixed(2)
              }
            />
            <Metric
              label="触发预警"
              value={
                report?.items.reduce((n, item) => n + item.alerts.length, 0) ??
                "—"
              }
            />
          </div>
          <section className="flex items-center gap-3 flex-wrap">
            <button
              disabled={busy || !run}
              className="primary"
              onClick={() =>
                operate(() => api("runs/" + run + "/health", {}), true)
              }
            >
              重新体检
            </button>
            <small>
              按截至本批日期的最新流水体检。输入不变时复用结果，修订后可在同批重新体检。
            </small>
            <strong role="status">{message}</strong>
          </section>
          {checking && <p role="status">正在读取已有体检…</p>}
          {readError && <p role="alert">读取已有体检失败，可重新体检</p>}
          {run && report === null && <p className="muted">本批暂无有效体检</p>}
          {report && !report.items.length && <p>本批无未平仓记录</p>}
          {report?.items.map((item) => (
            <article key={item.ticker}>
              <h3>
                {stock(item.ticker, p.ticker_names?.[item.ticker])} · 持有{" "}
                {item.age ?? "待核"} 交易日
              </h3>
              <strong>
                {item.alerts.map((a) => labels[a] || display(a)).join(" / ") ||
                  "未触发预警"}
              </strong>
              {item.negative.map((n, i) => (
                <p key={i}>{n.text}</p>
              ))}
              <p>
                行情 {item.price_day || "待核"} · 收盘 {fmt(item.close)}
                &emsp;ATR 止损 {fmt(item.stops.atr_stop)}&emsp;结构止损{" "}
                {fmt(item.stops.structural_stop)}
                &emsp;风险数据 {item.risk_day || "待核"}
              </p>
            </article>
          ))}
          <h2>全部流水汇总</h2>
          {!p.positions.length && <p>尚无流水，先录入一笔买入</p>}
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  {[
                    "代码",
                    "持有股数",
                    "每股成本",
                    "剩余成本",
                    "已实现盈亏",
                  ].map((x) => (
                    <th key={x}>{x}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {p.positions.map((x) => (
                  <tr key={x.ticker}>
                    <td>{stock(x.ticker, p.ticker_names?.[x.ticker])}</td>
                    <td>{x.quantity}</td>
                    <td>{x.average || "已平仓"}</td>
                    <td>{x.cost}</td>
                    <td>{x.realized}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <article>
            <h3>{editing ? "修订流水 #" + editing.id : "新增流水"}</h3>
            <form
              className="flex flex-wrap gap-3 items-end"
              key={editing?.id ?? 0}
              onSubmit={(e) => {
                e.preventDefault();
                const values = Object.fromEntries(
                  new FormData(e.currentTarget)
                );
                operate(() =>
                  api(
                    "trades" + (editing ? "/" + editing.id : ""),
                    {
                      ...values,
                      quantity: Number(values.quantity),
                      event_id: values.event_id || null,
                    },
                    editing ? "PUT" : "POST"
                  )
                );
              }}
            >
              <label>
                日期
                <input
                  name="day"
                  type="date"
                  required
                  defaultValue={editing?.day}
                />
              </label>
              <label>
                代码
                <input
                  name="ticker"
                  required
                  pattern="[0-9]{6}"
                  placeholder="000001"
                  defaultValue={editing?.ticker}
                />
              </label>
              <label>
                类型
                <select name="action" defaultValue={editing?.action}>
                  {Object.entries(names).map(([key, v]) => (
                    <option key={key} value={key}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                股数
                <input
                  type="number"
                  name="quantity"
                  min="0"
                  required
                  defaultValue={editing?.quantity ?? 100}
                />
              </label>
              <label>
                单价 / 每股分红
                <input
                  type="number"
                  step="0.000001"
                  name="price"
                  min="0"
                  required
                  defaultValue={editing?.price ?? 0}
                />
              </label>
              <label>
                费用
                <input
                  type="number"
                  step="0.000001"
                  name="fee"
                  min="0"
                  required
                  defaultValue={editing?.fee ?? 0}
                />
              </label>
              <label>
                买入关联事件
                <input
                  name="event_id"
                  placeholder="可留空"
                  defaultValue={editing?.event_id ?? ""}
                />
              </label>
              <button disabled={busy} className="primary">
                保存
              </button>
              {editing && (
                <button type="button" onClick={() => edit(undefined)}>
                  取消
                </button>
              )}
            </form>
            <p>
              送股填新增股数，单价填 0。分红股数填
              0，单价填每股净分红。两者费用均填 0。
            </p>
            <details>
              <summary>批量导入 JSON 数组或 CSV 文本</summary>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  const value = String(
                    new FormData(e.currentTarget).get("text")
                  ).trim();
                  operate(() =>
                    api(
                      "import",
                      value.startsWith("[") ? JSON.parse(value) : { csv: value }
                    )
                  );
                }}
              >
                <textarea
                  name="text"
                  required
                  placeholder="ticker,day,action,quantity,price,fee,event_id"
                />
                <button disabled={busy}>导入流水</button>
              </form>
            </details>
          </article>
          {p.trades
            .slice()
            .reverse()
            .map((x) => (
              <div className="row flex flex-wrap gap-2 items-center" key={x.id}>
                <span className="grow">
                  {x.day}&emsp;{stock(x.ticker, p.ticker_names?.[x.ticker])}
                  &emsp;{names[x.action]} {x.quantity} 股 × {x.price}&emsp;费用{" "}
                  {x.fee}
                </span>
                <button onClick={() => edit(x)}>编辑</button>
                <button
                  disabled={busy}
                  onClick={() =>
                    window.confirm("删除此笔流水并重算成本？") &&
                    operate(() => api("trades/" + x.id, undefined, "DELETE"))
                  }
                >
                  删除
                </button>
              </div>
            ))}
        </>
      )}
    </Load>
  );
}
