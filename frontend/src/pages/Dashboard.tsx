import React, { useEffect, useState } from "react";
import { api, fmt, Json, money, pct, price } from "../api";
import { Badge, Card, Dot, ErrorBox, Loading, Meter, Stat } from "../Bits";
import SignalCard from "../SignalCard";

export default function Dashboard({ go }: { go: (p: string, s?: string) => void }) {
  const [data, setData] = useState<Json | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<Json>("/api/dashboard")
        .then((d) => alive && setData(d))
        .catch((e) => alive && setError(String(e)));
    load();
    const t = setInterval(load, 15000);
    const onLive = (event: Event) => {
      const msg = (event as CustomEvent).detail;
      if (msg?.type !== "heartbeat" || !msg.quotes) return;
      setData((current: Json | null) => {
        if (!current) return current;
        const symbols = { ...(current.symbols || {}) };
        for (const [sym, quote] of Object.entries(msg.quotes as Record<string, any>)) {
          if (symbols[sym] && quote?.last) {
            symbols[sym] = { ...symbols[sym], last: quote.last, quote };
          }
        }
        return { ...current, symbols };
      });
    };
    window.addEventListener("propdesk:ws", onLive);
    return () => {
      alive = false;
      clearInterval(t);
      window.removeEventListener("propdesk:ws", onLive);
    };
  }, []);

  if (error) return <ErrorBox error={error} />;
  if (!data) return <Loading />;
  const risk = data.risk || {};
  const account = risk.account || {};
  const floors = risk.floors || {};
  const symbols = Object.values(data.symbols || {}) as Json[];
  const configured = symbols.filter((s) => s.health?.status === "LIVE").length;
  const briefing = data.briefing;

  return (
    <div className="grid">
      {risk.lockout && (
        <div className="lockout">
          <strong>LOCKOUT</strong> Equity is at or below the binding floor. Do not trade. Review the risk
          cockpit.
        </div>
      )}

      <div className="stats-row">
        <Stat label="Equity (paper)" value={money(account.equity)} sub={`balance ${money(account.balance)}`} />
        <Stat label="Binding floor" value={money(floors.binding_floor)} sub={`daily ${money(floors.daily_floor)}`} tone="warn" />
        <Stat label="Headroom" value={money(risk.headroom)} sub="equity minus floor" tone={risk.headroom > 0 ? "ok" : "bad"} />
        <Stat label="Today's trades" value={`${account.trades_today} / ${risk.limits?.trades_per_day ?? 5}`} sub={`loss streak ${account.loss_streak}`} />
        <Stat label="Target progress" value={`${risk.target?.progress_pct ?? 0}%`} sub={`target ${risk.target?.target_pct ?? "—"}%`} />
        <Stat label="Symbols live" value={`${configured} / ${symbols.length}`} sub={`${data.signals?.length ?? 0} signal cards`} />
      </div>

      <div className="two-col">
        <Card title="Start here" right={<span className="hint">Your quick path to a funded account</span>}>
          <div className="step-list">
            {(data.onboarding?.steps || []).map((step: Json) => (
              <button key={step.key} className={`step ${step.done ? "done" : ""}`}
                      onClick={() => go(step.link)}>
                <span className="step-mark">{step.done ? "✔" : step.key === "data" ? "1" : "•"}</span>
                <span>
                  <b>{step.title}</b>
                  <small>{step.detail}</small>
                </span>
                <span className="step-go">→</span>
              </button>
            ))}
          </div>
          <p className="hint">
            You are paper trading on TradingView first. PropDesk plans and checks the trade; it never
            sends an order.
          </p>
        </Card>

        <Card title="TradingView paper workflow">
          <ol className="workflow">
            {(data.execution?.workflow || []).map((w: Json) => (
              <li key={w.step}>
                <b>{w.title}</b>
                <span>{w.detail}</span>
              </li>
            ))}
          </ol>
          <div className="inline gap">
            <button className="btn" onClick={() => go("signals")}>Go to signals</button>
            <button className="btn ghost" onClick={() => go("settings")}>Execution settings</button>
          </div>
        </Card>
      </div>

      <Card
        title="Signals right now"
        right={
          <button className="linkish" onClick={() => go("signals")}>
            See all →
          </button>
        }
      >
        {data.signals?.length ? (
          <div className="signal-list">
            {data.signals.slice(0, 3).map((s: Json) => (
              <SignalCard key={`${s.symbol}-${s.strategy}-${s.candle_time}`} signal={s} />
            ))}
          </div>
        ) : (
          <>
            <p className="muted">
              NO TRADE on every symbol. No setup passed the rules on the last closed candle. That is a
              normal result. Open the Scanner to see the reason for each symbol.
            </p>
            <button className="btn ghost" onClick={() => go("scanner")}>Open Scanner</button>
          </>
        )}
      </Card>

      <div className="two-col">
        <Card title="Data health">
          <div className="health-grid">
            {symbols.map((s) => (
              <button key={s.symbol} className="health-item" onClick={() => go("analysis", s.symbol)}>
                <span>
                  <Dot status={s.health?.status} /> <b>{s.symbol}</b>
                </span>
                <span className="muted">{price(s.last)}</span>
                <span className={s.change_pct_h1 >= 0 ? "pos" : "neg"}>
                  {pct(s.change_pct_h1)}
                </span>
                <Badge text={s.health?.status || "UNKNOWN"} />
              </button>
            ))}
          </div>
        </Card>

        <div className="stack">
          <Card title="Risk cockpit" right={<button className="linkish" onClick={() => go("risk")}>Open →</button>}>
            <Meter
              label="Headroom to binding floor"
              value={Math.max(0, risk.headroom)}
              max={Math.max(1, floors.daily_loss_amount)}
              tone={risk.headroom > 0 ? "ok" : "bad"}
            />
            <div className="facts">
              <span>Reset in</span>
              <b>{Math.floor((risk.seconds_to_reset || 0) / 60)} minutes</b>
              <span>Consistency</span>
              <b>{risk.consistency?.detail}</b>
            </div>
          </Card>

          <Card title="Next high-impact events">
            {data.events?.length ? (
              <ul className="events">
                {data.events.slice(0, 5).map((e: Json, i: number) => (
                  <li key={i}>
                    <b>{e.time_dubai}</b> {e.title} <span className="muted">({e.country})</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted">
                No high-impact events in the next 24 hours, or the calendar is unavailable.
              </p>
            )}
          </Card>
        </div>
      </div>

      <div className="two-col">
        <Card title="Morning briefing (08:00 Dubai)">
          {briefing ? (
            <div>
              <p className="muted">{briefing.dubai_time}</p>
              <p>{briefing.note}</p>
              <ul className="bullets">
                {(briefing.markets || [])
                  .filter((m: Json) => m.signals.length)
                  .slice(0, 6)
                  .map((m: Json) => (
                    <li key={m.symbol}>
                      <b>{m.symbol}</b>: {m.state}, {m.signals.length} signal(s)
                    </li>
                  ))}
              </ul>
            </div>
          ) : (
            <p className="muted">The briefing is built at 08:00 Dubai time. It is not ready yet.</p>
          )}
        </Card>

        <Card title="Readiness for a challenge" right={<button className="linkish" onClick={() => go("journal")}>Journal →</button>}>
          <ul className="checks">
            {data.paper?.readiness?.checks?.map((c: Json, i: number) => (
              <li key={i} className={c.passes ? "pass" : "fail"}>
                {c.passes ? "✔" : "✖"} {c.name}: {String(c.value)} (target {String(c.target)})
              </li>
            ))}
          </ul>
          <p className="hint">{data.paper?.readiness?.note}</p>
        </Card>
      </div>
    </div>
  );
}
