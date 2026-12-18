import React, { useEffect, useState } from "react";
import { api, dubaiDate, dubaiTime, fmt, Json, money, price } from "../api";
import { Badge, Card, ErrorBox, Loading, ProgressBar, RValue, Term } from "../Bits";
import { pfMeaning, rMeaning, usePlain } from "../plain";

function EquityCurve({ points }: { points: Json[] }) {
  if (!points?.length) return null;
  const values = points.map((p) => p.equity);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const w = 800;
  const h = 180;
  const path = points
    .map((p, i) => {
      const x = (i / Math.max(1, points.length - 1)) * w;
      const y = h - ((p.equity - min) / span) * (h - 10) - 5;
      return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="equity" preserveAspectRatio="none">
      <path d={path} fill="none" stroke="#2fbf71" strokeWidth="2" />
    </svg>
  );
}

export default function Backtest({
  symbol,
  setSymbol,
}: {
  symbol: string;
  setSymbol: (s: string) => void;
}) {
  const [symbols, setSymbols] = useState<string[]>([]);
  const [catalog, setCatalog] = useState<Json | null>(null);
  const [result, setResult] = useState<Json | null>(null);
  const [mc, setMc] = useState<Json | null>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [progressMsg, setProgressMsg] = useState("");
  const [error, setError] = useState<string | null>(null);
  const { riskCash, plain } = usePlain();
  const [limit, setLimit] = useState(4000);
  const [strategy, setStrategy] = useState("ALL");
  const [compare, setCompare] = useState<Json | null>(null);
  const [sizer, setSizer] = useState("risk_pct");
  const [riskPct, setRiskPct] = useState(0.5);
  const [fixedLots, setFixedLots] = useState(0.1);
  const [entryOrder, setEntryOrder] = useState("market");
  const [entryExpiry, setEntryExpiry] = useState(3);
  const [trailAtr, setTrailAtr] = useState(0);
  const [commissionMode, setCommissionMode] = useState("per_lot");
  const [commissionValue, setCommissionValue] = useState("");

  function buildOptions(): Json {
    const out: Json = {
      sizer,
      entry_order: entryOrder,
      entry_expiry: entryExpiry,
      trail_atr: trailAtr,
      commission_mode: commissionMode,
    };
    if (sizer === "risk_pct") out.risk_pct = riskPct;
    else out.fixed_lots = fixedLots;
    if (commissionValue !== "") out.commission_value = Number(commissionValue);
    return out;
  }

  useEffect(() => {
    api
      .get<Json>("/api/watchlist")
      .then((d) => setSymbols(d.symbols.map((s: Json) => s.name)))
      .catch(() => undefined);
    api.get<Json>("/api/strategies").then(setCatalog).catch(() => undefined);
  }, []);

  async function run() {
    setBusy(true);
    setError(null);
    setMc(null);
    setProgress(0);
    setProgressMsg("Starting the backtest…");
    try {
      const start = await api.post<Json>(`/api/backtest/${symbol}/start`, {
        limit,
        strategy,
        options: buildOptions(),
      });
      const jobId = start.job_id;
      for (;;) {
        const job = await api.get<Json>(`/api/jobs/${jobId}`);
        setProgress(Number(job.progress || 0));
        setProgressMsg(job.message || "Testing candles…");
        if (job.status === "done") {
          setResult(job.result);
          break;
        }
        if (job.status === "error") {
          throw new Error(job.error || "Backtest failed");
        }
        await new Promise((resolve) => setTimeout(resolve, 350));
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function runCompare() {
    setBusy(true);
    setError(null);
    try {
      const out = await api.post<Json>(`/api/backtest/${symbol}/compare`, { limit });
      setCompare(out);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function runMc() {
    setBusy(true);
    try {
      const out = await api.post<Json>(`/api/backtest/${symbol}/montecarlo`, {
        limit,
        strategy,
        runs: 10000,
        options: buildOptions(),
      });
      setMc(out);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  const stats = result?.stats;
  const validation = result?.validation;
  const studyOnly = Boolean(result?.study_only ?? result?.custom_options);
  const validationLabel = studyOnly ? "STUDY ONLY" : validation?.status;

  return (
    <div className="grid">
      <Card
        title="Backtest lab"
        right={
          <div className="toolbar">
            <select value={symbol} onChange={(e) => setSymbol(e.target.value)}>
              {symbols.map((s) => (
                <option key={s} value={s}>{s}</option>
              ))}
            </select>
            <select value={strategy} onChange={(e) => setStrategy(e.target.value)}>
              <option value="ALL">
                All enabled strategies (gate){catalog?.all_uses?.length ? ` — ${catalog.all_uses.join(" + ")}` : ""}
              </option>
              {(catalog?.strategies || []).map((s: Json) => (
                <option key={s.code} value={s.code} disabled={!s.enabled}>
                  {s.code} · {s.name}{s.enabled ? " (study)" : " (disabled)"}
                </option>
              ))}
            </select>
            <select value={limit} onChange={(e) => setLimit(Number(e.target.value))}
                    title="Gate runs always use the longest stored H1. This limit applies to study runs only.">
              <option value={2000}>2000 candles (study)</option>
              <option value={4000}>4000 candles (study)</option>
              <option value={8000}>8000 candles (study)</option>
              <option value={20000}>20000 candles (study)</option>
              <option value={50000}>All stored (study)</option>
            </select>
            <button className="btn" onClick={run} disabled={busy}>
              {busy ? "Running…" : "Run backtest"}
            </button>
            <button className="btn" onClick={runCompare} disabled={busy}>
              Compare A / B / C
            </button>
          </div>
        }
      >
        <p className="hint">
          Event-driven, candle by candle, next-price fills, spread, commission and slippage. 70/30
          chronological split. The same strategy code runs here, in paper and in live analysis. When
          stop and target fall in one candle, the stop is assumed first. Default ALL runs always use
          the longest stored H1 for the gate and save the evidence. The candle limit applies to study
          runs only.
        </p>
        <details className="options-box">
          <summary>Execution options (backtrader-style order types, trailing stop, sizers, commissions)</summary>
          <div className="opt-grid">
            <label>
              Sizer
              <select value={sizer} onChange={(e) => setSizer(e.target.value)}>
                <option value="risk_pct">Risk % of start equity</option>
                <option value="fixed_lots">Fixed lots</option>
              </select>
            </label>
            {sizer === "risk_pct" ? (
              <label>
                Risk % per trade
                <input type="number" step="0.05" min="0.05" max="10" value={riskPct}
                       onChange={(e) => setRiskPct(Number(e.target.value))} />
              </label>
            ) : (
              <label>
                Fixed lots
                <input type="number" step="0.01" min="0.01" value={fixedLots}
                       onChange={(e) => setFixedLots(Number(e.target.value))} />
              </label>
            )}
            <label>
              Entry order
              <select value={entryOrder} onChange={(e) => setEntryOrder(e.target.value)}>
                <option value="market">Market (next open)</option>
                <option value="limit">Limit at signal entry</option>
                <option value="stop">Stop at signal entry</option>
              </select>
            </label>
            {entryOrder !== "market" && (
              <label>
                Order valid (candles)
                <input type="number" min="1" max="50" value={entryExpiry}
                       onChange={(e) => setEntryExpiry(Number(e.target.value))} />
              </label>
            )}
            <label>
              Trailing stop (ATR, 0 = off)
              <input type="number" step="0.25" min="0" max="10" value={trailAtr}
                     onChange={(e) => setTrailAtr(Number(e.target.value))} />
            </label>
            <label>
              Commission scheme
              <select value={commissionMode} onChange={(e) => setCommissionMode(e.target.value)}>
                <option value="per_lot">Per lot</option>
                <option value="percent">Percent of trade value</option>
                <option value="fixed">Fixed per trade</option>
              </select>
            </label>
            <label>
              Commission value (blank = broker profile)
              <input type="number" step="0.01" min="0" value={commissionValue}
                     placeholder="default" onChange={(e) => setCommissionValue(e.target.value)} />
            </label>
          </div>
          <p className="hint">
            Defaults match the original run. A limit order fills at the signal entry price or
            better; a stop order fills when price trades through it; both cancel after the chosen
            number of candles. A trailing stop tightens from the best price after each candle. A
            custom run is for study only and does not update the VALIDATED gate.
          </p>
        </details>
        {error && <ErrorBox error={error} />}
        {busy && !result && (
          <div>
            <Loading text={progressMsg || "Running the backtest…"} />
            <ProgressBar value={progress} label="Backtest progress" />
          </div>
        )}
        {busy && result && <ProgressBar value={progress} label="Backtest progress" />}
        {!result && !busy && (
          <p className="muted">Choose a symbol and run the test. The result decides VALIDATED or WATCH ONLY.</p>
        )}

        {result && stats && (
          <>
            <div className="stats-row">
              <div className="stat"><span className="stat-label">Trades</span><span className="stat-value">{stats.trades}</span></div>
              <div className="stat"><span className="stat-label">Win rate</span><span className="stat-value">{fmt(stats.win_rate * 100, 1)}%</span></div>
              <div className="stat"><span className="stat-label"><Term>Expectancy</Term></span><span className="stat-value"><RValue r={stats.expectancy_r} /></span></div>
              <div className="stat"><span className="stat-label"><Term>Profit factor</Term></span><span className="stat-value">{fmt(stats.profit_factor, 2)}</span></div>
              <div className="stat"><span className="stat-label"><Term>Drawdown</Term></span><span className="stat-value"><RValue r={-Math.abs(stats.max_drawdown_r || 0)} showMoney={false} /></span></div>
              <div className="stat"><span className="stat-label">Losing streak</span><span className="stat-value">{stats.longest_losing_streak}</span></div>
              <div className="stat"><span className="stat-label">Net P&L</span><span className="stat-value">{money(stats.net_pnl)}</span></div>
              <div className="stat">
                <span className="stat-label">Validation</span>
                <span className="stat-value">
                  <Badge text={validationLabel} tone={studyOnly ? "muted" : undefined} />
                </span>
              </div>
            </div>
            <p className="hint">{validation?.note} {stats.break_even_note}</p>
            {plain && (
              <div className="meanings">
                <p><b>What the numbers mean:</b></p>
                <p>{rMeaning(stats.expectancy_r, riskCash)}</p>
                <p>{pfMeaning(stats.profit_factor)}</p>
                <p>
                  Max drawdown {fmt(stats.max_drawdown_r, 2)}R = the worst fall from a high point,
                  about {money(Math.abs(stats.max_drawdown_r || 0) * riskCash)} at your account size.
                </p>
                <p>
                  Win rate {fmt((stats.win_rate || 0) * 100, 1)}% = {fmt((stats.win_rate || 0) * 100, 1)}
                  of every 100 trades made money.
                </p>
              </div>
            )}
            {result.evidence && (
              <p className="hint">
                Tested on {result.evidence.bars} bars from {dubaiDate(result.evidence.first_bar)} to{" "}
                {dubaiDate(result.evidence.last_bar)} in {result.evidence.run_seconds}s. Costs:{" "}
                spread {result.evidence.costs?.spread_ticks} ticks, slippage{" "}
                {result.evidence.costs?.slippage_ticks} ticks, commission{" "}
                {result.evidence.costs?.commission_mode} ({result.evidence.costs?.commission_value}).
                Run at {dubaiTime(result.evidence.run_at)}.
                {result.evidence.strategy_settings_hash && (
                  <> Settings hash {String(result.evidence.strategy_settings_hash).slice(0, 12)}…</>
                )}
              </p>
            )}
            {result.d_holdout && (
              <div>
                <h4>Strategy D: in-sample vs out-of-sample vs {result.d_holdout.holdout_years || 2}-year holdout</h4>
                <p className="hint">{result.d_holdout.reason}</p>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr><th>Segment</th><th>Trades</th><th>Expectancy</th><th>95% range</th><th>PF</th><th>Win rate</th></tr>
                    </thead>
                    <tbody>
                      {(["in_sample", "out_of_sample", "holdout"] as const).map((key) => {
                        const seg = result.d_holdout[key] || {};
                        const boot = seg.bootstrap || {};
                        const label = key === "in_sample" ? "In-sample" : key === "out_of_sample" ? "Out-of-sample" : "Holdout (last 2 years)";
                        return (
                          <tr key={key}>
                            <td><b>{label}</b></td>
                            <td>{seg.trades ?? 0}</td>
                            <td><RValue r={seg.expectancy_r ?? 0} /></td>
                            <td>{boot.low !== undefined ? `${Number(boot.low).toFixed(2)}R to ${Number(boot.high).toFixed(2)}R` : "—"}</td>
                            <td>{fmt(seg.profit_factor ?? 0, 2)}</td>
                            <td>{fmt((seg.win_rate || 0) * 100, 1)}%</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
            {(() => {
              const stress = result.stress || validation?.stress;
              if (!stress) return null;
              const after = stress.d_after || {};
              const before = stress.d_before || {};
              const boot = after.bootstrap || {};
              return (
                <div className="notice">
                  <b>Cost stress run (costs x{stress.cost_multiplier}, study only):</b>{" "}
                  D survives: <b>{stress.d_survives ? "YES" : "NO"}</b>. D out-of-sample expectancy{" "}
                  {fmt(before.expectancy_r ?? 0, 2)}R before and {fmt(after.expectancy_r ?? 0, 2)}R after{" "}
                  (95% range {fmt(boot.low ?? 0, 2)}R to {fmt(boot.high ?? 0, 2)}R), {" "}
                  PF {fmt(after.profit_factor ?? 0, 2)}, trades {after.trades ?? 0}. The full gate survives:{" "}
                  {stress.gate_survives ? "YES" : "NO"}.
                  <div className="hint">{stress.d_rule}</div>
                </div>
              );
            })()}
            {validation?.checks?.length > 0 && (
              <div className="checks">
                <p className="hint">
                  {studyOnly
                    ? "Study result compared with the gate targets (not saved):"
                    : "Gate checklist:"}
                </p>
                {validation.checks.map((c: Json) => (
                  <p key={c.key} className={c.passes ? "pass" : "fail"}>
                    {c.passes ? "✔" : "✖"} {c.name}: {c.display} (need {c.target})
                  </p>
                ))}
              </div>
            )}
            {studyOnly && (
              <div className="notice">
                {result?.custom_options
                  ? "Custom execution options are active. The badge above is study only. This run does not change the saved VALIDATED gate."
                  : `Only strategy ${result?.strategy} is tested. The badge above is study only. This run does not change the saved VALIDATED gate.`}
              </div>
            )}

            <h4>Analyzers</h4>
            <div className="facts wide">
              <span>SQN</span><b>{stats.analyzers?.sqn ?? "—"}</b>
              <span>Sharpe (annualised)</span><b>{stats.analyzers?.sharpe ?? "—"}</b>
              <span>Sortino (annualised)</span><b>{stats.analyzers?.sortino ?? "—"}</b>
              <span>Calmar</span><b>{stats.analyzers?.calmar ?? "—"}</b>
              <span>Annual return (CAGR)</span>
              <b>{stats.analyzers?.cagr_pct !== null && stats.analyzers?.cagr_pct !== undefined ? `${fmt(stats.analyzers.cagr_pct, 2)}%` : "—"}</b>
              <span>Max drawdown</span>
              <b>{stats.analyzers?.max_drawdown_pct !== null && stats.analyzers?.max_drawdown_pct !== undefined ? `${fmt(stats.analyzers.max_drawdown_pct, 2)}% (${money(stats.analyzers.max_drawdown_cash)})` : "—"}</b>
              <span>Recovery factor</span><b>{stats.analyzers?.recovery_factor ?? "—"}</b>
              <span>Longest drawdown (trades)</span><b>{stats.analyzers?.drawdown_trades ?? "—"}</b>
              <span>Winning streak</span><b>{stats.analyzers?.longest_winning_streak ?? "—"}</b>
              <span>Best / worst trade</span>
              <b>{stats.analyzers?.best_trade_r ?? "—"}R / {stats.analyzers?.worst_trade_r ?? "—"}R</b>
            </div>
            <p className="hint">{stats.analyzers?.note}</p>
            {result.options && (
              <p className="hint">
                Order {result.options.entry_order}; sizer {result.options.sizer}; trailing stop{" "}
                {result.options.trail_atr > 0 ? `${result.options.trail_atr} ATR` : "off"}; commission{" "}
                {result.options.commission_mode} ({result.options.commission_value}).
              </p>
            )}

            <div className="two-col">
              <div>
                <h4>Equity curve</h4>
                <EquityCurve points={stats.equity_curve || []} />
                <h4>Out-of-sample</h4>
                <div className="facts">
                  <span>Trades</span><b>{result.out_of_sample?.trades ?? 0}</b>
                  <span>Expectancy</span><b><RValue r={result.out_of_sample?.expectancy_r} /></b>
                  <span>Profit factor</span><b>{fmt(result.out_of_sample?.profit_factor, 2)}</b>
                  <span>Win rate</span><b>{fmt((result.out_of_sample?.win_rate || 0) * 100, 1)}%</b>
                </div>
              </div>
              <div>
                <h4>Monthly results</h4>
                <table>
                  <thead><tr><th>Month</th><th>P&L</th></tr></thead>
                  <tbody>
                    {Object.entries(stats.monthly || {}).map(([m, v]) => (
                      <tr key={m}><td>{m}</td><td className={(v as number) >= 0 ? "pos" : "neg"}>{money(v as number)}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}
      </Card>

      {compare?.results?.length ? (
        <Card title={`Strategy comparison · ${compare.symbol}`}>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Strategy</th><th>Trades</th><th>Out-of-sample</th><th>Expectancy</th>
                  <th>Profit factor</th><th>Win rate</th><th>Net P&L</th><th>Max drawdown</th><th>Status</th>
                </tr>
              </thead>
              <tbody>
                {compare.results.map((r: Json) => (
                  <tr key={r.strategy}>
                    <td>{r.strategy} · {r.name}</td>
                    <td>{r.trades}</td>
                    <td>{r.out_of_sample_trades}</td>
                    <td className={r.expectancy_r >= 0 ? "pos" : "neg"}>{fmt(r.expectancy_r, 2)}R</td>
                    <td>{fmt(r.profit_factor, 2)}</td>
                    <td>{fmt((r.win_rate || 0) * 100, 1)}%</td>
                    <td className={r.net_pnl >= 0 ? "pos" : "neg"}>{money(r.net_pnl)}</td>
                    <td>{fmt(r.max_drawdown_r, 2)}R</td>
                    <td><Badge text={r.status} tone="muted" /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="hint">{compare.note}</p>
        </Card>
      ) : null}

      {result && (
        <div className="two-col">
          <Card
            title="Challenge simulator"
            right={<button className="btn" onClick={runMc} disabled={busy}>Run 10,000 runs</button>}
          >
            <p className="hint">
              Resamples whole trading days with replacement at three risk levels and applies the
              selected firm profile. This is an estimate, not a forecast.
            </p>
            {mc?.simulation?.levels?.length ? (
              <table>
                <thead>
                  <tr><th>Risk</th><th>Pass</th><th>Daily breach</th><th>Max breach</th><th>Neither</th></tr>
                </thead>
                <tbody>
                  {mc.simulation.levels.map((l: Json) => (
                    <tr key={l.risk_pct}>
                      <td>{l.risk_pct}%</td>
                      <td className="pos">{l.pass_pct}%</td>
                      <td className="neg">{l.daily_breach_pct}%</td>
                      <td className="neg">{l.max_breach_pct}%</td>
                      <td>{l.neither_pct}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="muted">Run the simulation after a backtest that produced trades.</p>
            )}
            <p className="hint">{mc?.simulation?.note}</p>
          </Card>

          <Card title="Trades">
            <div className="table-wrap short">
              <table>
                <thead>
                  <tr>                    <th>Exit time (Dubai)</th><th>Dir</th><th>Entry</th><th>Exit</th><th>R</th><th>Reason</th></tr>
                </thead>
                <tbody>
                  {(result.trades || []).slice(-20).reverse().map((t: Json, i: number) => (
                    <tr key={i}>
                      <td>{dubaiTime(t.exit_time)}</td>
                      <td>{t.direction}</td>
                      <td>{price(t.entry)}</td>
                      <td>{price(t.exit)}</td>
                      <td className={t.r_multiple >= 0 ? "pos" : "neg"}><RValue r={t.r_multiple} /></td>
                      <td>
                        {t.exit_reason}
                        {t.end_of_data && <Badge text="END OF DATA" tone="warn" />}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      )}

      {result?.notes && (
        <Card title="Honest notes">
          <ul className="bullets">
            {result.notes.map((n: string, i: number) => <li key={i}>{n}</li>)}
          </ul>
        </Card>
      )}
    </div>
  );
}
