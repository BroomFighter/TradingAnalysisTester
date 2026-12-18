import React, { useEffect, useState } from "react";
import { api, dubaiDate, dubaiTime, fmt, Json, money } from "../api";
import { Card, ErrorBox, Loading, RValue, Term } from "../Bits";
import { rMeaning, usePlain } from "../plain";

export default function Journal() {
  const { riskCash } = usePlain();
  const [data, setData] = useState<Json | null>(null);
  const [paper, setPaper] = useState<Json | null>(null);
  const [scoreboard, setScoreboard] = useState<Json | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState({
    symbol: "BTC",
    direction: "BUY",
    strategy: "A",
    notes: "",
    result_r: "",
    followed_rules: true,
  });

  const load = () => {
    api.get<Json>("/api/journal").then(setData).catch((e) => setError(String(e)));
    api.get<Json>("/api/paper").then(setPaper).catch(() => undefined);
    api.get<Json>("/api/scoreboard").then(setScoreboard).catch(() => undefined);
  };

  useEffect(() => {
    load();
  }, []);

  async function add() {
    try {
      await api.post("/api/journal", {
        ...form,
        result_r: form.result_r ? Number(form.result_r) : null,
      });
      setForm({ ...form, notes: "", result_r: "" });
      load();
    } catch (e) {
      setError(String(e));
    }
  }

  if (error) return <ErrorBox error={error} />;
  if (!data) return <Loading />;

  return (
    <div className="grid">
      <Card title="Trade journal" right={<a className="btn" href="/api/journal/export.csv">Export CSV</a>}>
        <p className="hint">
          Every paper trade gets a journal entry when you take it. Add notes and whether you followed
          the rules. Readiness needs 30 days, 50 trades, positive <Term>Expectancy</Term> and no rule breaches.
        </p>
        <p className="hint">{rMeaning(0.1, riskCash, "Example")}</p>
        <div className="form-grid">
          <input value={form.symbol} onChange={(e) => setForm({ ...form, symbol: e.target.value.toUpperCase() })} placeholder="Symbol" />
          <select value={form.direction} onChange={(e) => setForm({ ...form, direction: e.target.value })}>
            <option>BUY</option><option>SHORT</option>
          </select>
          <select value={form.strategy} onChange={(e) => setForm({ ...form, strategy: e.target.value })}>
            <option value="A">A · Trend pullback</option>
            <option value="B">B · Breakout and retest</option>
            <option value="C">C · Range reversion</option>
            <option value="D">D · Daily trend following</option>
          </select>
          <input value={form.result_r} onChange={(e) => setForm({ ...form, result_r: e.target.value })} placeholder="Result in R" />
          <label className="inline">
            <input type="checkbox" checked={form.followed_rules} onChange={(e) => setForm({ ...form, followed_rules: e.target.checked })} />
            I followed the rules
          </label>
          <input value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} placeholder="Notes" />
          <button className="btn" onClick={add}>Add entry</button>
        </div>
      </Card>

      {scoreboard && (
        <Card title={`Paper vs backtest scoreboard · updated week ${scoreboard.updated_week || "—"}`}>
          <p className="hint">{scoreboard.note}</p>
          <div className="stats-row small-stats">
            <div className="stat"><span className="stat-label">Paper trades</span><span className="stat-value">{scoreboard.totals?.paper_trades ?? 0}</span></div>
            <div className="stat"><span className="stat-label">Paper average R</span><span className="stat-value">{scoreboard.totals?.avg_r === null || scoreboard.totals?.avg_r === undefined ? "—" : `${fmt(scoreboard.totals.avg_r, 2)}R`}</span></div>
            <div className="stat"><span className="stat-label">Paper win rate</span><span className="stat-value">{scoreboard.totals?.win_rate === null || scoreboard.totals?.win_rate === undefined ? "—" : `${fmt(scoreboard.totals.win_rate * 100, 1)}%`}</span></div>
            <div className="stat"><span className="stat-label">Paper costs</span><span className="stat-value">{money(scoreboard.totals?.costs || 0)}</span></div>
            <div className="stat"><span className="stat-label">Average fill gap</span><span className="stat-value">{scoreboard.totals?.avg_fill_diff_r === null || scoreboard.totals?.avg_fill_diff_r === undefined ? "—" : `${fmt(scoreboard.totals.avg_fill_diff_r, 2)}R`}</span></div>
          </div>
          <div className="two-col">
            <div>
              <h4>By symbol</h4>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr><th>Symbol</th><th>Paper trades</th><th>Paper avg R</th><th>Paper win rate</th><th>Paper costs</th><th>Backtest OOS</th><th>Backtest avg R</th><th>Backtest PF</th><th>Backtest win rate</th><th>Difference</th></tr>
                  </thead>
                  <tbody>
                    {(scoreboard.symbols || []).map((r: Json) => (
                      <tr key={r.symbol}>
                        <td><b>{r.symbol}</b></td>
                        <td>{r.paper?.trades ?? 0}</td>
                        <td>{r.paper?.avg_r === null || r.paper?.avg_r === undefined ? "—" : `${fmt(r.paper.avg_r, 2)}R`}</td>
                        <td>{r.paper?.win_rate === null || r.paper?.win_rate === undefined ? "—" : `${fmt(r.paper.win_rate * 100, 1)}%`}</td>
                        <td>{money(r.paper?.costs || 0)}</td>
                        <td>{r.backtest?.out_of_sample_trades ?? "—"}</td>
                        <td>{r.backtest?.expectancy_r === null || r.backtest?.expectancy_r === undefined ? "—" : `${fmt(r.backtest.expectancy_r, 2)}R`}</td>
                        <td>{r.backtest?.profit_factor === null || r.backtest?.profit_factor === undefined ? "—" : fmt(r.backtest.profit_factor, 2)}</td>
                        <td>{r.backtest?.win_rate === null || r.backtest?.win_rate === undefined ? "—" : `${fmt(r.backtest.win_rate * 100, 1)}%`}</td>
                        <td>{r.avg_r_difference === null || r.avg_r_difference === undefined ? "—" : `${fmt(r.avg_r_difference, 2)}R`}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
            <div>
              <h4>Weekly update</h4>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Week</th><th>Trades</th><th>Average R</th><th>Win rate</th><th>Costs</th></tr></thead>
                  <tbody>
                    {(scoreboard.weekly || []).length ? (scoreboard.weekly || []).map((w: Json) => (
                      <tr key={w.week}>
                        <td><b>{w.week}</b></td>
                        <td>{w.trades}</td>
                        <td>{w.avg_r === null || w.avg_r === undefined ? "—" : `${fmt(w.avg_r, 2)}R`}</td>
                        <td>{w.win_rate === null || w.win_rate === undefined ? "—" : `${fmt(w.win_rate * 100, 1)}%`}</td>
                        <td>{money(w.costs || 0)}</td>
                      </tr>
                    )) : (
                      <tr><td colSpan={5} className="muted">No closed paper trades yet.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
          <h4>Planned vs actual fills</h4>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Closed</th><th>Symbol</th><th>Planned entry</th><th>Actual entry</th><th>Fill gap</th><th>Result</th><th>Costs</th></tr></thead>
              <tbody>
                {(scoreboard.fills || []).length ? [...(scoreboard.fills || [])].reverse().map((f: Json) => (
                  <tr key={f.id}>
                    <td className="small">{f.closed_at ? dubaiDate(f.closed_at) : "—"}</td>
                    <td><b>{f.symbol}</b></td>
                    <td>{f.planned_entry ?? "—"}</td>
                    <td>{f.actual_entry ?? "—"}</td>
                    <td>{f.fill_diff_r === null || f.fill_diff_r === undefined ? "—" : `${fmt(f.fill_diff_r, 2)}R`}</td>
                    <td className={(f.r_multiple || 0) >= 0 ? "pos" : "neg"}><RValue r={f.r_multiple || 0} /></td>
                    <td>{money(f.costs || 0)}</td>
                  </tr>
                )) : (
                  <tr><td colSpan={7} className="muted">No closed paper fills yet. The scoreboard fills as you log paper trades.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      <div className="two-col">
        <Card title="Entries">
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Date (Dubai)</th><th>Symbol</th><th>Dir</th><th>Strategy</th>
                  <th><Term>R</Term> result</th><th>Followed rules</th><th>Notes</th>
                </tr>
              </thead>
              <tbody>
                {(data.entries || []).map((e: Json) => (
                  <tr key={e.id}>
                    <td title={dubaiTime(e.created_at)}>{dubaiDate(e.created_at)}</td>
                    <td>{e.symbol}</td>
                    <td>{e.direction}</td>
                    <td>{e.strategy}</td>
                    <td className={(e.result_r || 0) >= 0 ? "pos" : "neg"}>
                      {e.result_r === null || e.result_r === undefined ? "—" : <RValue r={e.result_r} />}
                    </td>
                    <td>{e.followed_rules ? "✔" : "✖"}</td>
                    <td>{e.notes}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>

        <div className="stack">
          <Card title="Readiness">
            <ul className="checks">
              {paper?.readiness?.checks?.map((c: Json, i: number) => (
                <li key={i} className={c.passes ? "pass" : "fail"}>
                  {c.passes ? "✔" : "✖"} {c.name}: {String(c.value)} (target {String(c.target)})
                </li>
              ))}
            </ul>
            <p className="hint">{paper?.readiness?.note}</p>
          </Card>
          <Card title="Paper account">
            <div className="facts">
              <span>Equity</span><b>{money(paper?.equity)}</b>
              <span>Open trades</span><b>{paper?.trades?.length ?? 0}</b>
              <span>Closed trades</span><b>{paper?.closed?.length ?? 0}</b>
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}
