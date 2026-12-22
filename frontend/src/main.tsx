import { createRoot } from "react-dom/client";
import {
  CandlestickSeries,
  LineSeries,
  HistogramSeries,
  createChart,
  createSeriesMarkers,
} from "lightweight-charts";
import { layers, Draw } from "./Chart";
import { App } from "./App";
import "./desk.css";

const draw: Draw = (el, series) => {
  const chart = createChart(el, {
    autoSize: true,
    timeScale: { lockVisibleTimeRangeOnResize: true },
    localization: { locale: "zh-CN", dateFormat: "yyyy-MM-dd" },
    layout: { attributionLogo: false },
    grid: { vertLines: { visible: false }, horzLines: { color: "#edf0ee" } },
  });
  const candles = chart.addSeries(CandlestickSeries, {
    upColor: "#c44836",
    downColor: "#008066",
    borderVisible: false,
    wickUpColor: "#c44836",
    wickDownColor: "#008066",
  });
  candles.setData(series.points);
  const { lines, markers, stops, volume } = layers(series);
  const volumeBars = chart.addSeries(
    HistogramSeries,
    {
      priceFormat: { type: "volume" },
      lastValueVisible: false,
      priceLineVisible: false,
    },
    1
  );
  volumeBars.setData(volume);
  const [pricePane, volumePane] = chart.panes();
  volumePane.setHeight(Math.max(68, Math.floor(el.clientHeight * 0.25)));
  pricePane.setHeight(Math.max(180, Math.floor(el.clientHeight * 0.72)));
  for (const { data, ...options } of lines)
    chart
      .addSeries(LineSeries, {
        ...options,
        lineWidth: 1,
        lastValueVisible: false,
        priceLineVisible: false,
      })
      .setData(data);
  for (const stop of stops) candles.createPriceLine(stop);
  createSeriesMarkers(candles, markers);
  const n = series.points.length;
  const signal = series.points.findIndex((p) => p.time === markers[0]?.time);
  const fit = () => {
    volumePane.setHeight(Math.max(68, Math.floor(el.clientHeight * 0.25)));
    const compact = el.clientWidth < 600;
    chart.timeScale().setVisibleLogicalRange({
      from: Math.max(0, (signal < 0 ? n : signal) - (compact ? 38 : 110)),
      to: signal < 0 ? n + 5 : signal + (compact ? 7 : 24),
    });
  };
  fit();
  const screen = window.matchMedia("(max-width: 680px)");
  screen.addEventListener("change", fit);
  return () => {
    screen.removeEventListener("change", fit);
    chart.remove();
  };
};
createRoot(document.getElementById("root")!).render(<App draw={draw} />);
