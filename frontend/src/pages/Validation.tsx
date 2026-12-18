import React, { useEffect, useState } from "react";
import { api, dubaiTime, Json } from "../api";
import { Badge, Card, ErrorBox, Loading, RValue, Term, TrafficLight } from "../Bits";

function CheckCell({ check }: { check: Json }) {
  if (!check) return <td>—</td>;
  return (
    <td>
      <span className={check.passes ? "pos" : "neg"}>
        {check.passes ? "✔" : "✖"} {String(check.display ?? "—")}
      </span>
      <div className="muted small">need {String(check.target ?? "")}</div>
    </td>
  );
}

export default function Validation({
  go,
  notify,
}: {
  go?: (p: string, s?: string) => void;
  notify?: (m: string) => void;
}) {
  const [data, setData] = useState<Json | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = () =>
    api
      .get<Json>("/api/validation")
      .then(setData)
      .catch((e) => setError(String(e)));

  useEffect(() => {
    load();
  }, []);

  async function runGate(symbol: string) {
    setBusy(`gate:${symbol}`);
    setError(null);
    try {
      const out = await api.post<Json>(`/api/backtest/${symbol}`, {
        strategy: "ALL",
        options: {},
      });
      const status = out?.validation?.status || "done";
      setMessage(`${symbol}: gate run finished with ${status}.`);
      notify?.(`${symbol}: ${status}`);
      load();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  }

  async function rerunStale() {
    setBusy("rerun");
    setError(null);
    try {
      const out = await api.post<Json>("/api/validation/rerun", { only_stale: true });
      setMessage(`Re-ran ${out.count} gate(s) on the longest stored H1.`);
      load();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  }

  async function trainAll() {
    setBusy("train");
    setError(null);
    try {
      const out = await api.post<Json>("/api/train-all", {});
      const rows = out.results || [];
      const skipped = rows.filter((r: Json) => r.status === "skipped").length;
      setMessage(
        `Model training finished for ${rows.length} symbols (${skipped} skipped: not enough data). ` +
          "The walk-forward gate is unchanged."
      );
      load();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  }

  if (error && !data) return <ErrorBox error={error} />;
  if (!data) return <Loading />;

  const summary = data.summary || {};
  const thresholds = data.thresholds || {};

  return (
    <div className="grid">
      <Card
        title="Validation checklist"
        right={
          <div className="toolbar">
            <button className="btn ghost" onClick={rerunStale} disabled={!!busy}>
              {busy === "rerun" ? "Re-running…" : "Re-run stale gates"}
            </button>
            <button className="btn" onClick={trainAll} disabled={!!busy}>
              {busy === "train" ? "Training models…" : "Train all models"}
            </button>
          </div>
        }
      >
        <p className="hint">{data.note}</p>
        <p className="hint">
          Gate targets: at least {thresholds.min_validated_trades} out-of-sample trades,{" "}
          <Term>Expectancy</Term> above 0R after costs, <Term>Profit factor</Term> at least{" "}
          {thresholds.min_profit_factor}, and the low end of the 95% average <Term>R</Term> range{" "}
          above 0R (<Term>Bootstrap</Term>, {thresholds.bootstrap_resamples || 5000} resamples). Model
          edge needs at least {thresholds.model_min_labelled} labelled signals and a walk-forward
          result on {thresholds.model_min_test_rows || 300}+ unseen signals that beats the baseline.
        </p>
        <p className="hint">
          Traffic light: <b>GREEN</b> Worth paper trading (only after the gate passes).{" "}
          <b>AMBER</b> Not proven yet. <b>RED</b> Losing after costs. A green light is never shown
          unless the symbol passes the validation gate.
        </p>
        <div className="stats-row small-stats">
          <div className="stat"><span className="stat-label">Validated</span><span className="stat-value">{summary.validated ?? 0}</span></div>
          <div className="stat"><span className="stat-label">Watch only / no run</span><span className="stat-value">{summary.watch_only ?? 0}</span></div>
          <div className="stat"><span className="stat-label">Model edge</span><span className="stat-value">{summary.model_edge ?? 0}</span></div>
          <div className="stat"><span className="stat-label">Ready for ACTIONABLE</span><span className="stat-value">{summary.ready_actionable ?? 0}</span></div>
          <div className="stat"><span className="stat-label">Gate re-run needed</span><span className="stat-value">{summary.needs_rerun ?? 0}</span></div>
        </div>
        {message && <div className="notice">{message}</div>}
        {error && <ErrorBox error={error} />}

        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Symbol</th>
                <th>Gate</th>
                <th>Trades</th>
                <th>Expectancy</th>
                <th>Profit factor</th>
                <th>Model edge</th>
                <th>Last run</th>
                <th>History window used</th>
                <th>History since run</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {(data.symbols || []).map((r: Json) => {
                const gate = r.gate || {};
                const checks = gate.checks || [];
                const byKey: Record<string, Json> = {};
                for (const c of checks) byKey[c.key] = c;
                const model = r.model || {};
                const history = r.history || {};
                const status = gate.status || "NO GATE RUN";
                return (
                  <tr key={r.symbol}>
                    <td>
                      <b>{r.symbol}</b>
                      <div className="muted small">{r.market}</div>
                    </td>
                    <td>
                      <Badge
                        text={status}
                        tone={status === "VALIDATED" ? "ok" : status === "WATCH ONLY" ? "warn" : "muted"}
                      />
                      <div style={{ marginTop: 4 }}>
                        <TrafficLight light={r.traffic_light} />
                      </div>
                      {r.can_be_actionable && (
                        <div className="pos small">Ready for ACTIONABLE</div>
                      )}
                    </td>
                    <CheckCell check={byKey.out_of_sample_trades} />
                    <CheckCell check={byKey.expectancy_r} />
                    <CheckCell check={byKey.profit_factor} />
                    <td>
                      <Badge
                        text={model.edge ? "EDGE" : "NO EDGE"}
                        tone={model.edge ? "ok" : "muted"}
                      />
                      <div className="muted small">
                        labelled {model.rows ?? "—"} / {model.min_labelled ?? 120}; test{" "}
                        {model.test_rows ?? "—"} / {model.min_test_rows ?? 300}
                      </div>
                      <div className="muted small">
                        Brier {model.brier ?? "—"} vs baseline {model.brier_baseline ?? "—"}
                      </div>
                      <div className="muted small">{model.note}</div>
                    </td>
                    <td className="small">
                      {gate.last_run ? dubaiTime(gate.last_run) : "—"}
                    </td>
                    <td className="small">{gate.tested || "unknown"}</td>
                    <td className="small">
                      {history.needs_rerun ? (
                        <>
                          <Badge text="RE-RUN" tone="warn" />
                          <div className="muted small">{history.note}</div>
                        </>
                      ) : (
                        <Badge text="MATCHES" tone="ok" />
                      )}
                      <div className="muted small">
                        {history.bars ?? 0} bars stored
                        {history.years ? ` · ${history.years} years` : ""}
                      </div>
                    </td>
                    <td>
                      <div className="stack" style={{ gap: 6 }}>
                        <button
                          className="btn small"
                          onClick={() => runGate(r.symbol)}
                          disabled={!!busy}
                        >
                          {busy === `gate:${r.symbol}`
                            ? "Running…"
                            : gate.last_run
                            ? "Re-run gate"
                            : "Run gate"}
                        </button>
                        {go && (
                          <button
                            className="btn ghost small"
                            onClick={() => go("backtest", r.symbol)}
                          >
                            Backtest lab
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="hint">
          A gate run always uses the longest stored H1 and the default options. Single-strategy runs
          and custom options are STUDY ONLY and never change this table. Trades still open at the
          end of data are flagged and excluded from the gate.
        </p>
      </Card>

      <Card title="Strategy D: holdout and costs x1.5 stress run">
        <p className="hint">
          The most recent 2 years for strategy D are a holdout, never used for tuning. In-sample
          is the oldest 70% before the holdout and out-of-sample is the rest before it. The 95%
          range is the bootstrap range of average R. The stress run repeats the gate with spread,
          slippage and commission multiplied by 1.5 and checks whether D still has positive
          expectancy after costs.
        </p>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Symbol</th><th>In-sample</th><th>Out-of-sample</th><th>Holdout (last 2y)</th>
                <th>Holdout window</th><th>D survives costs x1.5</th><th>D after stress</th>
              </tr>
            </thead>
            <tbody>
              {(data.symbols || []).map((r: Json) => {
                const dh = r.d_holdout || r.gate?.d_holdout || {};
                const stress = r.stress || r.gate?.stress || {};
                const segCell = (seg: Json | undefined) => {
                  if (!seg) return <td>—</td>;
                  const boot = seg.bootstrap || {};
                  return (
                    <td className="small">
                      <b>{seg.trades ?? 0}</b> trades · {Number(seg.expectancy_r ?? 0).toFixed(2)}R
                      <div className="muted">
                        95% {Number(boot.low ?? 0).toFixed(2)}R to {Number(boot.high ?? 0).toFixed(2)}R
                      </div>
                      <div className="muted">
                        PF {Number(seg.profit_factor ?? 0).toFixed(2)} · win {Number((seg.win_rate || 0) * 100).toFixed(1)}%
                      </div>
                    </td>
                  );
                };
                const after = stress.d_after || {};
                const aboot = after.bootstrap || {};
                return (
                  <tr key={`d-${r.symbol}`}>
                    <td><b>{r.symbol}</b></td>
                    {segCell(dh.in_sample)}
                    {segCell(dh.out_of_sample)}
                    {segCell(dh.holdout)}
                    <td className="small">
                      {dh.available && dh.holdout_start
                        ? `${String(dh.holdout_start).slice(0, 10)} to ${String(dh.last_bar || "").slice(0, 10)}`
                        : dh.reason || "Not available"}
                    </td>
                    <td>
                      {stress.d_survives === undefined ? (
                        <Badge text="NO RUN" tone="muted" />
                      ) : (
                        <Badge text={stress.d_survives ? "SURVIVES" : "FAILS"} tone={stress.d_survives ? "ok" : "warn"} />
                      )}
                      {stress.cost_multiplier && (
                        <div className="muted small">costs x{stress.cost_multiplier}</div>
                      )}
                    </td>
                    <td className="small">
                      {stress.d_after ? (
                        <>
                          {Number(after.expectancy_r ?? 0).toFixed(2)}R · PF {Number(after.profit_factor ?? 0).toFixed(2)}
                          <div className="muted">
                            95% {Number(aboot.low ?? 0).toFixed(2)}R to {Number(aboot.high ?? 0).toFixed(2)}R
                          </div>
                          <div className="muted">{after.trades ?? 0} D trades</div>
                        </>
                      ) : "—"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title="Pooled validation by market group (POOLED)">
        <p className="hint">
          POOLED combines the out-of-sample trades of all symbols in one market group and applies
          the same gate. It is shown as POOLED and never replaces the per-symbol verdict.
        </p>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Group</th><th>Label</th><th>Status</th><th>Trades</th>
                <th>Expectancy</th><th>Profit factor</th><th>95% range of average R</th>
                <th>Symbols</th>
              </tr>
            </thead>
            <tbody>
              {(data.pooled || []).map((p: Json) => {
                const boot = p.bootstrap || {};
                return (
                  <tr key={p.group}>
                    <td><b>{p.group}</b></td>
                    <td><Badge text={p.label || "POOLED"} tone="muted" /></td>
                    <td>
                      <Badge
                        text={p.status || "NO GATE RUN"}
                        tone={p.status === "VALIDATED" ? "ok" : p.status === "WATCH ONLY" ? "warn" : "muted"}
                      />
                    </td>
                    <td>{p.out_of_sample_trades ?? 0}</td>
                    <td>{p.expectancy_r === null || p.expectancy_r === undefined ? "—" : <RValue r={p.expectancy_r} />}</td>
                    <td>{p.profit_factor ?? "—"}</td>
                    <td>
                      {boot.low !== undefined
                        ? `${Number(boot.low).toFixed(2)}R to ${Number(boot.high).toFixed(2)}R`
                        : "—"}
                    </td>
                    <td className="small">{(p.symbols || []).join(", ")}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
