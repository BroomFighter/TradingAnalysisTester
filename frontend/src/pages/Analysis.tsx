import React, { useEffect, useState } from "react";
import { api, fmt, Json, price } from "../api";
import { Badge, Card, ErrorBox, Loading } from "../Bits";
import PriceChart from "../Chart";
import TradingViewChart from "../TradingViewChart";

function PredictionPanel({ symbol }: { symbol: string }) {
  const [data, setData] = useState<Json | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const load = () =>
    api.get<Json>(`/api/predict/${symbol}`).then(setData).catch((e) => setNote(String(e)));

  useEffect(() => {
    load();
  }, [symbol]);

  async function train(kind: "direction" | "signal") {
    setBusy(true);
    setNote(null);
    try {
      const path = kind === "direction" ? `/api/predict/${symbol}/train` : `/api/predict/${symbol}/train-signal`;
      const out = await api.post<Json>(path, {});
      setNote(out.ok === false ? out.reason : `Trained. ${out.edge ? "Model has an edge." : "No edge: baseline wins."}`);
      await load();
    } catch (e) {
      setNote(String(e));
    } finally {
      setBusy(false);
    }
  }

  const p = data?.prediction;
  const rec = data?.track_record;
  const report = data?.report;

  return (
    <Card
      title="Prediction engine"
      right={
        <div className="toolbar">
          <button className="btn" onClick={() => train("direction")} disabled={busy}>
            {busy ? "Training…" : "Train direction model"}
          </button>
          <button className="btn ghost" onClick={() => train("signal")} disabled={busy}>
            Train signal model
          </button>
        </div>
      }
    >
      <p className="hint">
        A probability is shown only if the model beats the historical-frequency baseline out of sample.
        Otherwise the answer is NO EDGE. Walk-forward only, with purging and an embargo.
      </p>
      {note && <p className="hint">{note}</p>}
      {p?.edge ? (
        <div className="stats-row">
          <div className="stat"><span className="stat-label">1 ATR up in 4h</span><span className="stat-value">{Math.round(p.probability_up * 100)}%</span></div>
          <div className="stat"><span className="stat-label">1 ATR down in 4h</span><span className="stat-value">{Math.round(p.probability_down * 100)}%</span></div>
          <div className="stat"><span className="stat-label">Neither</span><span className="stat-value">{Math.round(p.probability_neither * 100)}%</span></div>
        </div>
      ) : (
        <p className="muted">{p?.note || "No trained direction model for this symbol yet."}</p>
      )}
      {report?.edge_note && <p className="hint">{report.edge_note}</p>}
      {report?.models && (
        <div className="facts">
          <span>Baseline Brier</span><b>{report.baseline?.brier}</b>
          {Object.entries(report.models).map(([k, m]: [string, any]) => (
            <React.Fragment key={k}>
              <span>{k} Brier</span><b>{m.brier}</b>
            </React.Fragment>
          ))}
          <span>Selected model</span><b>{report.selected || "none"}</b>
        </div>
      )}
      <h4>Live track record</h4>
      <p className="hint">
        {rec?.resolved ? `${rec.resolved} resolved, ${rec.pending} pending. ` : "The log starts empty. "}
        {rec?.note}
      </p>
      {rec?.buckets?.map((b: Json) => (
        <p key={b.said} className="hint">
          When it said {b.said}: happened {b.happened_pct}% of the time, over {b.cases} cases.
        </p>
      ))}
      {rec?.switched_off && <div className="notice bad">Switched to NO EDGE: the last 100 predictions scored worse than the baseline.</div>}
    </Card>
  );
}

export default function Analysis({
  symbol,
  setSymbol,
}: {
  symbol: string;
  setSymbol: (s: string) => void;
}) {
  const [data, setData] = useState<Json | null>(null);
  const [symbols, setSymbols] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .get<Json>("/api/watchlist")
      .then((d) => setSymbols(d.symbols.map((s: Json) => s.name)))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    let alive = true;
    setData(null);
    api
      .get<Json>(`/api/analysis/${symbol}`)
      .then((d) => alive && setData(d))
      .catch((e) => alive && setError(String(e)));
    return () => {
      alive = false;
    };
  }, [symbol]);

  return (
    <div className="grid">
      <Card
        title="Chart and analysis"
        right={
          <div className="toolbar">
            <select value={symbol} onChange={(e) => setSymbol(e.target.value)}>
              {symbols.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
            {data?.tradingview?.url && (
              <a className="btn small" href={data.tradingview.url} target="_blank" rel="noreferrer">
                Open in TradingView ↗
              </a>
            )}
          </div>
        }
      >
        <PriceChart symbol={symbol} signals={data?.signals || []} />
      </Card>

      <Card title="Live TradingView chart (real time)">
        <TradingViewChart symbol={symbol} height={480} />
      </Card>

      {error && <ErrorBox error={error} />}
      {!data && !error && <Loading />}
      {data && data.available && (
        <>
          <div className="stats-row">
            <div className="stat">
              <span className="stat-label">Market state</span>
              <span className="stat-value">
                <Badge text={data.state?.state} />
              </span>
              <span className="stat-sub">{data.state?.reason}</span>
            </div>
            {["D1", "H4", "H1"].map((tf) => (
              <div className="stat" key={tf}>
                <span className="stat-label">{tf} bias</span>
                <span className="stat-value">
                  <Badge
                    text={data.biases?.[tf]?.bias || "Unknown"}
                    tone={
                      data.biases?.[tf]?.bias === "Bullish"
                        ? "ok"
                        : data.biases?.[tf]?.bias === "Bearish"
                        ? "bad"
                        : "muted"
                    }
                  />
                </span>
                <span className="stat-sub">{data.biases?.[tf]?.reason}</span>
              </div>
            ))}
          </div>

          {data.state?.flags?.length > 0 && (
            <div className="notice">{data.state.flags.join(" · ")}</div>
          )}

          <div className="two-col">
            <Card title="Plain-English summary">
              <p>{data.summary}</p>
              <h4>What would invalidate this view</h4>
              <p className="muted">{data.invalidation}</p>
              <p className="hint">
                Built only from computed values. Last update {data.time_dubai} Dubai.
              </p>
            </Card>

            <Card title="Key levels">
              <table>
                <thead>
                  <tr>
                    <th>Level</th>
                    <th>Price</th>
                    <th>Distance (ATR)</th>
                    <th>Side</th>
                  </tr>
                </thead>
                <tbody>
                  {data.levels?.map((l: Json, i: number) => (
                    <tr key={i}>
                      <td>{l.name}</td>
                      <td>{price(l.price)}</td>
                      <td>{l.distance_atr ?? "—"}</td>
                      <td>{l.side}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          </div>

          <div className="two-col">
            <Card title="Support and resistance zones">
              {data.zones?.length ? (
                <table>
                  <thead>
                    <tr>
                      <th>Zone</th>
                      <th>Touches</th>
                      <th>Type</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.zones.map((z: Json, i: number) => (
                      <tr key={i}>
                        <td>
                          {price(z.low)} – {price(z.high)}
                        </td>
                        <td>{z.touches}</td>
                        <td>{z.mid >= data.last ? "resistance" : "support"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <p className="muted">No clustered swings yet.</p>
              )}
              <p className="hint">
                Swings need two candles on each side. A zone only exists after confirmation.
              </p>
            </Card>

            <Card title="Sessions, correlations and events">
              <h4>Session ranges today (UTC windows)</h4>
              <ul className="facts">
                {Object.entries(data.sessions || {}).map(([name, s]: [string, any]) => (
                  <li key={name}>
                    <span>{name}</span>
                    <b>{s.available ? `${price(s.low)} – ${price(s.high)}` : "not started"}</b>
                  </li>
                ))}
              </ul>
              <h4>30-day correlations</h4>
              {data.correlations?.length ? (
                <ul className="facts">
                  {data.correlations.map((c: Json) => (
                    <li key={c.with}>
                      <span>vs {c.with}</span>
                      <b>{fmt(c.correlation_30d, 2)}</b>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="muted">Not enough overlapping days yet.</p>
              )}
              <h4>Upcoming events</h4>
              {data.events?.length ? (
                <ul className="events">
                  {data.events.slice(0, 6).map((e: Json, i: number) => (
                    <li key={i}>
                      <b>{e.time_dubai}</b> {e.title} <Badge text={e.impact} tone="warn" />
                      <span className="muted"> forecast {e.forecast || "—"}</span>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="muted">No calendar events found for this symbol.</p>
              )}
            </Card>
          </div>

          <Card title="How to act on this analysis">
            <ol className="workflow compact">
              {(data.workflow || []).map((w: Json) => (
                <li key={w.step}>
                  <b>{w.title}</b>
                  <span>{w.detail}</span>
                </li>
              ))}
            </ol>
            <p className="hint">
              TradingView symbol: <code>{data.tradingview?.symbol}</code>. PropDesk does not connect
              to your TradingView account and never sends an order.
            </p>
          </Card>

          <PredictionPanel symbol={symbol} />

          <Card title="Data quality">
            <div className="facts wide">
              <span>Source</span>
              <b>{data.quality?.source || "none"}</b>
              <span>First candle</span>
              <b>{data.quality?.first || "—"}</b>
              <span>Last candle</span>
              <b>{data.quality?.last || "—"}</b>
              <span>Rows (H1)</span>
              <b>{data.quality?.rows}</b>
              <span>Gaps</span>
              <b>{data.quality?.gap_count}</b>
              <span>Impossible candles</span>
              <b>{data.quality?.impossible_candles}</b>
              <span>Combined sources</span>
              <b>{data.quality?.combined_sources ? "yes, labelled" : "no"}</b>
            </div>
            <p className="hint">
              Gaps are reported, never filled with invented candles. Backtests use only data that
              passes these checks.
            </p>
          </Card>
        </>
      )}
    </div>
  );
}
