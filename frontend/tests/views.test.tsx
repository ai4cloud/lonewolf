import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { beforeEach, afterEach, expect, test, vi } from "vitest";
import { App } from "../src/App";
import { layers } from "../src/Chart";
import "../src/desk.css";

let root: Root;
let host: HTMLDivElement;
const draw = vi.fn(() => () => {});
const points = [
  {
    time: "2026-12-18",
    open: 99,
    close: 100,
    high: 101,
    low: 98,
    ma20: 99,
    ma888: 100,
    upper: 100 / 0.95,
    lower: 95,
  },
];
const series = {
  points,
  signals: [
    {
      day: points[0].time,
      state: "MA888_APPROACHING",
      atr_stop: 96,
      structural_stop: 95,
    },
  ],
};
const run = {
  run_date: "2026-12-18",
  session_type: "close",
  report_version: 1,
  rules_version: "2.1.1",
  run_id: "r",
};
const arm = {
  pool: "BLOCKED",
  execution: "SUSPENDED",
  state: "MA888_SHALLOW_BREAK",
  reasons: ["排雷"],
  windows: [],
};
const script = "<script>alert(1)</script>";
const sources: Record<string, unknown> = {
  runs: [run],
  "runs/r": {
    brief: "收盘\n① 反证\n② 今日精选\n50/0（无跌停）\n③ 技术拦截\n④ 待核",
    events: [
      {
        event_id: "ev",
        tickers: ["000001"],
        fact_summary: "模拟事件",
        evidence_refs: [{ anchor: "第3页", text: script }],
      },
    ],
    gaps: ["缺页"],
    decisions: [],
  },
  "runs/r/chart/000001": series,
  portfolio: {
    positions: [
      { ticker: "000001", quantity: 100, cost: "1200", average: "12" },
    ],
    trades: [],
  },
  "runs/r/health": {
    items: [
      {
        ticker: "000001",
        alerts: ["NEGATIVE_UPDATE"],
        negative: [{ text: "订单撤销" }],
        stops: {},
      },
    ],
  },
  "runs/r/ledger": {
    totals: {},
    snapshot: { rules_version: "2.1.1" },
    pairs: [
      { ticker: "000001", event_id: "ev", group: "反事实", A: arm, B: arm },
    ],
  },
  stats: {
    "2026-12-18": {
      seconds: 30,
      inputs: 3,
      useful: 2,
      noise: 1,
      missed: 0,
      useful_rate: 2 / 3,
    },
  },
  feedback: {},
};
const request = vi.fn(async (url: string, options: RequestInit) => {
  const key = url.slice(5);
  if (!(key in sources) || !options) throw Error();
  return { ok: true, json: async () => sources[key] };
});
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("fetch", request);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.restoreAllMocks();
  request.mockClear();
});
async function show() {
  await act(async () => root.render(<App draw={draw} />));
}
async function click(label: string) {
  const btn = [...host.querySelectorAll("button")].find((b) =>
    b.textContent?.includes(label)
  )!;
  await act(async () => btn.click());
}
test("作战室原文只作为文本，三键同批提交", async () => {
  await show();
  expect(host.textContent).toContain("无跌停");
  expect(host.textContent).toContain("缺页");
  const dialog = host.querySelector("dialog")!;
  dialog.showModal = vi.fn();
  await click("原文");
  expect(dialog.textContent).toContain(script);
  expect(dialog.querySelector("script")).toBeNull();
  vi.spyOn(window, "prompt").mockReturnValue("遗漏材料");
  for (const label of ["有用", "噪音", "漏报补录"]) await click(label);
  const votes = request.mock.calls
    .filter(([url]) => url === "/api/feedback")
    .map(([, o]) => JSON.parse(String(o.body)));
  expect(votes.map((v) => v.action)).toEqual(["useful", "noise", "missed"]);
  expect(votes[2]).toMatchObject({
    event_id: "ev",
    run_id: "r",
    detail: "遗漏材料",
    seconds: expect.any(Number),
  });
});
test("前复权图表入参、非对称带、双止损及状态", async () => {
  await show();
  await click("K 线");
  expect(draw).toHaveBeenCalledWith(expect.any(HTMLElement), series);
  const config = layers(series);
  expect(config.lines.map((l) => l.data[0].value)).toEqual([
    99,
    100,
    95,
    100 / 0.95,
  ]);
  expect(config.stops.map((s) => s.price)).toEqual([96, 95]);
  expect(config.markers[0].text).toBe("上方逼近");
  expect(host.textContent).toContain("结构止损 95");
});
test("持仓流水与独立反证", async () => {
  await show();
  await click("持仓与体检");
  expect(host.textContent).toContain("1200");
  await click("生成或回看");
  expect(host.textContent).toContain("订单撤销");
});
test("反事实池与双轨", async () => {
  await show();
  await click("A/B 账本");
  await click("BLOCKED");
  for (const key of [
    "A 组",
    "B 组",
    "signal_close",
    "next_open",
    "T+20",
    "SUSPENDED",
    "冻结输入",
  ])
    expect(host.textContent).toContain(key);
});
test("阅读效率", async () => {
  await show();
  await click("阅读效率");
  expect(host.textContent).toContain("30 秒");
  expect(host.textContent).toContain("66.667%");
});
test("错误重试后空批次", async () => {
  request.mockRejectedValueOnce(Error());
  await show();
  expect(host.textContent).toContain("读取失败");
  request.mockResolvedValueOnce({ ok: true, json: async () => [] });
  await click("重试");
  expect(host.textContent).toContain("暂无批次");
});

test("请求未返回时显示加载状态", async () => {
  request.mockImplementationOnce(() => new Promise(() => {}));
  await show();
  expect(host.textContent).toContain("正在读取本地记录");
});

const buy = {
  id: 1,
  day: "2026-12-18",
  ticker: "000002",
  action: "BUY",
  price: "10",
  fee: "1",
  quantity: 100,
  event_id: null,
};
function answer(body: unknown) {
  return { ok: true, json: async () => body };
}
async function submitForm(index: number) {
  const form = host.querySelectorAll("form")[index];
  if (index === 0) {
    form.querySelector<HTMLInputElement>('[name="day"]')!.value = buy.day;
    form.querySelector<HTMLInputElement>('[name="ticker"]')!.value = buy.ticker;
    form.querySelector<HTMLInputElement>('[name="price"]')!.value = buy.price;
    form.querySelector<HTMLInputElement>('[name="event_id"]')!.value =
      "a".repeat(32);
  } else form.querySelector("textarea")!.value = JSON.stringify([buy]);
  await act(async () => {
    form.dispatchEvent(
      new Event("submit", { bubbles: true, cancelable: true })
    );
  });
}

test.each(["新增", "编辑", "删除", "导入"])(
  "%s成功清空旧报告，允许同批重查",
  async (mode) => {
    await show();
    request.mockResolvedValueOnce(answer({ positions: [], trades: [buy] }));
    await click("持仓与体检");
    await click("生成或回看");
    expect(host.textContent).toContain("订单撤销");
    request.mockResolvedValueOnce(answer({}));
    if (mode === "删除") {
      vi.spyOn(window, "confirm").mockReturnValue(true);
      await click("删除");
    } else {
      if (mode === "编辑") await click("编辑");
      await submitForm(mode === "导入" ? 1 : 0);
    }
    expect(host.textContent).toContain("流水已保存");
    expect(host.textContent).not.toContain("订单撤销");
    expect(host.textContent).toContain("重新体检");
    request.mockResolvedValueOnce(
      answer({
        items:
          mode === "删除"
            ? []
            : [
                {
                  ticker: "000002",
                  age: 0,
                  alerts: [
                    "NEGATIVE_UPDATE",
                    "atr_stop",
                    "structural_stop",
                    "*ST",
                    "停牌或退市",
                    "解禁超限",
                  ],
                  negative: [{ text: "订单取消" }],
                  stops: {},
                },
              ],
      })
    );
    await click("生成或回看");
    if (mode === "删除") expect(host.textContent).toContain("本批无未平仓记录");
    else
      for (const text of [
        "000002",
        "持有 0 交易日",
        "订单取消",
        "ATR 止损触发",
        "结构止损触发",
        "*ST",
        "停牌",
        "解禁超限",
      ])
        expect(host.textContent).toContain(text);
  }
);

test("未覆盖日历时显示待核交易日", async () => {
  await show();
  await click("持仓与体检");
  request.mockResolvedValueOnce(
    answer({
      items: [
        {
          ticker: "000001",
          age: null,
          alerts: ["行情待核"],
          negative: [],
          stops: {},
        },
      ],
    })
  );
  await click("生成或回看");
  expect(host.textContent).toContain("持有 待核 交易日");
});

test("保存期间先发的体检迟到时不回填旧报告", async () => {
  await show();
  await click("持仓与体检");
  let resolve!: (r: ReturnType<typeof answer>) => void;
  request.mockImplementationOnce(
    () =>
      new Promise((done) => {
        resolve = done;
      })
  );
  await click("生成或回看");
  request.mockResolvedValueOnce(answer({}));
  await submitForm(0);
  expect(host.textContent).toContain("流水已保存");
  await act(async () => resolve(answer(sources["runs/r/health"])));
  expect(host.textContent).not.toContain("订单撤销");
  expect(host.textContent).toContain("流水已保存");
});

test("合成进化面板按显式操作审批回滚，差异仅作文本", async () => {
  const window = { n: 15, win_rate: 0.6, excess: 0.01, wilson95: [0.32, 0.84] };
  const arm = { picks: 1, net_excess: 0.01 };
  sources.evolution = {
    version: "2.1.2",
    sources: {
      "合成::甲": {
        total_topics: 33,
        verification_rate: 0.5,
        t10: window,
        t20: window,
        immature: 0,
        duplicates: 18,
        cross_cluster: 1,
        gap: 0,
      },
    },
    ab: {
      A: arm,
      B: arm,
      fill_rate: 1,
      paired: 1,
      round_trip_bps: 10,
      delta: 0,
      mae_bins: [1, 2, 3],
      missed: [],
    },
    l3: { days: 10, n: 30, gap: 0, immature: 2 },
    audit: [],
    playbook: [],
    pending: [
      {
        proposal_id: "synthetic",
        rules_version: "2.1.2",
        layer: "L1",
        affected: ["000011"],
        yaml_diff: script,
        evidence: { n: 15 },
      },
    ],
    history: [
      { action: "TEMPLATE", version: "2.1.1" },
      { action: "L1", version: "2.1.2" },
    ],
  };
  for (const action of ["generate", "approve", "rollback"])
    sources["evolution/" + action] = {};
  await show();
  await click("进化诊断");
  expect(host.querySelector("script")).toBeNull();
  expect(host.textContent).toContain("Wilson 95%");
  expect(host.textContent).toContain(script);
  expect(request.mock.calls.every(([, o]) => o.method === "GET")).toBe(true);
  for (const label of ["生成 L1", "提炼 L2", "运行 L3", "人工批准", "回滚到"])
    await click(label);
  expect(
    request.mock.calls
      .filter(([, o]) => o.method === "POST")
      .map(([url, o]) => [url, JSON.parse(String(o.body))])
  ).toEqual([
    ["/api/evolution/generate", { layer: "L1", source: "合成::甲" }],
    ["/api/evolution/generate", { layer: "L2" }],
    ["/api/evolution/generate", { layer: "L3" }],
    ["/api/evolution/approve", { proposal_id: "synthetic" }],
    ["/api/evolution/rollback", { version: "2.1.1", baseline: "2.1.2" }],
  ]);
});
