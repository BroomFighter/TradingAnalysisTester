import React, { useEffect, useState } from "react";
import { api, dubaiTime, Json, money } from "../api";
import { Badge, Card, ErrorBox, Loading, Term } from "../Bits";
import SignalCard from "../SignalCard";

export default function Today({ go }: { go: (p: string, s?: string) => void }) {
  const [data, setData] = useState<Json | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () =>
    api
      .get<Json>("/api/today")
      .then(setData)
      .catch((e) => setError(String(e)));

  useEffect(() => {
    load();
    const t = setInterval(load, 15000);
    return () => clearInterval(t);
  }, []);

  if (error && !data) return <ErrorBox error={error} />;
  if (!data) return <Loading />;

  const status = data.status || "WAIT";
  const tone = status === "TRADE ALLOWED" ? "ok" : status === "STOP FOR TODAY" ? "bad" : "warn";
  const news = data.next_big_news;

  return (
    <div className="grid">
      <section className={`today-hero today-${tone}`}>
        <div className="today-status">{status}</div>
        <p className="today-reason">{data.reason}</p>
        <div className="today-numbers">
          <div>
            <span className="today-k">Money you can still lose today</span>
            <strong>{money(data.can_lose_today)}</strong>
            <small>This is the space left before your safety floor stops you for the day.</small>
          </div>
          <div>
            <span className="today-k">Your next step</span>
            <strong>{data.next_step}</strong>
            <small>Do only this step. The app never places an order.</small>
          </div>
        </div>
      </section>

      <div className="two-col">
        <Card title="Signals right now (up to 3)">
          {data.signals?.length ? (
            <div className="signal-list">
              {data.signals.slice(0, 3).map((s: Json) => (
                <SignalCard key={`${s.symbol}-${s.strategy}-${s.candle_time}`} signal={s} />
              ))}
            </div>
          ) : (
            <>
              <p className="muted">
                No signal is open right now. No trade is a normal result. Most hours have no setup
                that passes every rule.
              </p>
              <button className="btn ghost" onClick={() => go("signals")}>
                Open Signals
              </button>
            </>
          )}
        </Card>

        <div className="stack">
          <Card title="Next big news">
            {news ? (
              <div>
                <p>
                  <b>{news.time_dubai || dubaiTime(news.time)}</b> — {news.title}{" "}
                  <span className="muted">({news.country})</span>
                </p>
                <p className="hint">
                  New entries are blocked near high-impact news. Check the Calendar for the full
                  list.
                </p>
                <Term tip="High-impact news can move price very fast. PropDesk blocks new trades for a short window around it.">
                  Why this matters
                </Term>
              </div>
            ) : (
              <p className="muted">No high-impact event in the next 3 days, or the calendar is not available.</p>
            )}
          </Card>

          <Card title="Short checklist">
            <ul className="checks">
              {(data.checklist || []).map((c: Json, i: number) => (
                <li key={i} className={c.passes ? "pass" : "fail"}>
                  {c.passes ? "✔" : "✖"} {c.name}
                </li>
              ))}
            </ul>
            <p className="hint">
              Every signal must pass the <Term>Gate</Term> and the risk rules before it says{" "}
              <Badge text="ACTIONABLE" />. If any check fails, the answer is WAIT or STOP.
            </p>
          </Card>
        </div>
      </div>

      <Card title="Strategy D challenge simulator (estimate)">
        <p className="hint">{data.d_challenge?.note}</p>
        {(data.d_challenge?.rows || []).length ? (
          <ul className="checks">
            {(data.d_challenge.rows || []).map((r: Json) => (
              <li key={r.symbol}>{r.plain}</li>
            ))}
          </ul>
        ) : (
          <p className="muted">
            No strategy D challenge estimate is saved yet. Run the default ALL gate backtest
            on a symbol (or Re-run stale gates on Validation) to build it.
          </p>
        )}
      </Card>

      <Card title="What happened today">
        <ul className="feed">
          {(data.feed || []).map((item: Json, i: number) => (
            <li key={i}>
              <span className="muted small">{item.time} Dubai</span> {item.text}
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
