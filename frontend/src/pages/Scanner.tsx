import React, { useEffect, useMemo, useState } from "react";
import { api, Json, pct, price } from "../api";
import { Badge, Card, Dot, ErrorBox, Loading } from "../Bits";

const MARKETS = ["all", "forex", "metals", "energy", "indices", "crypto", "stocks"];

export default function Scanner({ go }: { go: (p: string, s?: string) => void }) {
  const [data, setData] = useState<Json | null>(null);
  const [market, setMarket] = useState("all");
  const [search, setSearch] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<Json>("/api/scan")
        .then((d) => alive && setData(d))
        .catch((e) => alive && setError(String(e)));
    load();
    const t = setInterval(load, 20000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  const rows = useMemo(() => {
    if (!data) return [];
    const signalBy = new Map<string, Json[]>();
    for (const s of data.signals || []) {
      const list = signalBy.get(s.symbol) || [];
      list.push(s);
      signalBy.set(s.symbol, list);
    }
    return (data.symbols || [])
      .filter((s: Json) => market === "all" || s.market === market)
      .filter((s: Json) => !search || s.symbol.includes(search.toUpperCase()))
      .map((s: Json) => ({
        ...s,
        signals: signalBy.get(s.symbol) || [],
        noTrade: data.no_trade?.[s.symbol],
      }));
  }, [data, market, search]);

  if (error) return <ErrorBox error={error} />;
  if (!data) return <Loading />;

  return (
    <div className="grid">
      <Card
        title="Scanner"
        right={
          <div className="toolbar">
            <input
              placeholder="Search symbol"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <select value={market} onChange={(e) => setMarket(e.target.value)}>
              {MARKETS.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </div>
        }
      >
        <p className="hint">
          Every symbol is always shown. NO TRADE is a normal result and always gives a reason. Signals
          use closed candles only; stale feeds are suspended.
        </p>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Symbol</th>
                <th>Last</th>
                <th>H1 change</th>
                <th>Market state</th>
                <th>Data</th>
                <th>Bias</th>
                <th>Signal / reason</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row: Json) => {
                const sig = row.signals[0];
                return (
                  <tr key={row.symbol} className="clickable" onClick={() => go("analysis", row.symbol)}>
                    <td>
                      <b>{row.symbol}</b>
                      <span className="muted small"> {row.market}</span>
                    </td>
                    <td>{price(row.last)}</td>
                    <td className={row.change_pct_h1 >= 0 ? "pos" : "neg"}>{pct(row.change_pct_h1)}</td>
                    <td>
                      <Badge text={row.state?.state || "UNKNOWN"} />
                    </td>
                    <td>
                      <span className="inline">
                        <Dot status={row.health?.status} /> {row.health?.status}
                      </span>
                    </td>
                    <td>{row.state?.h4_state || row.state?.state}</td>
                    <td>
                      {sig ? (
                        <span className="inline gap">
                          <Badge text={sig.status} />
                          {sig.direction} · {sig.strategy_name} · {sig.score}
                        </span>
                      ) : (
                        <span className="muted">{row.noTrade?.reason || "NO TRADE: waiting for scan."}</span>
                      )}
                    </td>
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
