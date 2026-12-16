import React, { useEffect, useRef, useState } from "react";
import { api, dubaiTime, Json } from "../api";
import { Card, ErrorBox, Loading } from "../Bits";
import SignalCard from "../SignalCard";

export default function Signals({
  go,
  notify,
}: {
  go: (p: string, s?: string) => void;
  notify: (m: string) => void;
}) {
  const [data, setData] = useState<Json | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<"open" | "history">("open");
  const seen = useRef<Set<string>>(new Set());
  const firstLoad = useRef(true);

  const load = () =>
    api
      .get<Json>("/api/signals?limit=100")
      .then(setData)
      .catch((e) => setError(String(e)));

  useEffect(() => {
    load();
    const t = setInterval(load, 20000);
    return () => clearInterval(t);
  }, []);

  useEffect(() => {
    const actionable = (data?.current || []).filter((s: Json) => s.status === "ACTIONABLE");
    const fresh = actionable.filter(
      (s: Json) => !seen.current.has(`${s.symbol}:${s.candle_time}:${s.strategy}`)
    );
    actionable.forEach((s: Json) => seen.current.add(`${s.symbol}:${s.candle_time}:${s.strategy}`));
    if (firstLoad.current) {
      firstLoad.current = false;
      return;
    }
    if (!fresh.length) return;

    // Browser + sound alert using the Web Audio API (one short beep).
    try {
      const Ctx = window.AudioContext || (window as any).webkitAudioContext;
      const ctx = new Ctx();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = 880;
      gain.gain.value = 0.05;
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.18);
    } catch {
      /* the browser may block audio without a click */
    }
    notify(`New actionable signal: ${fresh[0].symbol} ${fresh[0].direction}`);
    if ("Notification" in window && Notification.permission === "granted") {
      new Notification(`PropDesk: ${fresh[0].symbol} ${fresh[0].direction}`, {
        body: `${fresh[0].strategy_name} · entry ${fresh[0].entry} · stop ${fresh[0].stop}`,
      });
    } else if ("Notification" in window && Notification.permission === "default") {
      Notification.requestPermission().catch(() => undefined);
    }
  }, [data]);

  if (error) return <ErrorBox error={error} />;
  if (!data) return <Loading />;

  const current = data.current || [];
  const actionable = current.filter((s: Json) => s.status === "ACTIONABLE");
  const watch = current.filter((s: Json) => s.status === "WATCH ONLY");
  const blocked = current.filter((s: Json) => s.status === "BLOCKED");

  return (
    <div className="grid">
      <Card
        title="Signals"
        right={
          <div className="segmented">
            <button className={tab === "open" ? "active" : ""} onClick={() => setTab("open")}>
              Current ({current.length})
            </button>
            <button className={tab === "history" ? "active" : ""} onClick={() => setTab("history")}>
              History ({data.history?.length || 0})
            </button>
          </div>
        }
      >
        <p className="hint">
          ACTIONABLE only when the model beats break-even by 5 points, the out-of-sample backtest is
          VALIDATED, and every filter and risk check passes. Otherwise the signal is WATCH ONLY or
          BLOCKED.
        </p>
        <div className="stats-row small-stats">
          <div className="stat"><span className="stat-label">Actionable</span><span className="stat-value">{actionable.length}</span></div>
          <div className="stat"><span className="stat-label">Watch only</span><span className="stat-value">{watch.length}</span></div>
          <div className="stat"><span className="stat-label">Blocked</span><span className="stat-value">{blocked.length}</span></div>
        </div>

        {tab === "open" ? (
          current.length ? (
            <div className="signal-list">
              {current.map((s: Json) => (
                <SignalCard
                  key={`${s.symbol}-${s.strategy}-${s.candle_time}`}
                  signal={s}
                  notify={notify}
                  onPaper={load}
                />
              ))}
            </div>
          ) : (
            <p className="muted">
              NO TRADE across the watchlist. That is normal. The Scanner shows the reason for every
              symbol.
            </p>
          )
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Symbol</th>
                  <th>Direction</th>
                  <th>Strategy</th>
                  <th>Score</th>
                  <th>Status</th>
                  <th>Entry</th>
                  <th>Stop</th>
                </tr>
              </thead>
              <tbody>
                {(data.history || []).map((h: Json) => (
                  <tr key={h.id}>
                    <td>{dubaiTime(h.candle_time)}</td>
                    <td>
                      <button className="linkish" onClick={() => go("analysis", h.symbol)}>
                        {h.symbol}
                      </button>
                    </td>
                    <td>{h.direction}</td>
                    <td>{h.strategy}</td>
                    <td>{h.score}</td>
                    <td>{h.status}</td>
                    <td>{h.entry}</td>
                    <td>{h.stop}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
