import { ReactNode, useState } from "react";

const labels: Record<string, string> = {
  POSITIVE: "正向催化",
  NEGATIVE_UPDATE: "反向变化",
  PENDING_REVIEW: "待核",
  PENDING: "待核",
  VERIFIED_FILING: "正式披露",
  CROSS_VERIFIED: "交叉验证",
  UNVERIFIED: "未核验",
  RESEARCHED: "已精研",
  ARCHIVED: "留档",
  READY: "待精研",
  DUPLICATE: "同股重复",
  UNVERIFIED_SOURCE: "#出处未知#",
  UNKNOWN_TEAM: "团队待核",
  RATE_LIMITED: "触达频率限制",
  manual_inbox: "本地收件箱",
  base_score: "基础分",
  tag_multiplier: "标签系数",
  broker_override: "券商权重",
  signal_score: "初筛分",
  UNKNOWN_PENDING: "排雷资料待核",
  REJECT_BELOW_MA888: "MA888 深破或长期破位",
  MA888_INSTANT_BOUNCE: "点刹",
  MA888_BASE_BREAKOUT: "蓄势突破",
  MA888_APPROACHING: "上方逼近",
  MA888_SHALLOW_BREAK: "浅破",
  MA888_PROLONGED_OR_DEEP_BELOW: "深破或长期破位",
  INSUFFICIENT_HISTORY: "历史不足",
  MA888_ON_LINE_NEUTRAL: "贴线中性",
  MA888_ABOVE_NORMAL: "线上常态",
  MA888_DISABLED: "关闭 MA888",
  major_order: "订单与中标",
  earnings_surprise: "业绩变化",
  price_hike: "产品涨价",
  capacity_ramp: "产能放量",
  other: "其他变化",
  SUPPLY_CHAIN_REF: "供应链旁证",
  BACKGROUND: "背景资料",
  RUMOR_ONLY: "传闻",
  BUDGET: "预算限制",
  INVALID: "校验失败",
  ERROR: "处理失败",
  FAILED: "处理失败",
  TIMEOUT: "超时",
  OK: "已完成",
  DONE: "已处理",
  CURSOR_STUCK: "分页游标停滞",
  MENTION: "仅提及",
  NORMAL: "常规",
  OFFENSE: "进攻",
  DEFENSE: "防守",
  NEUTRAL: "中性",
  PICK: "精选",
  EDGE: "备选",
  BLOCKED: "拦截",
  WAITING: "待结算",
  OPEN: "已成交",
  MISSED_OPEN: "错过开盘",
  SUSPENDED: "停牌",
  STALE: "估值待更新",
  DELISTED: "退市",
  MISSING: "行情缺口",
  PATH_UNKNOWN: "盘中顺序待核",
  OBSERVED: "已观察",
  LIMIT_UP: "涨停",
  LIMIT_DOWN: "跌停",
  VALUED: "已有估值",
  zsxq: "知识星球",
  inbox: "本地收件箱",
  attachment: "附件",
  announcement: "公告",
  base: "基础分",
  final: "初筛分",
  total: "总分",
  score: "分数",
  source: "来源",
  credibility: "可信度",
  source_weight: "信源权重",
  penalties: "扣分",
  bonuses: "加分",
  field: "字段",
  reason: "原因",
  value: "值",
  evidence: "证据",
  context: "适用情境",
  effective_from: "生效日",
  lesson: "复盘结论",
  rule: "条文",
  action: "操作",
  status: "状态",
  version: "版本",
  baseline: "基线",
  layer: "层级",
  rationale: "依据",
  invalidation: "失效条件",
  date: "日期",
  APPROVE: "批准",
  ROLLBACK: "回滚",
  GENERATE: "生成",
  TEMPLATE: "初始模板",
  atr_stop: "ATR 止损",
  structural_stop: "结构止损",
};

export function display(value: string) {
  return value.replace(
    /\b[A-Za-z][A-Za-z0-9_]*\b/g,
    (part) => labels[part] ?? part
  );
}

export type Names = Record<string, string>;
export function stock(ticker: string, name?: string | null) {
  return name ? name + " " + ticker : ticker;
}

export function Metric({
  label,
  value,
  detail,
  tone,
}: {
  label: string;
  value: ReactNode;
  detail?: ReactNode;
  tone?: string;
}) {
  return (
    <article className={"metric " + (tone ?? "")}>
      <div className="eyebrow">{label}</div>
      <div className="metric-value">{value}</div>
      {detail && <div className="metric-detail">{detail}</div>}
    </article>
  );
}

export function Structured({ value }: { value: unknown }) {
  if (value == null || value === "") return <>—</>;
  if (Array.isArray(value))
    return value.length ? (
      <ul className="detail-list">
        {value.map((item, i) => (
          <li key={i}>
            <Structured value={item} />
          </li>
        ))}
      </ul>
    ) : (
      <>—</>
    );
  if (typeof value === "object")
    return (
      <dl className="key-values">
        {Object.entries(value).map(([key, item]) => (
          <div key={key}>
            <dt>{display(key)}</dt>
            <dd>
              <Structured value={item} />
            </dd>
          </div>
        ))}
      </dl>
    );
  if (typeof value === "boolean") return <>{value ? "是" : "否"}</>;
  return <>{display(String(value))}</>;
}

export function Raw({ value }: { value: unknown }) {
  const [expanded, set] = useState(false);
  return (
    <details onToggle={(e) => set(e.currentTarget.open)}>
      <summary>开发核对 · 原始 JSON</summary>
      {expanded && <pre>{JSON.stringify(value, null, 2)}</pre>}
    </details>
  );
}
