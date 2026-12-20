import { useRef, useState } from "react";
import { api, Load } from "./api";
type Ref = {
  anchor: string;
  text: string;
  topic_id?: string;
  announcement_id?: string;
  version?: number;
};
type Item = {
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
  falsification_conditions: unknown[];
  event_direction: string;
};
type Report = {
  brief: string;
  gaps: string[];
  events: Item[];
  decisions: { refs: Ref[]; reason: string }[];
};

export function Vote({
  run,
  event = "batch",
  since,
}: {
  run: string;
  event?: string;
  since: number;
}) {
  const [message, set] = useState("");
  const [busy, lock] = useState(false);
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
      set("已保存 · " + labels[action]);
    } catch {
      set("保存失败，请重试");
    } finally {
      lock(false);
    }
  }
  const labels: Record<string, string> = {
    useful: "有用",
    noise: "噪音",
    missed: "漏报补录",
  };
  return (
    <div className="flex flex-wrap gap-2 items-center">
      {Object.entries(labels).map(([key, title]) => (
        <button key={key} disabled={busy} onClick={() => submit(key)}>
          {title}
        </button>
      ))}
      <small role="status">{message}</small>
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
  const dialog = useRef<HTMLDialogElement>(null);
  const [source, set] = useState<Ref>();
  const [since] = useState(Date.now);
  const links = (refs: Ref[]) =>
    refs.map((r, i) => (
      <button
        className="link"
        key={i}
        onClick={() => {
          set(r);
          dialog.current?.showModal();
        }}
      >
        原文 {i + 1} · {r.anchor || "正文"} ↗
      </button>
    ));
  return (
    <Load<Report> path={"runs/" + run}>
      {(data) => {
        const [header, ...sections] = data.brief
          .replace(/\n本项目仅作为个人本地投研辅助.*$/, "")
          .split(/\n(?=[①②③④])/);
        return (
          <>
            <small>
              {header
                .replace("T", " ")
                .replace(":00+08:00", "")
                .replace("本人单聊预览", "批次简报")}
            </small>
            <section className="brief grid gap-3 md:grid-cols-2 xl:grid-cols-4">
              {sections.map((text, i) => {
                const [title, ...body] = text.split("\n");
                return (
                  <article key={i}>
                    <h3>{title}</h3>
                    <p>
                      {body
                        .join("\n")
                        .replaceAll("PENDING_REVIEW", "待核")
                        .replaceAll(
                          "REJECT_BELOW_MA888",
                          "MA888 深破或长期破位"
                        )
                        .replaceAll("OFFENSE", "进攻")
                        .replaceAll("DEFENSE", "防守")
                        .replaceAll("NEUTRAL", "中性")}
                    </p>
                  </article>
                );
              })}
            </section>
            <h2>
              事件精研 <small>{data.events.length} 条</small>
            </h2>
            {!data.events.length && <p>本批没有精研事件</p>}
            {data.events.map((e) => (
              <article key={e.event_id}>
                <div className="flex gap-2 flex-wrap items-center">
                  {e.tickers.map((t) => (
                    <button className="primary" key={t} onClick={() => open(t)}>
                      {t} ↗
                    </button>
                  ))}
                  <small>
                    {e.verification_level === "CROSS_VERIFIED"
                      ? "交叉验证"
                      : e.verification_level === "VERIFIED_FILING"
                      ? "正式披露"
                      : e.verification_level}{" "}
                    · 事件分 {e.signal_score}
                  </small>
                  {e.event_direction === "NEGATIVE_UPDATE" && (
                    <strong>反向变化</strong>
                  )}
                </div>
                <h3>{e.fact_summary}</h3>
                <p>
                  {e.inferred_impact_and_assumptions} {e.elasticity}
                </p>
                {[
                  ["反证", e.counterarguments],
                  ["失效条件", e.falsification_conditions],
                  ["待核", e.pending_fields],
                ].map(
                  ([key, items]) =>
                    Array.isArray(items) &&
                    items.length > 0 && (
                      <p key={String(key)}>
                        {String(key)} ·{" "}
                        {items
                          .map((x) =>
                            typeof x === "string" ? x : JSON.stringify(x)
                          )
                          .join(" / ")}
                      </p>
                    )
                )}
                <div>{links(e.evidence_refs)}</div>
                <details>
                  <summary>关联持仓用事件编号</summary>
                  <code>{e.event_id}</code>
                </details>
                <Vote run={run} event={e.event_id} since={since} />
              </article>
            ))}
            <details>
              <summary>采集底稿与待核项 · {data.gaps.length} 项缺口</summary>
              {data.gaps.map((g, i) => (
                <p key={i}>{g}</p>
              ))}
              {data.decisions.map((d, i) => (
                <div key={i}>
                  {d.reason} {links(d.refs)}
                </div>
              ))}
            </details>
            <h3>整批反馈</h3>
            <Vote run={run} since={since} />
            <dialog ref={dialog}>
              <button onClick={() => dialog.current?.close()}>关闭 ×</button>
              <h2>证据原文</h2>
              <small>
                {source?.topic_id || source?.announcement_id}{" "}
                {source?.version && "v" + source.version} · {source?.anchor}
              </small>
              <pre>{source?.text}</pre>
            </dialog>
          </>
        );
      }}
    </Load>
  );
}
