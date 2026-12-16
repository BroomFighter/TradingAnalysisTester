import React, { useEffect, useState } from "react";
import { api, Json, money, fmt, dubaiTime } from "../api";
import { Badge, Card, ErrorBox, Loading, Meter, Stat } from "../Bits";

export default function Risk({ notify }: { notify: (m: string) => void }) {
  const [risk, setRisk] = useState<Json | null>(null);
  const [profiles, setProfiles] = useState<Json | null>(null);
  const [paper, setPaper] = useState<Json | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState({ balance: "", equity: "", midnight: "" });

  const load = () => {
    api.get<Json>("/api/risk").then(setRisk).catch((e) => setError(String(e)));
    api.get<Json>("/api/paper").then(setPaper).catch(() => undefined);
    api.get<Json>("/api/risk/profiles").then(setProfiles).catch(() => undefined);
  };

  useEffect(() => {
    load();
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, []);

  if (error) return <ErrorBox error={error} />;
  if (!risk || !paper) return <Loading />;
  const a = risk.account;
  const f = risk.floors;
  const resetMin = Math.floor((risk.seconds_to_reset || 0) / 60);

  async function changeProfile(key: string) {
    try {
      const out = await api.post<Json>("/api/risk/profile", { profile: key });
      setRisk(out);
      notify("Profile changed");
    } catch (e) {
      notify(String(e));
    }
  }

  async function saveManual() {
    try {
      await api.post("/api/risk/account", {
        balance: form.balance ? Number(form.balance) : undefined,
        equity: form.equity ? Number(form.equity) : undefined,
        midnight_balance: form.midnight ? Number(form.midnight) : undefined,
      });
      notify("Manual account values saved");
      load();
    } catch (e) {
      notify(String(e));
    }
  }

  async function closeTrade(id: number) {
    const answer = window.prompt(
      "Type the exit price from TradingView. Leave it empty to use the last live quote."
    );
    if (answer === null) return;
    try {
      await api.post(`/api/paper/${id}/close`, answer.trim() ? { price: Number(answer) } : {});
      notify("Trade closed. Check the journal and note what you learned.");
      load();
    } catch (e) {
      notify(String(e));
    }
  }

  return (
    <div className="grid">
      {risk.lockout && (
        <div className="lockout">
          <strong>LOCKOUT</strong> Equity {money(a.equity)} is at or below the binding floor{" "}
          {money(f.binding_floor)}. No new trades. Contact your firm if this is a live account.
        </div>
      )}

      <Card
        title="Risk cockpit"
        right={
          <select value={profiles?.current || risk.profile_key} onChange={(e) => changeProfile(e.target.value)}>
            {Object.entries(profiles?.profiles || {}).map(([key, p]: [string, any]) => (
              <option key={key} value={key}>
                {p.name}
              </option>
            ))}
          </select>
        }
      >
        <p className="hint">
          {risk.profile} · rules verified {risk.verified_on} ·{" "}
          <a href={risk.source_url} target="_blank" rel="noreferrer">
            source
          </a>
          . Daily reset at 00:00 Prague = 03:00 Dubai in winter, 02:00 in summer.
        </p>
        <div className="stats-row">
          <Stat label="Equity" value={money(a.equity)} sub={`balance ${money(a.balance)}`} />
          <Stat label="Daily floor" value={money(f.daily_floor)} sub={`midnight ${money(a.midnight_balance)}`} tone="warn" />
          <Stat label="Max-loss floor" value={money(f.max_loss_floor)} sub={f.max_loss_type} tone="warn" />
          <Stat label="Binding floor" value={money(f.binding_floor)} sub={`buffer ${money(f.buffer_cash)}`} />
          <Stat label="Headroom" value={money(risk.headroom)} tone={risk.headroom > 0 ? "ok" : "bad"} />
          <Stat label="Reset in" value={`${Math.floor(resetMin / 60)}h ${resetMin % 60}m`} sub={`${dubaiTime(risk.next_reset_utc)} Dubai`} />
        </div>
        <div className="notice">
          Execution: <b>{risk.execution?.label || "TradingView paper trading"}</b>. {risk.execution?.note}
        </div>

        <div className="two-col">
          <div>
            <Meter
              label="Daily loss used"
              value={Math.max(0, f.daily_used)}
              max={Math.max(1, f.daily_loss_amount)}
              tone={f.daily_used > f.daily_loss_amount * 0.5 ? "bad" : "warn"}
            />
            <Meter
              label="Maximum loss used"
              value={Math.max(0, f.max_used)}
              max={Math.max(1, f.max_loss_amount)}
              tone={f.max_used > f.max_loss_amount * 0.7 ? "bad" : "warn"}
            />
            <Meter
              label="Target progress"
              value={risk.target?.progress_pct || 0}
              max={100}
              tone="ok"
            />
          </div>
          <div>
            <h4>Consistency</h4>
            <p className={risk.consistency?.passes ? "pass" : "fail"}>
              {risk.consistency?.detail || "No consistency rule in this profile."}
            </p>
            <h4>Trading days</h4>
            <p className="muted">
              Minimum {f.min_trading_days ?? risk.profile_rules?.min_trading_days ?? 0} per phase.
              The account currently has {a.trades_today} trade(s) today.
            </p>
            <h4>Personal limits</h4>
            <ul className="facts">
              <li><span>Risk per trade</span><b>{risk.limits.risk_pct_per_trade}%</b></li>
              <li><span>Total open risk cap</span><b>{risk.limits.max_total_open_risk_pct}%</b></li>
              <li><span>Correlated group cap</span><b>{risk.limits.max_correlated_open_risk_pct}%</b></li>
              <li><span>Trades per day</span><b>{risk.limits.trades_per_day}</b></li>
              <li><span>Stop after losses</span><b>{risk.limits.loss_streak}</b></li>
              <li><span>Safety buffer</span><b>{risk.limits.safety_buffer_pct}% of initial</b></li>
            </ul>
          </div>
        </div>
      </Card>

      <div className="two-col">
        <Card title="Open paper trades">
          {paper.trades?.length ? (
            <table>
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Dir</th>
                  <th>Venue</th>
                  <th>Lots</th>
                  <th>Entry</th>
                  <th>Risk</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {paper.trades.map((t: Json) => (
                  <tr key={t.id}>
                    <td>{t.symbol}</td>
                    <td>{t.direction}</td>
                    <td><span className="venue">{(t.venue || "propdesk").replace("_", " ")}</span></td>
                    <td>{fmt(t.lots, 4)}</td>
                    <td>{t.entry}</td>
                    <td>{money(t.risk_cash)}</td>
                    <td>
                      <button className="btn small" onClick={() => closeTrade(t.id)}>
                        Close…
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="muted">No open paper trades. Take a signal on paper from the Signals page.</p>
          )}
          <h4>Closed paper trades</h4>
          <div className="table-wrap short">
            <table>
              <thead>
                <tr><th>Symbol</th><th>Venue</th><th>Result</th><th>R</th><th>Closed</th></tr>
              </thead>
              <tbody>
                {(paper.closed || []).slice(0, 10).map((t: Json) => (
                  <tr key={t.id}>
                    <td>{t.symbol}</td>
                    <td className="muted">{(t.venue || "propdesk").replace("_", " ")}</td>
                    <td className={t.pnl >= 0 ? "pos" : "neg"}>{money(t.pnl)}</td>
                    <td>{fmt(t.r_multiple, 2)}</td>
                    <td>{t.closed_at ? dubaiTime(t.closed_at) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>

        <div className="stack">
          <Card title="Manual account entry">
            <p className="hint">
              Use this when MetaTrader is not connected. If the app was closed at reset, enter the
              midnight balance from your broker statement.
            </p>
            <div className="form-row">
              <input placeholder="Balance" value={form.balance} onChange={(e) => setForm({ ...form, balance: e.target.value })} />
              <input placeholder="Equity" value={form.equity} onChange={(e) => setForm({ ...form, equity: e.target.value })} />
              <input placeholder="Midnight balance" value={form.midnight} onChange={(e) => setForm({ ...form, midnight: e.target.value })} />
              <button className="btn" onClick={saveManual}>Save</button>
            </div>
            <p className="hint">
              The risk engine uses equity including open profit and loss, commissions and swaps.
            </p>
          </Card>

          <Card title="Readiness for a challenge">
            <ul className="checks">
              {paper.readiness?.checks?.map((c: Json, i: number) => (
                <li key={i} className={c.passes ? "pass" : "fail"}>
                  {c.passes ? "✔" : "✖"} {c.name}: {String(c.value)} / target {String(c.target)}
                </li>
              ))}
            </ul>
            <p className="hint">{paper.readiness?.note}</p>
          </Card>
        </div>
      </div>

      <Card title="Profile rules (verify on the firm's site before paying)">
        <div className="facts wide">
          <span>Profit target</span><b>{risk.profile_rules.profit_target_pct.join("%, then ")}%</b>
          <span>Maximum daily loss</span><b>{risk.profile_rules.daily_loss_pct}%</b>
          <span>Maximum loss</span><b>{risk.profile_rules.max_loss_pct}% ({risk.profile_rules.max_loss_type})</b>
          <span>Minimum trading days</span><b>{risk.profile_rules.min_trading_days}</b>
          <span>Consistency</span><b>{risk.profile_rules.consistency_pct ?? "none"}</b>
        </div>
      </Card>
    </div>
  );
}
