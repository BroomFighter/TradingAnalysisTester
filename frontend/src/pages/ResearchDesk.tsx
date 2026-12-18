import React, { useEffect, useMemo, useState } from "react";
import { api, dubaiTime, Json } from "../api";
import { Badge, Card, ErrorBox, Loading } from "../Bits";

function Cited({ text, sources }: { text: string; sources: Json[] }) {
  const parts = String(text || "").split(/(\[\d+\])/g);
  return (
    <>
      {parts.map((part, index) => {
        const match = part.match(/^\[(\d+)\]$/);
        if (!match) return <React.Fragment key={index}>{part}</React.Fragment>;
        const id = Number(match[1]);
        const source = (sources || []).find((s: Json) => Number(s.id) === id);
        const title = source
          ? `${source.tool}: ${source.query} — ${source.origin} (as of ${String(source.as_of || "").slice(0, 16).replace("T", " ")} UTC)`
          : `Source ${id}`;
        return (
          <sup key={index} className="cite" title={title}>
            [{id}]
          </sup>
        );
      })}
    </>
  );
}

function DataTable({ table }: { table: Json }) {
  if (!table || !table.columns?.length) return null;
  return (
    <div className="research-table">
      {table.title && <div className="small muted">{table.title}</div>}
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              {(table.columns || []).map((c: string, i: number) => (
                <th key={i}>{c}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {(table.rows || []).map((row: any[], r: number) => (
              <tr key={r}>
                {row.map((cell, c) => (
                  <td key={c}>{String(cell ?? "—")}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function SectionBlock({ section, sources }: { section: Json; sources: Json[] }) {
  return (
    <div className="research-section">
      <h4>{section.heading}</h4>
      <p>
        <Cited text={section.body || ""} sources={sources} />
      </p>
      {section.bullets?.length > 0 && (
        <ul className="bullets">
          {section.bullets.map((b: string, i: number) => (
            <li key={i}>
              <Cited text={b} sources={sources} />
            </li>
          ))}
        </ul>
      )}
      {section.table && <DataTable table={section.table} />}
    </div>
  );
}

export default function ResearchDesk({ notify }: { notify?: (m: string) => void }) {
  const [catalog, setCatalog] = useState<Json | null>(null);
  const [symbols, setSymbols] = useState<string[]>([]);
  const [skillId, setSkillId] = useState("full-analysis");
  const [mode, setMode] = useState<"auto" | "plan">("auto");
  const [selected, setSelected] = useState<string[]>(["BTC"]);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [plan, setPlan] = useState<Json | null>(null);
  const [result, setResult] = useState<Json | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sessions, setSessions] = useState<Json[]>([]);
  const [sessionQuery, setSessionQuery] = useState("");
  const [memory, setMemory] = useState<Json[]>([]);
  const [memoNote, setMemoNote] = useState("");
  const [followUpId, setFollowUpId] = useState<number | null>(null);
  const [showCatalog, setShowCatalog] = useState(false);

  const loadSessions = (q = sessionQuery) =>
    api
      .get<Json>(`/api/research-desk/sessions?q=${encodeURIComponent(q)}`)
      .then((d) => setSessions(d.sessions || []))
      .catch(() => undefined);

  const loadMemory = () =>
    api
      .get<Json>("/api/research-desk/memory")
      .then((d) => setMemory(d.memory || []))
      .catch(() => undefined);

  useEffect(() => {
    api
      .get<Json>("/api/research-desk/catalog")
      .then(setCatalog)
      .catch((e) => setError(String(e)));
    api
      .get<Json>("/api/watchlist")
      .then((d) => {
        const names = (d.symbols || []).map((s: Json) => s.name as string);
        setSymbols(names);
        if (names.length && !names.includes("BTC")) setSelected([names[0]]);
      })
      .catch((e) => setError(String(e)));
    loadSessions("");
    loadMemory();
  }, []);

  const skill = useMemo(
    () => (catalog?.skills || []).find((s: Json) => s.id === skillId) || null,
    [catalog, skillId]
  );

  const skillGroups = useMemo(() => {
    const groups = new Map<string, Json[]>();
    for (const s of catalog?.skills || []) {
      const key = s.group || "Other";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key)!.push(s);
    }
    return Array.from(groups.entries());
  }, [catalog]);

  function changeSkill(nextId: string) {
    setSkillId(nextId);
    setPlan(null);
    const next = (catalog?.skills || []).find((s: Json) => s.id === nextId);
    if (!next) return;
    if (!next.multi && selected.length > 1) {
      setSelected([selected[0]]);
    } else if (next.multi) {
      const min = Number(next.min_symbols || 1);
      if (selected.length < min) {
        const pick = symbols.filter((s) => !selected.includes(s)).slice(0, min - selected.length);
        setSelected([...selected, ...pick]);
      }
    }
  }

  function pickSymbol(sym: string) {
    if (!skill?.multi) {
      setSelected([sym]);
      return;
    }
    const min = Number(skill.min_symbols || 1);
    const max = Number(skill.max_symbols || 5);
    if (selected.includes(sym)) {
      if (selected.length <= min) {
        notify?.(`${skill.label} needs at least ${min} symbol(s).`);
        return;
      }
      setSelected(selected.filter((s) => s !== sym));
    } else {
      if (selected.length >= max) {
        notify?.(`${skill.label} takes at most ${max} symbols.`);
        return;
      }
      setSelected([...selected, sym]);
    }
  }

  function validateForm(): string | null {
    if (!skill) return "Choose a skill.";
    if (!selected.length) return "Choose at least one symbol.";
    if (selected.length < Number(skill.min_symbols || 1)) {
      return `${skill.label} needs at least ${skill.min_symbols} symbols.`;
    }
    if (selected.length > Number(skill.max_symbols || 1)) {
      return `${skill.label} takes at most ${skill.max_symbols} symbols.`;
    }
    return null;
  }

  async function makePlan() {
    const problem = validateForm();
    if (problem) {
      setError(problem);
      return;
    }
    setBusy("plan");
    setError(null);
    setPlan(null);
    setResult(null);
    try {
      const out = await api.post<Json>("/api/research-desk/plan", {
        skill: skillId,
        symbols: selected,
        question,
        parent_id: followUpId,
      });
      setPlan(out.plan);
      notify?.("Plan ready. Review it, then press Run plan.");
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  }

  async function execute() {
    const problem = validateForm();
    if (problem) {
      setError(problem);
      return;
    }
    setBusy("run");
    setError(null);
    try {
      const out = await api.post<Json>("/api/research-desk/run", {
        skill: skillId,
        symbols: selected,
        question,
        parent_id: followUpId,
      });
      setResult(out);
      setPlan(null);
      setMemoNote("");
      notify?.(`Research finished and saved as session #${out.id}.`);
      await loadSessions();
      await loadMemory();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  }

  async function openSession(id: number) {
    setError(null);
    try {
      const out = await api.get<Json>(`/api/research-desk/sessions/${id}`);
      setResult(out);
      setPlan(null);
      setSkillId(out.skill);
      setSelected(out.symbols || [out.symbol]);
      setQuestion(out.question || "");
      setFollowUpId(null);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) {
      setError(String(e));
    }
  }

  async function startFollowUp(id: number) {
    setError(null);
    try {
      const out = await api.get<Json>(`/api/research-desk/sessions/${id}`);
      setResult(out);
      setPlan(null);
      setSkillId(out.skill);
      setSelected(out.symbols || [out.symbol]);
      setQuestion("");
      setFollowUpId(id);
      notify?.(`Follow-up to session #${id}. Add a question and run the desk again.`);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) {
      setError(String(e));
    }
  }

  async function deleteSession(id: number) {
    if (!window.confirm(`Delete research session #${id}? This cannot be undone.`)) return;
    try {
      await api.del(`/api/research-desk/sessions/${id}`);
      if (result?.id === id) setResult(null);
      if (followUpId === id) setFollowUpId(null);
      await loadSessions();
      notify?.(`Research session #${id} deleted.`);
    } catch (e) {
      setError(String(e));
    }
  }

  async function saveMemory() {
    if (!result) return;
    try {
      await api.post("/api/research-desk/memory", {
        symbol: result.symbol,
        view: result.view?.label || "",
        note: memoNote.trim() || result.question || result.view?.label || "",
        session_id: result.id,
      });
      setMemoNote("");
      await loadMemory();
      notify?.(`View saved to memory for ${result.symbol}.`);
    } catch (e) {
      setError(String(e));
    }
  }

  async function deleteMemory(id: number) {
    try {
      await api.del(`/api/research-desk/memory/${id}`);
      await loadMemory();
    } catch (e) {
      setError(String(e));
    }
  }

  async function copyMarkdown() {
    if (!result?.id) return;
    try {
      const text = await api.get<string>(`/api/research-desk/sessions/${result.id}/export.md`);
      await navigator.clipboard.writeText(text);
      notify?.("Report copied as Markdown.");
    } catch (e) {
      notify?.("Copy failed. Use Download .md instead.");
    }
  }

  const sources = result?.sources || [];
  const busyRun = busy === "run";
  const busyPlan = busy === "plan";

  return (
    <div className="grid">
      <Card
        className="no-print"
        title="New research · TradingAgents-style desk"
        right={
          <div className="toolbar">
            <button className="btn ghost small" onClick={() => setShowCatalog((v) => !v)}>
              {showCatalog ? "Hide agents" : "Agents & skills"}
            </button>
          </div>
        }
      >
        <p className="hint">
          Four specialist roles, ten research skills, plan or auto mode, numbered sources, saved
          sessions, memory and exports. It runs locally on stored PropDesk data with no model key.
          It never changes a signal or the validation gate.
        </p>

        {!catalog && !error && <Loading text="Loading the research desk…" />}
        {catalog && (
          <>
            <div className="form-grid research-controls">
              <label>
                Skill
                <select value={skillId} onChange={(e) => changeSkill(e.target.value)}>
                  {skillGroups.map(([group, items]) => (
                    <optgroup key={group} label={group}>
                      {items.map((s: Json) => (
                        <option key={s.id} value={s.id}>
                          {s.label}
                          {s.source === "custom" ? " (custom)" : ""}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </label>

              {skill?.multi ? (
                <div>
                  <div className="small muted">
                    Symbols ({selected.length}/{skill.max_symbols}; min {skill.min_symbols})
                  </div>
                  <div className="chips">
                    {symbols.map((name) => (
                      <label key={name} className="chip">
                        <input
                          type="checkbox"
                          checked={selected.includes(name)}
                          onChange={() => pickSymbol(name)}
                        />
                        {name}
                      </label>
                    ))}
                  </div>
                </div>
              ) : (
                <label>
                  Symbol
                  <select
                    value={selected[0] || ""}
                    onChange={(e) => setSelected([e.target.value])}
                  >
                    {symbols.map((name) => (
                      <option key={name} value={name}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
              )}

              <label>
                Mode
                <div className="segmented">
                  <button
                    type="button"
                    className={mode === "auto" ? "active" : ""}
                    onClick={() => setMode("auto")}
                  >
                    Auto: run now
                  </button>
                  <button
                    type="button"
                    className={mode === "plan" ? "active" : ""}
                    onClick={() => setMode("plan")}
                  >
                    Plan first
                  </button>
                </div>
              </label>
            </div>

            <label className="research-question">
              <span className="small muted">Question (optional)</span>
              <textarea
                rows={2}
                maxLength={1000}
                placeholder="Example: What is the main risk to the current trend, and what level would change the view?"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
              />
            </label>

            {skill && (
              <p className="hint">
                <b>{skill.label}:</b> {skill.description}
              </p>
            )}
            {followUpId && (
              <div className="notice">
                Follow-up to session #{followUpId}.{" "}
                <button className="linkish small" onClick={() => setFollowUpId(null)}>
                  Clear follow-up
                </button>
              </div>
            )}

            <div className="toolbar research-run-row">
              {mode === "plan" ? (
                <button className="btn" onClick={makePlan} disabled={!!busy}>
                  {busyPlan ? "Planning…" : "Make plan"}
                </button>
              ) : (
                <button className="btn" onClick={execute} disabled={!!busy}>
                  {busyRun ? "Researching…" : "Run research"}
                </button>
              )}
              {result && mode === "plan" && (
                <button className="btn ghost" onClick={execute} disabled={!!busy}>
                  {busyRun ? "Running plan…" : "Run plan"}
                </button>
              )}
              <span className="hint">
                {skill?.multi
                  ? `Select ${skill.min_symbols}–${skill.max_symbols} symbols.`
                  : "One symbol per run."}
              </span>
            </div>

            {showCatalog && catalog && (
              <div className="research-catalog">
                <h4>Agents</h4>
                <div className="catalog-grid">
                  {(catalog.agents || []).map((a: Json) => (
                    <div key={a.id} className="catalog-item">
                      <b>{a.label}</b>{" "}
                      <span className="muted small">
                        {a.id} · {a.source}
                      </span>
                      <div className="hint">{a.description}</div>
                    </div>
                  ))}
                </div>
                <h4>Skills not connected</h4>
                <p className="hint">
                  {(catalog.unavailable_skills || []).map((s: Json) => s.label).join(", ")}.{" "}
                  {catalog.unavailable_skills?.[0]?.reason}
                </p>
                <p className="hint">{catalog.custom_paths?.note}</p>
              </div>
            )}
          </>
        )}
      </Card>

      {error && <ErrorBox error={error} />}
      {busy === "run" && <Loading text="Specialist agents are reading stored data and building sources…" />}

      {plan && (
        <Card
          className="no-print"
          title="Research plan"
          right={
            <div className="toolbar">
              <button className="btn small" onClick={execute} disabled={!!busy}>
                {busyRun ? "Running…" : "Run plan"}
              </button>
              <button className="btn ghost small" onClick={() => setPlan(null)}>
                Close
              </button>
            </div>
          }
        >
          <div className="notice">{plan.follow_up_note || plan.data_policy || "Plan only."}</div>
          <p>
            <b>{plan.title}</b>
          </p>
          <p className="hint">{plan.question}</p>
          <h4>Method</h4>
          <p>{plan.method}</p>
          <h4>Steps</h4>
          <ol className="workflow">
            {(plan.steps || []).map((s: Json) => (
              <li key={s.step}>
                <b>{s.title}</b>
                <span>{s.detail}</span>
              </li>
            ))}
          </ol>
          <h4>Agents briefed</h4>
          <div className="facts wide">
            {(plan.agents || []).map((a: Json) => (
              <React.Fragment key={a.agent}>
                <span>{a.label}</span>
                <b>
                  {a.brief}{" "}
                  <span className="muted small">Tools: {(a.tools || []).join(", ")}</span>
                </b>
              </React.Fragment>
            ))}
          </div>
        </Card>
      )}

      <div className="two-col research-layout">
        <div className="stack research-print-area">
          {result && (
            <>
              <Card
                title={result.title}
                right={
                  <div className="toolbar no-print">
                    <button className="btn ghost small" onClick={copyMarkdown}>
                      Copy Markdown
                    </button>
                    <a
                      className="btn ghost small"
                      href={`/api/research-desk/sessions/${result.id}/export.md`}
                      download
                    >
                      Download .md
                    </a>
                    <button className="btn ghost small" onClick={() => window.print()}>
                      Print / Save PDF
                    </button>
                  </div>
                }
              >
                <div className="research-meta">
                  <Badge text={result.view?.label || "Research"} tone={result.view?.tone} />
                  <Badge text={`Tilt: ${result.view?.tilt || "—"}`} tone="muted" />
                  <Badge
                    text={`Gate: ${result.gate?.status || "UNKNOWN"}`}
                    tone={result.gate?.status === "VALIDATED" ? "ok" : "warn"}
                  />
                  {result.id && <span className="muted small">Session #{result.id}</span>}
                  <span className="muted small">{result.skill_label}</span>
                  <span className="muted small">{dubaiTime(result.created_at)}</span>
                  <span className="muted small">{result.engine}</span>
                </div>
                <p className="research-summary">
                  <Cited text={result.view?.summary || ""} sources={sources} />
                </p>
                {result.question && (
                  <p className="hint">
                    <b>Question:</b> {result.question}
                  </p>
                )}
                {result.parent_summary && (
                  <p className="hint">
                    Follow-up to session #{result.parent_summary.id}:{" "}
                    {result.parent_summary.title}. Prior view: {result.parent_summary.view || "—"}.
                  </p>
                )}
                <div className="notice">{result.disclaimer}</div>
                <div className="research-remember no-print">
                  <input
                    placeholder="Memory note (optional)"
                    maxLength={500}
                    value={memoNote}
                    onChange={(e) => setMemoNote(e.target.value)}
                  />
                  <button className="btn ghost small" onClick={saveMemory}>
                    Remember this view
                  </button>
                </div>
              </Card>

              <Card title="Research answer">
                {(result.answer?.sections || []).map((section: Json, i: number) => (
                  <SectionBlock key={i} section={section} sources={sources} />
                ))}
                {(result.answer?.tables || []).map((table: Json, i: number) => (
                  <DataTable key={`top-${i}`} table={table} />
                ))}
                {result.next_checks?.length > 0 && (
                  <>
                    <h4>Next checks</h4>
                    <ul className="bullets">
                      {result.next_checks.map((item: string, i: number) => (
                        <li key={i}>{item}</li>
                      ))}
                    </ul>
                  </>
                )}
              </Card>

              {(result.agents || []).map((agent: Json, i: number) => (
                <Card
                  key={`${agent.agent}-${i}`}
                  title={agent.label}
                  right={
                    <Badge
                      text={agent.status === "done" ? "REPORT" : "SKIPPED"}
                      tone={agent.status === "done" ? "ok" : "muted"}
                    />
                  }
                >
                  <p>
                    <Cited text={agent.summary || ""} sources={sources} />
                  </p>
                  {(agent.sections || []).map((section: Json, j: number) => (
                    <SectionBlock key={j} section={section} sources={sources} />
                  ))}
                  {(agent.tables || []).map((table: Json, j: number) => (
                    <DataTable key={`agent-table-${j}`} table={table} />
                  ))}
                </Card>
              ))}

              {result.memory_recalled?.length > 0 && (
                <Card title="Prior research (context only)">
                  <ul className="bullets">
                    {result.memory_recalled.map((m: Json) => (
                      <li key={m.id}>
                        <b>{m.symbol}</b> · {m.age_days} days old
                        {m.change_pct !== null && m.change_pct !== undefined
                          ? ` · ${m.change_pct > 0 ? "+" : ""}${m.change_pct}% since saved`
                          : ""}
                        : {m.note || m.view}
                      </li>
                    ))}
                  </ul>
                  <p className="hint">Memory is context, not evidence about today.</p>
                </Card>
              )}

              <Card title="Data gaps">
                <ul className="bullets">
                  {(result.data_gaps || []).map((gap: string, i: number) => (
                    <li key={i}>{gap}</li>
                  ))}
                </ul>
              </Card>

              <Card title={`Sources (${sources.length})`}>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>#</th>
                        <th>Tool</th>
                        <th>Query</th>
                        <th>Origin</th>
                        <th>As of (UTC)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {sources.map((s: Json) => (
                        <tr key={s.id}>
                          <td>[{s.id}]</td>
                          <td>{s.tool}</td>
                          <td>{s.query}</td>
                          <td>{s.origin}</td>
                          <td>{String(s.as_of || "").slice(0, 16).replace("T", " ")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="hint">
                  Every figure in the report carries a source number. Missing data is named, not filled.
                </p>
              </Card>

              <Card title="About this workflow">
                <p className="hint">
                  Agents, skills, plan mode, numbered sources, sessions, memory and exports are adapted
                  from{" "}
                  <a href={result.attribution?.url} target="_blank" rel="noreferrer">
                    TradingAgents
                  </a>{" "}
                  by Tauric Research ({result.attribution?.license}). This local build does not call an
                  external AI model, does not sync to a cloud account and never places orders.
                </p>
              </Card>
            </>
          )}

          {!result && !plan && !busy && (
            <Card title="No report yet">
              <p className="muted">
                Choose a skill and symbol, then run the desk. Use Plan first to see the agents and
                steps before any data is read.
              </p>
              <p className="hint">
                Good first run: <b>Full analysis</b> on <b>BTC</b> or <b>EURUSD</b>. Compare symbols
                with <b>Performance comparison</b>, or review a basket with <b>Portfolio review</b>.
              </p>
            </Card>
          )}
        </div>

        <div className="stack no-print">
          <Card
            title="Saved sessions"
            right={
              <button className="btn ghost small" onClick={() => loadSessions()}>
                Refresh
              </button>
            }
          >
            <div className="toolbar">
              <input
                placeholder="Search sessions"
                value={sessionQuery}
                onChange={(e) => setSessionQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") loadSessions();
                }}
              />
              <button className="btn ghost small" onClick={() => loadSessions()}>
                Search
              </button>
            </div>
            {sessions.length === 0 && (
              <p className="muted small">No saved sessions match. Run a report to save one.</p>
            )}
            <div className="session-list">
              {sessions.map((s: Json) => (
                <div key={s.id} className={`session-row ${result?.id === s.id ? "active" : ""}`}>
                  <div>
                    <b>
                      #{s.id} {s.title}
                    </b>
                    <div className="muted small">
                      {s.skill_label} · {dubaiTime(s.created_at)} · {s.mode}
                    </div>
                  </div>
                  <div className="toolbar">
                    <button className="btn ghost small" onClick={() => openSession(Number(s.id))}>
                      Open
                    </button>
                    <button
                      className="btn ghost small"
                      onClick={() => startFollowUp(Number(s.id))}
                    >
                      Follow-up
                    </button>
                    <button
                      className="btn ghost small"
                      onClick={() => deleteSession(Number(s.id))}
                    >
                      Delete
                    </button>
                  </div>
                </div>
              ))}
            </div>
            <p className="hint">
              Sessions are stored locally in PropDesk. Resume, follow up, export or delete them here.
            </p>
          </Card>

          <Card title="Research memory">
            <p className="hint">
              Saved views are recalled as context at the start of new research. They are not current
              evidence. Price change since saving uses the latest stored quote.
            </p>
            {memory.length === 0 && <p className="muted small">No memory notes yet.</p>}
            <div className="session-list">
              {memory.map((m: Json) => (
                <div key={m.id} className="memory-row">
                  <div>
                    <b>{m.symbol}</b>{" "}
                    <span className="muted small">
                      {m.view || m.note} · {dubaiTime(m.created_at)}
                    </span>
                    {m.change_pct !== null && m.change_pct !== undefined && (
                      <div className={m.change_pct >= 0 ? "pos small" : "neg small"}>
                        {m.change_pct > 0 ? "+" : ""}
                        {m.change_pct}% since saved
                      </div>
                    )}
                    {m.note && m.view && <div className="muted small">{m.note}</div>}
                  </div>
                  <button className="btn ghost small" onClick={() => deleteMemory(Number(m.id))}>
                    Delete
                  </button>
                </div>
              ))}
            </div>
          </Card>

          {catalog && (
            <Card title="Desk details">
              <div className="facts">
                <span>Engine</span>
                <b>{catalog.engine?.label}</b>
                <span>Saved sessions</span>
                <b>{catalog.limits?.sessions_saved}</b>
                <span>Memory notes</span>
                <b>{catalog.limits?.memory_notes}</b>
                <span>Max symbols</span>
                <b>{catalog.limits?.max_symbols}</b>
              </div>
              <p className="hint">{catalog.engine?.note}</p>
              <p className="hint">
                Custom agents live in <code>{catalog.custom_paths?.agents}</code>. Custom skills live
                in <code>{catalog.custom_paths?.skills}</code>.
              </p>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
