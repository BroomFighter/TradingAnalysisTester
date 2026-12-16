import React, { useEffect, useRef, useState } from "react";
import { api, Json } from "./api";

export default function TradingViewChart({ symbol, height = 420 }: { symbol: string; height?: number }) {
  const holder = useRef<HTMLDivElement | null>(null);
  const [tvSymbol, setTvSymbol] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    api
      .get<Json>(`/api/tradingview/${symbol}`)
      .then((d) => alive && setTvSymbol(d.symbol))
      .catch((e) => alive && setError(String(e)));
    return () => {
      alive = false;
    };
  }, [symbol]);

  useEffect(() => {
    if (!tvSymbol || !holder.current) return;
    const el = holder.current;
    el.innerHTML = "";
    const config = {
      autosize: true,
      symbol: tvSymbol,
      interval: "60",
      timezone: "Etc/UTC",
      theme: "dark",
      style: "1",
      locale: "en",
      enable_publishing: false,
      allow_symbol_change: true,
      calendar: false,
      hide_side_toolbar: false,
      details: true,
      hotlist: false,
      show_popup_button: true,
      popup_width: "1000",
      popup_height: "650",
      no_referral_id: true,
    };
    const script = document.createElement("script");
    script.type = "text/javascript";
    script.src = "https://s3.tradingview.com/external-embedding/embed-widget-advanced-chart.js";
    script.async = true;
    script.textContent = JSON.stringify(config);
    el.appendChild(script);
    return () => {
      el.innerHTML = "";
    };
  }, [tvSymbol]);

  if (error) return <div className="error-box">{error}</div>;
  if (!tvSymbol) return <div className="loading">Loading live chart…</div>;
  return (
    <div className="tv-chart-wrap" style={{ height }}>
      <div className="tradingview-widget-container" style={{ height: "100%", width: "100%" }}>
        <div
          className="tradingview-widget-container__widget"
          ref={holder}
          style={{ height: "100%", width: "100%" }}
        />
      </div>
      <p className="hint">
        Real-time chart from TradingView for {tvSymbol}. PropDesk does not connect to your account and
        never sends an order.
      </p>
    </div>
  );
}
