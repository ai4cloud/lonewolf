import { useEffect, useRef, useState } from "react";
import { Load, fmt } from "./api";
import { display, Names, stock } from "./presentation";
import { EventCard, Item, useEvidence } from "./Room";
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
  volume?: number | null;
  amount_wan?: number | null;
};
type Signal = {
  day: string;
  state: string;
  atr_stop: number | null;
  structural_stop: number | null;
};
type Candidate = {
  ticker: string;
  name?: string | null;
  state?: string | null;
  event_count: number;
};
type Candidates = {
  picks: Candidate[];
  mentioned: Candidate[];
  holdings: Candidate[];
};
export type Series = {
  points: Point[];
  signals: Signal[];
  ticker_name?: string | null;
  events?: Item[];
  candidates?: Candidates;
  ticker_names?: Names;
  feedback?: Record<string, string>;
};
export type Draw = (el: HTMLElement, series: Series) => () => void;
const legend = [
  ["MA20", "#b66c10"],
  ["MA888", "#4d50a0"],
  ["关注带下沿", "#087b78"],
  ["关注带上沿", "#48a4a1"],
  ["ATR 止损", "#ac3321"],
  ["结构止损", "#623b8d"],
  ["成交量（股）", "#dd8f85"],
] as const;
export function layers({ points, signals }: Series) {
  const keys = ["ma20", "ma888", "lower", "upper"] as const;
  const lines = keys.map((k, i) => ({
    title: legend[i][0],
    color: legend[i][1],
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
    volume: points.flatMap((p) =>
      p.volume == null
        ? []
        : [
            {
              time: p.time,
              value: p.volume,
              color:
                p.close >= p.open
                  ? "rgba(201,59,43,0.50)"
                  : "rgba(15,118,110,0.50)",
            },
          ]
    ),
    markers: [...signals]
      .sort((a, b) => a.day.localeCompare(b.day))
      .map((s) => ({
        time: s.day,
        text: display(s.state),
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
    <article className="chart-panel">
      <div className="chart-legend">
        <b>前复权日 K</b>
        {legend.map(([label, color], index) => (
          <span key={label}>
            <i className={"legend-swatch swatch-" + index} data-color={color} />
            {label}
          </span>
        ))}
      </div>
      {error && <p role="alert">图表初始化失败</p>}
      <div className="plot" ref={el} aria-label="前复权日 K 与成交量" />
      {!series.points.some((p) => p.volume != null) && (
        <p className="muted">该标的无可用成交量</p>
      )}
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
  open?: (ticker: string) => void;
}) {
  const seed = initial || "000001";
  return (
    <Load<Series> path={"runs/" + run + "/chart/" + seed}>
      {(first) => (
        <ChartDesk
          key={seed}
          first={first}
          initial={initial}
          seed={seed}
          run={run}
          draw={draw}
        />
      )}
    </Load>
  );
}

function ChartDesk({
  first,
  initial,
  seed,
  run,
  draw,
}: {
  first: Series;
  initial: string;
  seed: string;
  run: string;
  draw: Draw;
}) {
  const groups: [string, Candidate[]][] = [
    ["本批精选", first.candidates?.picks ?? []],
    ["事件提及", first.candidates?.mentioned ?? []],
    ["当前持仓", first.candidates?.holdings ?? []],
  ];
  const [ticker, choose] = useState(
    initial ||
      groups.find(([, entries]) => entries.length)?.[1][0].ticker ||
      seed
  );
  const [search, filter] = useState("");
  const [since] = useState(Date.now);
  const { show, drawer } = useEvidence();
  const query = search.trim().toLowerCase();
  const detail = (series: Series) => {
    const latest = series.points.at(-1);
    const signal = series.signals.at(-1);
    const candidate = groups
      .flatMap(([, rows]) => rows)
      .find((c) => c.ticker === ticker);
    const state = signal?.state ?? candidate?.state;
    return (
      <>
        <article className="chart-overview">
          <div>
            <h2>{stock(ticker, series.ticker_name)} · 前复权</h2>
            <p className="muted">{latest?.time ?? "暂无有效交易日"}</p>
          </div>
          <dl className="quote-grid">
            <div>
              <dt>最新收盘</dt>
              <dd>{fmt(latest?.close)}</dd>
            </div>
            <div>
              <dt>MA888 状态</dt>
              <dd>{state ? display(state) : "—"}</dd>
            </div>
            <div>
              <dt>ATR 止损</dt>
              <dd>{fmt(signal?.atr_stop)}</dd>
            </div>
            <div>
              <dt>结构止损</dt>
              <dd>{fmt(signal?.structural_stop)}</dd>
            </div>
          </dl>
        </article>
        {series.points.length > 0 && (
          <Canvas key={ticker} series={series} draw={draw} />
        )}
        <h2>
          本批关联事件{" "}
          <span className="count">{series.events?.length ?? 0}</span>
        </h2>
        {!series.events?.length && (
          <p className="empty">本批暂无该股关联事件</p>
        )}
        {series.events?.map((e) => (
          <EventCard
            key={e.event_id}
            event={e}
            run={run}
            since={since}
            names={series.ticker_names ?? {}}
            open={choose}
            show={show}
            vote={series.feedback?.[e.event_id]}
          />
        ))}
      </>
    );
  };
  return (
    <div className="chart-layout">
      <aside className="panel ticker-list" aria-label="标的清单">
        <form
          className="ticker-search"
          onSubmit={(e) => {
            e.preventDefault();
            if (/^[0-9]{6}$/.test(query)) {
              choose(query);
              filter("");
            }
          }}
        >
          <label htmlFor="ticker-query">搜索标的</label>
          <input
            id="ticker-query"
            name="ticker"
            aria-label="证券代码"
            value={search}
            placeholder="简称或六位代码"
            onChange={(e) => filter(e.target.value)}
          />
          <button className="primary" disabled={!/^[0-9]{6}$/.test(query)}>
            查看日 K
          </button>
        </form>
        <div className="candidate-groups">
          {groups.map(([group, entries]) => {
            const visible = entries.filter((c) =>
              stock(c.ticker, c.name).toLowerCase().includes(query)
            );
            return (
              <section key={group}>
                <h3>
                  {group} <span className="count">{visible.length}</span>
                </h3>
                <div className="candidate-list">
                  {visible.map((c) => (
                    <button
                      key={c.ticker}
                      aria-pressed={ticker === c.ticker}
                      onClick={() => {
                        choose(c.ticker);
                        filter("");
                      }}
                    >
                      <b>{stock(c.ticker, c.name)}</b>
                      <small>
                        {c.event_count} 条事件
                        {c.state && " · " + display(c.state)}
                      </small>
                    </button>
                  ))}
                  {!visible.length && <small className="muted">暂无标的</small>}
                </div>
              </section>
            );
          })}
        </div>
      </aside>
      <section className="chart-main">
        {ticker === seed ? (
          detail(first)
        ) : (
          <Load<Series> path={"runs/" + run + "/chart/" + ticker}>
            {detail}
          </Load>
        )}
      </section>
      {drawer}
    </div>
  );
}
