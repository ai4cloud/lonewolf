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
