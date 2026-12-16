import React, { useEffect, useMemo, useState } from "react";
import { api, fmt, Json, money } from "../api";
import { Badge, Card, ErrorBox, Loading } from "../Bits";

export default function Research({ notify }: { notify?: (m: string) => void }) {
  const [symbols, setSymbols] = useState<string[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [limit, setLimit] = useState(12000);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<Json | null>(null);

  useEffect(() => {
    api
      .get<Json>("/api/watchlist")
      .then((d) => {
        const names = (d.symbols || []).map((s: Json) => s.name as string);
        setSymbols(names);
        const crypto = names.filter((n: string) => ["BTC", "ETH", "SOL", "BNB", "XRP"].includes(n));
        setSelected(crypto.length ? crypto : names.slice(0, 1));
      })
      .catch((e) => setError(String(e)));
  }, []);

  function toggle(name: string) {
    setSelected((cur) =>
      cur.includes(name) ? cur.filter((s) => s !== name) : [...cur, name]
    );
  }

  async function run() {
    if (!selected.length) {
      setError("Choose at least one symbol.");
      return;
    }
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const out = await api.post<Json>("/api/research", { symbols: selected, limit });
      setResult(out);
      notify?.(`Research finished: ${out.rows?.length || 0} study runs.`);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  const variantSummary = useMemo(() => {
    const rows = result?.rows || [];
    const map = new Map<string, Json>();
    for (const r of rows) {
      const item =
        map.get(r.variant) ||
        { variant: r.variant, name: r.name, symbols: 0, passes: 0 };
      item.symbols += 1;
      if (r.meets_thresholds) item.passes += 1;
      map.set(r.variant, item);
    }
    return Array.from(map.values());
  }, [result]);

  const baselinePasses = result?.summary?.baseline_passes ?? 0;

  return (
    <div className="grid">
      <Card
        title="Strategy research (study only)"
        right={
          <div className="toolbar">
            <select value={limit} onChange={(e) => setLimit(Number(e.target.value))}>
              <option value={4000}>4000 candles</option>
              <option value={12000}>12000 candles</option>
              <option value={20000}>20000 candles</option>
              <option value={50000}>All stored (up to 50000)</option>
            </select>
            <button className="btn" onClick={run} disabled={busy || !selected.length}>
              {busy ? "Running study…" : "Run research"}
            </button>
          </div>
        }
      >
        <p className="hint">
          Test parameter and filter changes side by side: drop strategy C, test A or B alone, add an
          ATR trailing stop, move TP2 to 4R, require ADX 25 on entries, or make B need the H4 trend.
          All runs use the same 70/30 split and costs. Every row is STUDY ONLY. No threshold changes
          and no saved gate result changes.
        </p>
        <div className="chips">
          {symbols.map((name) => (
            <label key={name} className="chip">
              <input
                type="checkbox"
                checked={selected.includes(name)}
                onChange={() => toggle(name)}
              />{" "}
              {name}
            </label>
          ))}
        </div>
        <p className="hint">
          The candle limit applies here. A larger limit is slower. Use this page for study, then
          promote a change only when the default ALL gate run in the Backtest lab passes on more
          symbols with the longest stored H1.
        </p>
        {error && <ErrorBox error={error} />}
        {busy && <Loading text="Running study-only variants. This can take a minute…" />}
        {result && (
          <>
            <div className="notice">
              STUDY ONLY. {result.note} Limit used: {result.limit} candles per symbol.
            </div>
            {result.errors?.length > 0 && (
              <ErrorBox
                error={result.errors
                  .map((e: Json) => `${e.symbol}: ${e.error}`)
                  .join("; ")}
              />
            )}
            <h4>Variant summary (how many symbols meet the study thresholds)</h4>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Variant</th>
                    <th>Symbols tested</th>
                    <th>Meets study thresholds</th>
                    <th>Baseline passes</th>
                  </tr>
                </thead>
                <tbody>
                  {variantSummary.map((v: Json) => (
                    <tr key={v.variant}>
                      <td>
                        {v.name}
                        <div className="muted small">{v.variant}</div>
                      </td>
                      <td>{v.symbols}</td>
                      <td className={v.passes > baselinePasses && v.variant !== "baseline_all" ? "pos" : ""}>
                        {v.passes} / {v.symbols}
                      </td>
                      <td>{baselinePasses}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="hint">
              Meeting the study thresholds is not a gate pass. A promoted change must pass the
              normal default ALL gate run before it can make signals ACTIONABLE.
            </p>

            <h4>All study runs</h4>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Symbol</th>
                    <th>Variant</th>
                    <th>Strategy</th>
                    <th>OOS trades</th>
                    <th>OOS expectancy</th>
                    <th>OOS profit factor</th>
                    <th>OOS win rate</th>
                    <th>All trades</th>
                    <th>Max drawdown</th>
                    <th>Net P&L</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {(result.rows || []).map((r: Json, i: number) => (
                    <tr key={i}>
                      <td><b>{r.symbol}</b></td>
                      <td>
                        {r.name}
                        <div className="muted small">{r.variant}</div>
                      </td>
                      <td>{r.strategy}</td>
                      <td>{r.out_of_sample_trades}</td>
                      <td className={r.out_of_sample_expectancy_r >= 0 ? "pos" : "neg"}>
                        {fmt(r.out_of_sample_expectancy_r, 2)}R
                      </td>
                      <td>{fmt(r.out_of_sample_profit_factor, 2)}</td>
                      <td>{fmt((r.out_of_sample_win_rate || 0) * 100, 1)}%</td>
                      <td>{r.trades}</td>
                      <td>{fmt(r.max_drawdown_r, 2)}R</td>
                      <td className={r.net_pnl >= 0 ? "pos" : "neg"}>{money(r.net_pnl)}</td>
                      <td>
                        <Badge text="STUDY ONLY" tone="muted" />
                        {r.meets_thresholds && (
                          <div className="pos small">meets study thresholds</div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
        {!result && !busy && (
          <p className="muted">
            Pick symbols and run the study. Use 5+ year history (crypto H1) for stronger evidence.
          </p>
        )}
      </Card>
    </div>
  );
}
