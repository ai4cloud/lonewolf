import { useRef, useState } from "react";
import { api, Load } from "./api";
import { display, Metric, Names, stock, Structured } from "./presentation";

type Ref = {
  anchor: string;
  text: string;
  topic_id?: string;
  announcement_id?: string;
  version?: number;
};
export type Item = {
  event_id: string;
  verification_level: string;
  signal_score: number;
  fact_summary: string;
  tickers: string[];
  evidence_refs: Ref[];
  counterarguments: unknown[];
  pending_fields: unknown[];
  inferred_impact_and_assumptions: string;
  elasticity: string;
  assumptions?: unknown;
  falsification_conditions: unknown[];
  event_direction: string;
  category?: string;
  source_count?: number;
  independent_source_count?: number;
  original_fact_count?: number;
  original_fact_basis?: string;
  source_keys?: string[];
  facts?: { quote: string; level: string; evidence_ref: number }[];
};
type Decision = {
  refs: Ref[];
  reason: string;
  broker_org?: string;
  analyst_team?: string;
  credibility_tag?: string;
  scores?: Record<string, unknown>;
  source_channel?: string;
  entered?: boolean;
  noise?: boolean;
  pending?: boolean;
};
type Short = Pick<
  Item,
  "event_id" | "tickers" | "fact_summary" | "verification_level"
> & {
  priority?: boolean;
  reasons?: string[];
  state?: string;
};
type Report = {
  gaps: string[];
  events: Item[];
  decisions: Decision[];
  ticker_names?: Names;
  feedback?: Record<string, string>;
  summary?: {
    inputs: number;
    noise: number;
    noise_rate: number | null;
    researched: number;
    positive: number;
    negative: number;
    reverse_alerts?: number;
    run_cost_cny: string | null;
    day_cost_cny: string | null;
    budget_cny: string | null;
    remaining_cny: string | null;
    usage_day: string;
    mode: string;
    zsxq_status: string;
    pending: number;
  };
  structured_brief?: {
    negatives: Short[];
    picks: Short[];
    technical_ready: boolean;
    market_context?: {
      regime?: string;
      turnover_billion?: number;
      limit_up?: number;
      limit_down?: number;
    } | null;
    blocked: Short[];
    gaps: { category: string; items: string[] }[];
  };
};

export function Vote({
  run,
  event = "batch",
  since,
  initial,
}: {
  run: string;
  event?: string;
  since: number;
  initial?: string;
}) {
  const [message, set] = useState("");
  const [selected, select] = useState(initial);
  const [busy, lock] = useState(false);
  const labels: Record<string, string> = {
    useful: "有用",
    noise: "噪音",
    missed: "漏报补录",
  };
  async function submit(action: string) {
    const detail =
      action === "missed" ? window.prompt("补录遗漏的证据或线索")?.trim() : "";
    if (action === "missed" && !detail) return;
    lock(true);
    try {
      await api("feedback", {
        run_id: run,
        event_id: event,
        action,
        detail,
        seconds: Math.max(0, Math.floor((Date.now() - since) / 1000)),
      });
      select(action);
      set("已保存 · " + labels[action]);
    } catch {
      set("保存失败，请重试");
    } finally {
      lock(false);
    }
  }
  return (
    <div className="vote flex flex-wrap gap-2 items-center">
      {Object.entries(labels).map(([key, title]) => (
        <button
          key={key}
          aria-pressed={selected === key}
          disabled={busy}
          onClick={() => submit(key)}
        >
          {title}
        </button>
      ))}
      <small role="status">{message}</small>
    </div>
  );
}

export function useEvidence() {
  const dialog = useRef<HTMLDialogElement>(null);
  const [source, set] = useState<Ref>();
  const show = (ref: Ref) => {
    set(ref);
    dialog.current?.showModal();
  };
  return {
    show,
    drawer: (
      <dialog
        ref={dialog}
        className="evidence-drawer"
        aria-labelledby="evidence-title"
      >
        <div className="drawer-heading">
          <h2 id="evidence-title">证据原文</h2>
          <button onClick={() => dialog.current?.close()}>关闭 ×</button>
        </div>
        <small>
          {source?.topic_id || source?.announcement_id}{" "}
          {source?.version && "v" + source.version} · {source?.anchor || "正文"}
        </small>
        <pre>{source?.text}</pre>
      </dialog>
    ),
  };
}

function EvidenceLinks({
  refs,
  show,
}: {
  refs: Ref[];
  show: (r: Ref) => void;
}) {
  return (
    <div className="evidence-links">
      {refs.map((r, i) => (
        <button className="link" key={i} onClick={() => show(r)}>
          原文 {i + 1} · {r.anchor || "正文"} ↗
        </button>
      ))}
    </div>
  );
}

function Tickers({
  tickers,
  names,
  open,
}: {
  tickers: string[];
  names: Names;
  open: (code: string) => void;
}) {
  return (
    <>
      {tickers.map((t) => (
        <button className="ticker-chip" key={t} onClick={() => open(t)}>
          {stock(t, names[t])} ↗
        </button>
      ))}
    </>
  );
}

export function EventCard({
  event: e,
  run,
  since,
  names,
  open,
  show,
  vote,
}: {
  event: Item;
  run: string;
  since: number;
  names: Names;
  open: (code: string) => void;
  show: (ref: Ref) => void;
  vote?: string;
}) {
  const reverse = e.event_direction === "NEGATIVE_UPDATE";
  const factCount = e.original_fact_count ?? e.independent_source_count;
  return (
    <article className={"research-card" + (reverse ? " reverse" : "")}>
      <div className="event-meta">
        <Tickers tickers={e.tickers} names={names} open={open} />
        {e.category && <span className="badge">{display(e.category)}</span>}
        <span className={"badge " + (reverse ? "red" : "teal")}>
          {display(e.event_direction)}
        </span>
        <span className="badge">{display(e.verification_level)}</span>
        <span className="event-score">
          事件分 <b>{e.signal_score}</b>
        </span>
      </div>
      <p className="event-source">
        {e.source_count == null
          ? "署名信源待核"
          : `署名信源 ${e.source_count} 组`}
        {!!e.source_keys?.length && (
          <>
            {" "}
            · {e.source_keys.map((key) => key.replace("::", " / ")).join(" · ")}
          </>
        )}
        {factCount != null && (
          <>
            {" "}
            · 原始事实计数 {factCount}（
            {e.original_fact_basis ?? "计数依据待核"}）
          </>
        )}
      </p>
      <h3>{e.fact_summary}</h3>
      {!!e.facts?.length && (
        <details>
          <summary>逐字事实摘录</summary>
          <ul className="detail-list">
            {e.facts.map((f, i) => (
              <li key={i}>
                <button
                  className="link quote"
                  disabled={!e.evidence_refs[f.evidence_ref]}
                  onClick={() => show(e.evidence_refs[f.evidence_ref])}
                >
                  {f.quote} ↗
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
      {(e.inferred_impact_and_assumptions || e.elasticity) && (
        <div className="impact">
          <h4>影响与弹性</h4>
          {(e.assumptions ?? e.inferred_impact_and_assumptions) != null && (
            <Structured
              value={e.assumptions ?? e.inferred_impact_and_assumptions}
            />
          )}
          {e.elasticity && <p>{e.elasticity}</p>}
        </div>
      )}
      <div className="counter-grid">
        <div>
          <h4>强制反证</h4>
          <Structured value={e.counterarguments} />
        </div>
        <div>
          <h4>证伪条件</h4>
          <Structured value={e.falsification_conditions} />
        </div>
      </div>
      {!!e.pending_fields.length && (
        <div className="pending">
          <h4>待核项</h4>
          <Structured value={e.pending_fields} />
        </div>
      )}
      <EvidenceLinks refs={e.evidence_refs} show={show} />
      <div className="event-actions">
        <details>
          <summary>关联持仓用事件编号</summary>
          <code>{e.event_id}</code>
        </details>
        <Vote run={run} event={e.event_id} since={since} initial={vote} />
      </div>
    </article>
  );
}

const eventFilters = ["全部", "反向预警", "正式披露 / 交叉验证", "含待核项"];
const routeFilters = ["全部", "已进事件", "已过滤噪音", "缺口与待核"];
const verified = (e: Item) =>
  ["CROSS_VERIFIED", "VERIFIED_FILING"].includes(e.verification_level);
function Filters({
  options,
  current,
  select,
  label,
}: {
  options: string[];
  current: number;
  select: (value: number) => void;
  label: string;
}) {
  return (
    <div className="filters" role="group" aria-label={label}>
      {options.map((name, i) => (
        <button
          key={name}
          aria-pressed={current === i}
          onClick={() => select(i)}
        >
          {name}
        </button>
      ))}
    </div>
  );
}

export function Room({
  run,
  open,
}: {
  run: string;
  open: (ticker: string) => void;
}) {
  const { show, drawer } = useEvidence();
  const [since] = useState(Date.now);
  const [eventFilter, selectEvents] = useState(0);
  const [routeFilter, selectRoutes] = useState(0);
  return (
    <Load<Report> path={"runs/" + run}>
      {(data) => {
        const names = data.ticker_names ?? {};
        const summary = data.summary;
        const brief = data.structured_brief;
        const fee = (value?: string | null) => {
          if (value == null) return "—";
          const [whole, fraction = ""] = value.split(".");
          return "¥" + whole + "." + fraction.padEnd(2, "0");
        };
        const events = data.events.filter(
          (e) =>
            [
              true,
              e.event_direction === "NEGATIVE_UPDATE",
              verified(e),
              e.pending_fields.length > 0 ||
                ["PENDING", "PENDING_REVIEW"].includes(e.verification_level),
            ][eventFilter]
        );
        const rows = data.decisions.filter(
          (d) => [true, d.entered, d.noise, d.pending][routeFilter]
        );
        const gaps = brief?.gaps ?? [
          { category: "内容与核验", items: data.gaps },
        ];
        const briefList = (list: Short[]) => (
          <ul className="brief-list">
            {list.map((e) => (
              <li key={e.event_id}>
                <div className="event-meta">
                  <Tickers tickers={e.tickers} names={names} open={open} />
                  {e.priority && <span className="badge red">持仓或关注</span>}
                  {e.state && (
                    <span className="badge teal">
                      MA888 · {display(e.state)}
                    </span>
                  )}
                  {e.reasons?.map((r, i) => (
                    <span className="badge amber" key={i}>
                      {display(r)}
                    </span>
                  ))}
                </div>
                <p>{e.fact_summary}</p>
              </li>
            ))}
          </ul>
        );
        return (
          <>
            {summary && (
              <div className="metrics">
                <Metric
                  label="本批处理"
                  value={
                    <>
                      {summary.inputs} <small>篇</small>
                    </>
                  }
                  detail={
                    <>
                      过滤 {summary.noise} 篇 · 降噪{" "}
                      {summary.noise_rate == null
                        ? "—"
                        : (summary.noise_rate * 100).toFixed(1) + "%"}
                    </>
                  }
                />
                <Metric
                  label="精研事件"
                  value={
                    <>
                      {summary.researched} <small>条</small>
                    </>
                  }
                  detail={
                    <>
                      正向 {summary.positive} ·{" "}
                      <span className={summary.negative ? "text-red" : ""}>
                        反向精研 {summary.negative}
                      </span>
                      {!!summary.reverse_alerts && (
                        <span className="text-red">
                          {" "}
                          · 预警 {summary.reverse_alerts}
                        </span>
                      )}
                    </>
                  }
                />
                <Metric
                  label="当日模型估算费用"
                  value={
                    <>
                      {fee(summary.day_cost_cny)}{" "}
                      <small>/ {fee(summary.budget_cny)}</small>
                    </>
                  }
                  detail={
                    <>
                      {summary.day_cost_cny != null &&
                        summary.budget_cny != null &&
                        Number(summary.budget_cny) > 0 && (
                          <progress
                            aria-label="当日预算用量"
                            max={Number(summary.budget_cny)}
                            value={Number(summary.day_cost_cny)}
                          />
                        )}
                      本批 {fee(summary.run_cost_cny)} · 余{" "}
                      {fee(summary.remaining_cny)}
                      <br />
                      {summary.usage_day}
                      {summary.mode === "demo" ? " · 模拟口径" : ""}
                    </>
                  }
                />
                <Metric
                  label="采集与缺口"
                  tone={summary.pending ? "metric-warning" : ""}
                  value={
                    <>
                      {summary.pending} <small>项待核</small>
                    </>
                  }
                  detail={
                    <a href="#gaps" className="link">
                      星球 · {summary.zsxq_status} ↘
                    </a>
                  }
                />
              </div>
            )}
            <h2>批次简报</h2>
            <section className="brief">
              <article
                className={
                  "brief-card " + (brief?.negatives.length ? "reverse" : "")
                }
              >
                <h3>
                  持仓与关注反证{" "}
                  <span className="count">{brief?.negatives.length ?? 0}</span>
                </h3>
                {brief?.negatives.length ? (
                  briefList(brief.negatives)
                ) : (
                  <p className="muted">本批已读材料未见反向变化</p>
                )}
              </article>
              <article className="brief-card picks">
                <h3>
                  今日精选{" "}
                  <span className="count">{brief?.picks.length ?? 0}</span>
                </h3>
                {brief?.market_context && (
                  <p className="muted market-context">
                    {[
                      brief.market_context.regime &&
                        display(brief.market_context.regime),
                      brief.market_context.turnover_billion != null &&
                        "全A " +
                          (
                            brief.market_context.turnover_billion * 10
                          ).toLocaleString("zh-CN", {
                            maximumFractionDigits: 2,
                          }) +
                          " 亿元",
                      brief.market_context.limit_up != null &&
                        brief.market_context.limit_down != null &&
                        "涨跌停 " +
                          brief.market_context.limit_up +
                          "/" +
                          brief.market_context.limit_down +
                          (brief.market_context.limit_down === 0 &&
                          brief.market_context.limit_up > 0
                            ? "（无跌停）"
                            : ""),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </p>
                )}
                {brief && !brief.technical_ready && (
                  <p className="muted">
                    仅列已核验正向事件，未做行情技术筛选。
                  </p>
                )}
                {brief?.picks.length ? (
                  briefList(brief.picks)
                ) : (
                  <p className="muted">暂无入列标的</p>
                )}
              </article>
              <article className="brief-card blocked">
                <h3>
                  技术规则拦截{" "}
                  <span className="count">{brief?.blocked.length ?? 0}</span>
                </h3>
                {brief?.blocked.length ? (
                  briefList(brief.blocked)
                ) : (
                  <p className="muted">本批无技术拦截记录</p>
                )}
              </article>
              <article id="gaps" className="brief-card gaps" tabIndex={-1}>
                <h3>
                  采集缺口与待核{" "}
                  <span className="count">{data.gaps.length}</span>
                </h3>
                {data.gaps.length ? (
                  gaps.map((g) => (
                    <div key={g.category}>
                      <h4>{g.category}</h4>
                      <Structured value={g.items} />
                    </div>
                  ))
                ) : (
                  <p className="muted">已启用渠道无已知缺口</p>
                )}
              </article>
            </section>
            <div className="section-heading">
              <h2>
                事件精研{" "}
                <span className="count">
                  {events.length} / {data.events.length}
                </span>
              </h2>
              <Filters
                options={eventFilters}
                current={eventFilter}
                select={selectEvents}
                label="筛选精研事件"
              />
            </div>
            {!events.length && <p className="empty">当前筛选下没有精研事件</p>}
            {events.map((e) => (
              <EventCard
                key={e.event_id}
                event={e}
                run={run}
                since={since}
                names={names}
                open={open}
                show={show}
                vote={data.feedback?.[e.event_id]}
              />
            ))}
            <details className="panel routes">
              <summary>
                全量帖子去向与缺口底稿{" "}
                <span className="count">{data.decisions.length} 篇</span>
              </summary>
              <Filters
                options={routeFilters}
                current={routeFilter}
                select={selectRoutes}
                label="筛选帖子去向"
              />
              <p className="muted" aria-live="polite">
                显示 {rows.length} / {data.decisions.length} 篇
              </p>
              {rows.map((d, i) => (
                <div key={i} className="route-row">
                  <div>
                    <b>{display(d.reason)}</b>
                    <div className="event-meta">
                      <small>
                        {[d.source_channel, d.broker_org, d.analyst_team]
                          .flatMap((v) => (v ? [display(v)] : []))
                          .join(" · ") || "信源待核"}
                      </small>
                      {d.credibility_tag && (
                        <span className="badge">
                          {display(d.credibility_tag)}
                        </span>
                      )}
                    </div>
                  </div>
                  {d.scores && <Structured value={d.scores} />}
                  <EvidenceLinks refs={d.refs} show={show} />
                </div>
              ))}
              {routeFilter === 3 &&
                gaps.map((g) => (
                  <div key={g.category}>
                    <h4>{g.category}</h4>
                    <Structured value={g.items} />
                  </div>
                ))}
            </details>
            <h3>整批反馈</h3>
            <Vote run={run} since={since} initial={data.feedback?.batch} />
            {drawer}
          </>
        );
      }}
    </Load>
  );
}
