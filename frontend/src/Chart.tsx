import React, { useEffect, useRef, useState } from "react";
import { createChart, IChartApi, LineStyle, UTCTimestamp } from "lightweight-charts";
import { api, Json } from "./api";

type Props = {
  symbol: string;
  signals?: Json[];
  height?: number;
};

type Overlays = {
  sma: boolean;
  boll: boolean;
  donchian: boolean;
  keltner: boolean;
};

const OSCILLATORS: Record<string, { label: string; series: Array<[string, string, string?]> }> = {
  none: { label: "None", series: [] },
  stoch: { label: "Stochastic 14,3", series: [["stoch_k", "#d6a53a"], ["stoch_d", "#5aa9e6"]] },
  willr: { label: "Williams %R 14", series: [["williams_r", "#b07cc6"]] },
  cci: { label: "CCI 20", series: [["cci", "#5aa9e6"]] },
  roc: { label: "Rate of change 12", series: [["roc", "#2fbf71"]] },
};

function toPoints(candles: Json[], values: number[] | undefined) {
  return (values || [])
    .map((v, i) => ({ v, t: candles[i]?.time as UTCTimestamp | undefined }))
    .filter((p) => p.v !== null && p.v !== undefined && p.t)
    .map((p) => ({ time: p.t as UTCTimestamp, value: p.v as number }));
}

function addLine(
  chart: IChartApi,
  candles: Json[],
  values: number[] | undefined,
  colour: string,
  width = 1,
  dashed = false
) {
  const points = toPoints(candles, values);
  if (!points.length) return;
  const line = chart.addLineSeries({
    color: colour,
    lineWidth: width as any,
    lineStyle: dashed ? LineStyle.Dashed : LineStyle.Solid,
    priceLineVisible: false,
    lastValueVisible: false,
  });
  line.setData(points);
}

export default function PriceChart({ symbol, signals = [], height = 420 }: Props) {
  const holder = useRef<HTMLDivElement | null>(null);
  const oscHolder = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const oscChartRef = useRef<IChartApi | null>(null);
  const [tf, setTf] = useState("H1");
  const [overlays, setOverlays] = useState<Overlays>({ sma: false, boll: false, donchian: false, keltner: false });
  const [osc, setOsc] = useState("none");
  const [oscNote, setOscNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const toggle = (key: keyof Overlays) => setOverlays((o) => ({ ...o, [key]: !o[key] }));

  useEffect(() => {
    let disposed = false;
    let resize: ResizeObserver | null = null;
    async function load() {
      setLoading(true);
      setError(null);
      setOscNote(null);
      try {
        const data = await api.get<Json>(`/api/candles/${symbol}/${tf}?limit=400`);
        if (disposed || !holder.current) return;
        const el = holder.current;
        el.innerHTML = "";
        const chart = createChart(el, {
          height,
          layout: {
            background: { color: "transparent" },
            textColor: "#9aa4b2",
            fontFamily: "Inter, system-ui, sans-serif",
          },
          grid: {
            vertLines: { color: "rgba(255,255,255,0.04)" },
            horzLines: { color: "rgba(255,255,255,0.04)" },
          },
          rightPriceScale: { borderColor: "rgba(255,255,255,0.1)" },
          timeScale: { borderColor: "rgba(255,255,255,0.1)", timeVisible: true },
          crosshair: { mode: 0 },
        });
        chartRef.current = chart;
        const candles = (data.candles || []).map((c: Json) => ({
          time: c.time as UTCTimestamp,
          open: c.open,
          high: c.high,
          low: c.low,
          close: c.close,
        }));
        if (!candles.length) {
          setError(data.note || "No candles stored for this timeframe yet.");
          setLoading(false);
          return;
        }
        const series = chart.addCandlestickSeries({
          upColor: "#2fbf71",
          downColor: "#e4574f",
          borderUpColor: "#2fbf71",
          borderDownColor: "#e4574f",
          wickUpColor: "#2fbf71",
          wickDownColor: "#e4574f",
        });
        series.setData(candles);
        addLine(chart, candles, data.ema20 || [], "#d6a53a");
        addLine(chart, candles, data.ema50 || [], "#5aa9e6");
        addLine(chart, candles, data.ema200 || [], "#b07cc6", 2);
        if (overlays.sma) {
          addLine(chart, candles, data.sma20 || [], "#e08e45");
          addLine(chart, candles, data.sma50 || [], "#4fa3a5");
        }
        if (overlays.boll) {
          addLine(chart, candles, data.bb_up || [], "#8c8c8c", 1, true);
          addLine(chart, candles, data.bb_mid || [], "#8c8c8c");
          addLine(chart, candles, data.bb_low || [], "#8c8c8c", 1, true);
        }
        if (overlays.donchian) {
          addLine(chart, candles, data.donchian_up || [], "#a58ad6", 1, true);
          addLine(chart, candles, data.donchian_low || [], "#a58ad6", 1, true);
        }
        if (overlays.keltner) {
          addLine(chart, candles, data.kc_up || [], "#7d8b99", 1, true);
          addLine(chart, candles, data.kc_mid || [], "#7d8b99");
          addLine(chart, candles, data.kc_low || [], "#7d8b99", 1, true);
        }

        const live = signals.filter((s) => s.symbol === symbol);
        live.forEach((s) => {
          const levels: Array<[number, string, string]> = [
            [s.entry, "Entry", "#e8e8e8"],
            [s.stop, "Stop", "#e4574f"],
          ];
          if (s.tp1) levels.push([s.tp1, "TP1", "#2fbf71"]);
          if (s.tp2) levels.push([s.tp2, "TP2", "#2fbf71"]);
          levels.forEach(([value, title, colour]) => {
            if (value === null || value === undefined) return;
            series.createPriceLine({
              price: value,
              color: colour,
              lineWidth: 1,
              lineStyle: title === "Entry" ? LineStyle.Solid : LineStyle.Dashed,
              axisLabelVisible: true,
              title: `${s.direction === "BUY" ? "▲" : "▼"} ${title}`,
            });
          });
        });
        chart.timeScale().fitContent();

        // Oscillator pane (a separate small chart, synced to the main time scale).
        if (osc !== "none" && oscHolder.current) {
          const oscEl = oscHolder.current;
          oscEl.innerHTML = "";
          const def = OSCILLATORS[osc];
          const first = toPoints(candles, data[def.series[0][0]]);
          if (!first.length) {
            setOscNote("No indicator values yet for this timeframe. It needs more closed candles.");
          } else {
            const oc = createChart(oscEl, {
              height: 140,
              layout: {
                background: { color: "transparent" },
                textColor: "#9aa4b2",
                fontFamily: "Inter, system-ui, sans-serif",
              },
              grid: {
                vertLines: { color: "rgba(255,255,255,0.04)" },
                horzLines: { color: "rgba(255,255,255,0.04)" },
              },
              rightPriceScale: { borderColor: "rgba(255,255,255,0.1)" },
              timeScale: { borderColor: "rgba(255,255,255,0.1)", timeVisible: true },
              crosshair: { mode: 0 },
            });
            oscChartRef.current = oc;
            def.series.forEach(([col, colour]) =>
              addLine(oc, candles, data[col] || [], colour, 1)
            );
            oc.timeScale().fitContent();
            chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
              if (range && oscChartRef.current) oscChartRef.current.timeScale().setVisibleLogicalRange(range);
            });
          }
        }

        resize = new ResizeObserver(() => {
          if (holder.current) chart.applyOptions({ width: holder.current.clientWidth });
          if (oscHolder.current && oscChartRef.current) {
            oscChartRef.current.applyOptions({ width: oscHolder.current.clientWidth });
          }
        });
        resize.observe(el);
        setLoading(false);
      } catch (err) {
        setError(String(err));
        setLoading(false);
      }
    }
    load();
    return () => {
      disposed = true;
      resize?.disconnect();
      chartRef.current?.remove();
      chartRef.current = null;
      oscChartRef.current?.remove();
      oscChartRef.current = null;
    };
  }, [symbol, tf, height, signals, overlays, osc]);

  return (
    <div className="chart-wrap">
      <div className="chart-toolbar">
        <span className="chart-symbol">{symbol}</span>
        <div className="segmented">
          {["M5", "M15", "H1", "H4", "D1"].map((t) => (
            <button key={t} className={t === tf ? "active" : ""} onClick={() => setTf(t)}>
              {t}
            </button>
          ))}
        </div>
        <span className="legend">
          <i className="swatch" style={{ background: "#d6a53a" }} /> EMA20
          <i className="swatch" style={{ background: "#5aa9e6" }} /> EMA50
          <i className="swatch" style={{ background: "#b07cc6" }} /> EMA200
        </span>
      </div>
      <div className="chart-toolbar">
        <span className="legend">Overlays:</span>
        {(
          [
            ["sma", "SMA 20/50"],
            ["boll", "Bollinger 20,2"],
            ["donchian", "Donchian 20"],
            ["keltner", "Keltner 20,2"],
          ] as Array<[keyof Overlays, string]>
        ).map(([key, label]) => (
          <label key={key} className="toggle">
            <input type="checkbox" checked={overlays[key]} onChange={() => toggle(key)} /> {label}
          </label>
        ))}
        <label className="toggle">
          Oscillator
          <select value={osc} onChange={(e) => setOsc(e.target.value)}>
            {Object.entries(OSCILLATORS).map(([key, def]) => (
              <option key={key} value={key}>{def.label}</option>
            ))}
          </select>
        </label>
      </div>
      {loading && <div className="loading">Loading candles…</div>}
      {error && <div className="error-box">{error}</div>}
      <div ref={holder} className="chart" style={{ height }} />
      {osc !== "none" && (
        <>
          <div ref={oscHolder} className="chart osc-chart" />
          {oscNote && <p className="hint">{oscNote}</p>}
        </>
      )}
      <p className="hint">
        Entry, stop and target lines come from the latest signals. Closed candles only. Overlays and
        oscillators (Stochastic, Williams %R, CCI, rate of change) are chart tools only; no strategy
        uses them and they do not change any signal.
      </p>
    </div>
  );
}
