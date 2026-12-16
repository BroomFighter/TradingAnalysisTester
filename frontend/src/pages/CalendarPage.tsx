import React, { useEffect, useState } from "react";
import { api, dubaiClock, dubaiWeekday, Json } from "../api";
import { Badge, Card, ErrorBox, Loading } from "../Bits";

export default function CalendarPage() {
  const [data, setData] = useState<Json | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () =>
    api.get<Json>("/api/calendar?hours=168").then(setData).catch((e) => setError(String(e)));

  useEffect(() => {
    load();
  }, []);

  async function refresh() {
    setBusy(true);
    try {
      await api.post("/api/calendar/refresh", {});
      await load();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  if (error) return <ErrorBox error={error} />;
  if (!data) return <Loading />;

  const events = data.events || [];
  const byDay: Record<string, Json[]> = {};
  for (const e of events) {
    const key = dubaiWeekday(e.time);
    (byDay[key] = byDay[key] || []).push(e);
  }

  return (
    <div className="grid">
      <Card
        title="Economic calendar"
        right={<button className="btn" onClick={refresh} disabled={busy}>{busy ? "Refreshing…" : "Refresh feed"}</button>}
      >
        <p className="hint">
          ForexFactory weekly feed (forecast and previous only). Times are shown in Dubai time. When the
          calendar is unavailable, signals for FX, metals and indices are blocked.
        </p>
        {!data.available && (
          <div className="notice bad">
            Calendar unavailable: {data.error || "no data"}. FX, metals and index signals are blocked by
            default.
          </div>
        )}
        {Object.entries(byDay).map(([day, list]) => (
          <section key={day} className="calendar-day">
            <h3>{day}</h3>
            <table>
              <thead>
                <tr>
                  <th>Time (Dubai)</th>
                  <th>Event</th>
                  <th>Country</th>
                  <th>Impact</th>
                  <th>Forecast</th>
                  <th>Previous</th>
                </tr>
              </thead>
              <tbody>
                {list.map((e: Json, i: number) => (
                  <tr key={i} className={e.impact === "High" ? "high-impact" : ""}>
                    <td title={e.time_dubai || ""}>{dubaiClock(e.time)} Dubai</td>
                    <td>{e.title}</td>
                    <td>{e.country}</td>
                    <td><Badge text={e.impact} tone={e.impact === "High" ? "bad" : e.impact === "Medium" ? "warn" : "muted"} /></td>
                    <td>{e.forecast || "—"}</td>
                    <td>{e.previous || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        ))}
        {!events.length && !data.available === false && <p className="muted">No events in the window.</p>}
      </Card>
    </div>
  );
}
