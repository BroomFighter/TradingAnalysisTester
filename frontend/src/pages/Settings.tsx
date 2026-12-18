import React, { useEffect, useState } from "react";
import { api, dubaiDate, dubaiTime, fmt, Json, money } from "../api";
import { Badge, Card, ErrorBox, Loading, Meter, Term, Toggle } from "../Bits";

export default function Settings({ notify }: { notify: (m: string) => void }) {
  const [settings, setSettings] = useState<Json | null>(null);
  const [watch, setWatch] = useState<Json | null>(null);
  const [quality, setQuality] = useState<Json | null>(null);
  const [coverage, setCoverage] = useState<Json | null>(null);
  const [histBusy, setHistBusy] = useState(false);
  const [x, setX] = useState<Json | null>(null);
  const [symbol, setSymbol] = useState("");
  const [costEdit, setCostEdit] = useState<Record<string, Json>>({});
  const [costBusy, setCostBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () => {
    api.get<Json>("/api/settings").then(setSettings).catch((e) => setError(String(e)));
    api.get<Json>("/api/watchlist").then(setWatch).catch(() => undefined);
    api.get<Json>("/api/quality").then(setQuality).catch(() => undefined);
    api.get<Json>("/api/history/coverage").then(setCoverage).catch(() => undefined);
    api.get<Json>("/api/x/status").then(setX).catch(() => undefined);
  };

  useEffect(() => {
    load();
  }, []);

  async function updateAlerts(key: string, value: boolean) {
    try {
      const out = await api.put<Json>("/api/settings", { alerts: { [key]: value } });
      setSettings(out);
      notify("Alert setting saved");
    } catch (e) {
      notify(String(e));
    }
  }

  async function updateExecution(mode: string) {
    try {
      const out = await api.put<Json>("/api/settings", { execution: mode });
      setSettings(out);
      notify(mode === "tradingview_paper" ? "TradingView paper mode saved" : "PropDesk paper mode saved");
    } catch (e) {
      notify(String(e));
    }
  }

  async function toggleAi(value: boolean) {
    try {
      const out = await api.put<Json>("/api/settings", { ai_explainer: value });
      setSettings(out);
    } catch (e) {
      notify(String(e));
    }
  }

  async function addSymbol() {
    try {
      await api.put("/api/watchlist", { add: [symbol.toUpperCase()] });
      setSymbol("");
      load();
      notify("Symbol added");
    } catch (e) {
      notify(String(e));
    }
  }

  async function removeSymbol(name: string) {
    try {
      await api.put("/api/watchlist", { remove: [name] });
      load();
    } catch (e) {
      notify(String(e));
    }
  }

  async function collectX() {
    try {
      const out = await api.post<Json>("/api/x/collect", {});
      notify(out.ok ? `Collected ${out.collected} posts` : out.error || "Collection refused");
      load();
    } catch (e) {
      notify(String(e));
    }
  }

  async function collectNews() {
    try {
      const out = await api.post<Json>("/api/news/collect", {});
      notify(`News items saved: ${out.items}`);
    } catch (e) {
      notify(String(e));
    }
  }

  function editCost(row: Json, key: string, value: string | boolean) {
    setCostEdit((current) => ({
      ...current,
      [row.symbol]: { ...(current[row.symbol] || row), [key]: value },
    }));
  }

  async function saveCost(symbolName: string) {
    setCostBusy(symbolName);
    try {
      const row = (settings?.costs || []).find((c: Json) => c.symbol === symbolName) || {};
      const edited = costEdit[symbolName] || row;
      await api.put("/api/settings/costs", {
        symbol: symbolName,
        spread_ticks: Number(edited.spread_ticks),
        slippage_ticks: Number(edited.slippage_ticks),
        commission_mode: String(edited.commission_mode || "per_lot"),
        commission_value: Number(edited.commission_value),
        verified: Boolean(edited.verified),
      });
      notify(Boolean(edited.verified)
        ? `${symbolName} costs saved and marked verified by you.`
        : `${symbolName} costs saved as unverified defaults.`);
      setCostEdit((current) => {
        const copy = { ...current };
        delete copy[symbolName];
        return copy;
      });
      load();
    } catch (e) {
      notify(String(e));
    } finally {
      setCostBusy(null);
    }
  }

  async function downloadHistory() {
    setHistBusy(true);
    try {
      const out = await api.post<Json>("/api/history-all", {});
      if (out.coverage) setCoverage({ coverage: out.coverage });
      const errors = (out.results || []).filter((r: Json) => r.error).length;
      notify(`History download finished for ${out.count} series (${errors} errors).`);
      load();
    } catch (e) {
      notify(String(e));
    } finally {
      setHistBusy(false);
    }
  }

  async function rescanCsv() {
    setHistBusy(true);
    try {
      const out = await api.post<Json>("/api/import/rescan", {});
      notify(out.note || "CSV folder rescanned.");
      load();
    } catch (e) {
      notify(String(e));
    } finally {
      setHistBusy(false);
    }
  }

  if (error) return <ErrorBox error={error} />;
  if (!settings) return <Loading />;

  const budget = x?.budget || settings.x;
  const keys = settings.keys || {};

  return (
    <div className="grid">
      <Card title="How you trade" right={<Badge text={settings.execution?.mode === "tradingview_paper" ? "TRADINGVIEW PAPER" : "PROPDESK PAPER"} />}>
        <div className="form-row">
          <select value={settings.execution?.mode || "tradingview_paper"} onChange={(e) => updateExecution(e.target.value)}>
            <option value="tradingview_paper">TradingView paper trading (recommended for you)</option>
            <option value="propdesk_paper">PropDesk paper account</option>
          </select>
        </div>
        <p className="hint">{settings.execution?.note}</p>
        <ol className="workflow compact">
          {(settings.execution?.workflow || []).map((w: Json) => (
            <li key={w.step}><b>{w.title}</b><span>{w.detail}</span></li>
          ))}
        </ol>
        <p className="hint">
          TradingView has no public paper-trading API. You enter each fill by hand on the signal card.
          That is why there is no account link and no order code in PropDesk.
        </p>
      </Card>

      <div className="two-col">
        <Card title="Watchlist">
          <p className="hint">
            The scanner and refresh loop use this list. To add a symbol the feeds support, put its
            specification in <code>symbols.yaml</code> first.
          </p>
          <div className="form-row">
            <input placeholder="Symbol, e.g. BTC" value={symbol} onChange={(e) => setSymbol(e.target.value)} />
            <button className="btn" onClick={addSymbol}>Add</button>
          </div>
          <div className="chips">
            {(watch?.symbols || []).map((s: Json) => (
              <span key={s.name} className="chip">
                {s.name} <Badge text={s.health?.status || "WAITING"} />
                <button className="x" onClick={() => removeSymbol(s.name)} title="Remove from watchlist">×</button>
              </span>
            ))}
          </div>
        </Card>

        <Card title="API keys and data sources">
          <ul className="facts">
            {Object.entries(keys).map(([k, v]) => (
              <li key={k}>
                <span>{k}</span>
                <b className={v ? "pos" : "muted"}>{v ? "set" : "not set"}</b>
              </li>
            ))}
          </ul>
          <p className="hint">
            Keys are read from <code>.env</code> and never sent to the browser. Crypto works without a
            key. MetaTrader 5 is used automatically when its terminal is running on Windows.
          </p>
          <div className="inline gap">
            <button className="btn" onClick={collectNews}>Collect news now</button>
            <a className="btn ghost" href="/api/quality" target="_blank" rel="noreferrer">Data quality JSON</a>
          </div>
        </Card>
      </div>

      <div className="two-col">
        <Card title="Alerts">
          <Toggle
            label="Sound and browser alerts"
            checked={!!settings.alerts?.sound_enabled}
            onChange={(v) => updateAlerts("sound_enabled", v)}
          />
          <Toggle
            label="Telegram (needs token and chat id in .env)"
            checked={!!settings.alerts?.telegram_enabled}
            onChange={(v) => updateAlerts("telegram_enabled", v)}
            disabled={!keys.TELEGRAM_BOT_TOKEN}
          />
          <Toggle
            label="Discord webhook (needs URL in .env)"
            checked={!!settings.alerts?.discord_enabled}
            onChange={(v) => updateAlerts("discord_enabled", v)}
            disabled={!keys.DISCORD_WEBHOOK_URL}
          />
          <p className="hint">
            Alerts never place trades. They only tell you that a signal card changed status.
          </p>
          <h4>Optional AI explainer</h4>
          <Toggle
            label="Enable AI explainer (off by default)"
            checked={!!settings.ai_explainer_enabled}
            onChange={toggleAi}
          />
          <p className="hint">
            When on, it can only rephrase computed values. It can never create or change a signal.
          </p>
        </Card>

        <Card title="X (Twitter) budget" right={<button className="btn" onClick={collectX}>Collect</button>}>
          <div className="facts">
            <span>Status</span><b>{budget?.enabled ? "enabled" : "off (optional)"}</b>
            <span>Spent this month</span><b>{money(budget?.spent_usd)} of {money(budget?.monthly_budget_usd)}</b>
            <span>Posts this month</span><b>{budget?.posts_this_month}</b>
            <span>Posts today</span><b>{budget?.today_posts} / {budget?.daily_cap}</b>
          </div>
          <Meter
            label="Monthly budget used"
            value={budget?.spent_usd || 0}
            max={Math.max(1, budget?.monthly_budget_usd || 25)}
            tone={(budget?.spent_usd || 0) > (budget?.monthly_budget_usd || 25) * 0.8 ? "bad" : "ok"}
          />
          <p className="hint">
            $0.005 per post read. Collection stops at the monthly budget and the daily cap. X measures are{" "}
            {x?.summary?.label || "NOT YET PROVEN"} and are display-only.
          </p>
        </Card>
      </div>

      <Card title="Trading costs per symbol">
        <p className="hint">
          These numbers are used by the backtest and validation gate for <Term>Spread</Term>,{" "}
          <Term>Slippage</Term> and commission. <b>UNVERIFIED DEFAULT</b> means the number was not
          confirmed with your broker. Replace it with your real numbers and press Save. Tick
          <b>Verified by me</b> only after you check these numbers with your broker. Crypto uses
          about 0.1% per side. Stocks use a commission per share. Costs are charged on entry and exit.
          Each gate run also does a stress run with costs x1.5 and shows on Validation whether
          strategy D survives it.
        </p>
        <p className="hint">{settings.costs_note}</p>
        <div className="table-wrap" style={{ maxHeight: 420, overflowY: "auto" }}>
          <table>
            <thead>
              <tr>
                <th>Symbol</th><th>Market</th><th>Spread ticks</th><th>Slippage ticks</th>
                <th>Commission mode</th><th>Commission value</th><th>Verified by me</th><th>Label</th><th>Action</th>
              </tr>
            </thead>
            <tbody>
              {(settings.costs || []).map((row: Json) => {
                const e = costEdit[row.symbol] || row;
                return (
                  <tr key={row.symbol}>
                    <td><b>{row.symbol}</b></td>
                    <td>{row.market}</td>
                    <td>
                      <input style={{ width: 70 }} type="number" min="0" value={e.spread_ticks}
                             onChange={(ev) => editCost(row, "spread_ticks", ev.target.value)} />
                    </td>
                    <td>
                      <input style={{ width: 70 }} type="number" min="0" value={e.slippage_ticks}
                             onChange={(ev) => editCost(row, "slippage_ticks", ev.target.value)} />
                    </td>
                    <td>
                      <select value={e.commission_mode}
                              onChange={(ev) => editCost(row, "commission_mode", ev.target.value)}>
                        <option value="per_lot">per lot (per side)</option>
                        <option value="percent">percent (per side)</option>
                        <option value="fixed">fixed per trade</option>
                      </select>
                    </td>
                    <td>
                      <input style={{ width: 80 }} type="number" step="0.01" min="0" value={e.commission_value}
                             onChange={(ev) => editCost(row, "commission_value", ev.target.value)} />
                    </td>
                    <td>
                      <label className="inline" title="Tick only after you check the numbers with your broker">
                        <input type="checkbox" checked={!!e.verified}
                               onChange={(ev) => editCost(row, "verified", ev.target.checked)} />
                        Verified by me
                      </label>
                    </td>
                    <td>
                      <Badge text={row.label || (row.verified ? "YOUR NUMBERS" : "UNVERIFIED DEFAULT")}
                             tone={row.verified ? "ok" : "warn"} />
                    </td>
                    <td>
                      <button className="btn small" onClick={() => saveCost(row.symbol)}
                              disabled={costBusy === row.symbol}>
                        {costBusy === row.symbol ? "Saving…" : "Save"}
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>

      <Card
        title="History coverage"
        right={
          <div className="toolbar">
            <button className="btn ghost" onClick={rescanCsv} disabled={histBusy}>
              Rescan CSV files
            </button>
            <button className="btn" onClick={downloadHistory} disabled={histBusy}>
              {histBusy ? "Working…" : "Download history (all symbols)"}
            </button>
          </div>
        }
      >
        <p className="hint">
          Years of stored history per symbol and timeframe. Crypto H1 now allows up to 200,000
          candles (about 22 years), lifted from 50,001. FX, metals, oil and indices can use the free
          Dukascopy history for 10+ years on H1 and D1; review Dukascopy terms before commercial use
          (personal use). Free Yahoo H1 stops at 2 years. Gaps are reported, never filled. You can
          also connect MetaTrader 5 or put SYMBOL_H1.csv files in <code>data/import</code>, then
          press Rescan CSV files.
        </p>
        {coverage?.note && <p className="hint">{coverage.note}</p>}
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Symbol</th><th>Market</th><th>TF</th><th>Rows</th><th>First</th>
                <th>Last</th><th>Years</th><th>5+ years</th><th>Source</th>
              </tr>
            </thead>
            <tbody>
              {(coverage?.coverage || []).map((r: Json, i: number) => (
                <tr key={i}>
                  <td><b>{r.symbol}</b></td>
                  <td>{r.market}</td>
                  <td>{r.timeframe}</td>
                  <td>{r.rows}</td>
                  <td>{r.first ? dubaiDate(r.first) : "—"}</td>
                  <td>{r.last ? dubaiTime(r.last) : "—"}</td>
                  <td>{fmt(r.years, 2)}</td>
                  <td>
                    <Badge text={r.five_years ? "YES" : "NO"} tone={r.five_years ? "ok" : "muted"} />
                  </td>
                  <td className="small">{r.source || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title="Data quality report">
        <p className="hint">
          Gaps are reported, never filled. A series built from more than one source is labelled.
        </p>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Symbol</th><th>TF</th><th>Source</th><th>Rows</th><th>First</th><th>Last</th>
                <th>Gaps</th><th>Issues</th>
              </tr>
            </thead>
            <tbody>
              {(quality?.reports || []).map((r: Json, i: number) => (
                <tr key={i}>
                  <td>{r.symbol}</td>
                  <td>{r.timeframe}</td>
                  <td>{r.source || "—"}{r.combined_sources ? " (combined)" : ""}</td>
                  <td>{r.rows}</td>
                  <td>{r.first ? dubaiDate(r.first) : "—"}</td>
                  <td>{r.last ? dubaiTime(r.last) : "—"}</td>
                  <td>{r.gap_count}</td>
                  <td className="muted small">{(r.issues || []).join(" ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title="Security">
        <ul className="bullets">
          <li>The server binds to 127.0.0.1 only and checks the Host and Origin headers.</li>
          <li>Keys stay on this computer, are redacted from errors, and are never sent to the browser.</li>
          <li>There is no order-placing code anywhere in PropDesk. A test fails if one appears.</li>
          <li>All inputs are validated with Pydantic and strict symbol and timeframe checks.</li>
          <li>Run <code>pip-audit</code> and <code>npm audit</code> after installing to review dependencies.</li>
        </ul>
        <p className="hint">
          Broker data terminals should use an investor (read-only) password where the broker supports it.
        </p>
      </Card>
    </div>
  );
}
