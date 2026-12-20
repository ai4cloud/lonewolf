import { useEffect, useRef, useState } from "react";
import { Load, fmt } from "./api";
type Point = {
  time: string;
  open: number;
  high: number;
  low: number;
  close: number;
  ma20: number | null;
  ma888: number | null;
  lower: number | null;
  upper: number | null;
};
type Signal = {
  day: string;
  state: string;
  atr_stop: number | null;
  structural_stop: number | null;
};
export type Series = { points: Point[]; signals: Signal[] };
export type Draw = (el: HTMLElement, series: Series) => () => void;
const states: Record<string, string> = {
  MA888_INSTANT_BOUNCE: "点刹",
  MA888_BASE_BREAKOUT: "蓄势突破",
  MA888_APPROACHING: "上方逼近",
  MA888_SHALLOW_BREAK: "浅破",
  MA888_PROLONGED_OR_DEEP_BELOW: "深破或长期破位",
  INSUFFICIENT_HISTORY: "历史不足",
  MA888_ON_LINE_NEUTRAL: "贴线中性",
  MA888_ABOVE_NORMAL: "线上常态",
};
export function layers({ points, signals }: Series) {
  const keys = ["ma20", "ma888", "lower", "upper"] as const;
  const lines = keys.map((k, i) => ({
    title: ["MA20", "MA888", "下沿", "上沿"][i],
    color: ["#d98812", "#3143a2", "#448f97", "#448f97"][i],
    data: points.flatMap((p) =>
      p[k] == null ? [] : [{ time: p.time, value: p[k] }]
    ),
  }));
  const stops = signals
    .flatMap((s) => [
      { title: "ATR 止损", price: s.atr_stop, color: "#ac3321" },
      { title: "结构止损", price: s.structural_stop, color: "#623b8d" },
    ])
    .flatMap((x) => (x.price === null ? [] : [{ ...x, price: x.price }]));
  return {
    lines,
    stops,
    markers: signals.map((s) => ({
      time: s.day,
      text: states[s.state] ?? s.state,
      position: "aboveBar" as const,
      shape: "arrowDown" as const,
      color: "#172e45",
    })),
  };
}

function Canvas({ series, draw }: { series: Series; draw: Draw }) {
  const el = useRef<HTMLDivElement>(null);
  const [error, set] = useState(false);
  useEffect(() => {
    try {
      return draw(el.current!, series);
    } catch {
      set(true);
    }
  }, [series, draw]);
  return (
    <article>
      {error && <p role="alert">图表初始化失败</p>}
      <div className="plot" ref={el} />
      <p>前复权日 K · MA20 / MA888 · 关注带下沿 × 0.95，上沿 ÷ 0.95</p>
      {!series.signals.length && <p>本批没有该股信号</p>}
      {series.signals.map((s, i) => (
        <p key={i}>
          {s.day} · {states[s.state] ?? s.state}&emsp;ATR 止损 {fmt(s.atr_stop)}
          &emsp;结构止损 {fmt(s.structural_stop)}
        </p>
      ))}
      <small>
        TradingView Lightweight Charts™ v5.0.8 · © 2025{" "}
        <a
          href="https://www.tradingview.com/"
          rel="noreferrer"
          onClick={(e) => e.preventDefault()}
        >
          TradingView, Inc.
        </a>{" "}
        · Apache 2.0（离线）
      </small>
    </article>
  );
}
export function Chart({
  run,
  initial,
  draw,
}: {
  run: string;
  initial: string;
  draw: Draw;
}) {
  const [ticker, set] = useState(initial);
  return (
    <>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          set(String(new FormData(e.currentTarget).get("ticker")));
        }}
      >
        <input
          name="ticker"
          aria-label="证券代码"
          defaultValue={ticker}
          pattern="[0-9]{6}"
          required
        />{" "}
        <button className="primary">查看日 K</button>
      </form>
      <h2>{ticker} · 前复权</h2>
      <Load<Series> path={"runs/" + run + "/chart/" + ticker}>
        {(series) =>
          series.points.length ? (
            <Canvas series={series} draw={draw} />
          ) : (
            <p>暂无有效交易日</p>
          )
        }
      </Load>
    </>
  );
}
