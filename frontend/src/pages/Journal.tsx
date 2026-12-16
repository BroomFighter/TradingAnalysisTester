import React, { useEffect, useState } from "react";
import { api, dubaiDate, dubaiTime, Json, money } from "../api";
import { Card, ErrorBox, Loading, RValue, Term } from "../Bits";
import { rMeaning, usePlain } from "../plain";

export default function Journal() {
  const { riskCash } = usePlain();
  const [data, setData] = useState<Json | null>(null);
  const [paper, setPaper] = useState<Json | null>(null);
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
