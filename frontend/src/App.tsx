import React, { useEffect, useState } from "react";
import Today from "./pages/Today";
import Dashboard from "./pages/Dashboard";
import Scanner from "./pages/Scanner";
import Analysis from "./pages/Analysis";
import Signals from "./pages/Signals";
import Risk from "./pages/Risk";
import CalendarPage from "./pages/CalendarPage";
import Backtest from "./pages/Backtest";
import Validation from "./pages/Validation";
import Research from "./pages/Research";
import Journal from "./pages/Journal";
import Settings from "./pages/Settings";
import Glossary from "./pages/Glossary";
import Tutorial from "./Tutorial";
import { PlainProvider, usePlain } from "./plain";
import { api, money, Json } from "./api";

const PAGES = [
  { key: "today", label: "Today" },
  { key: "dashboard", label: "Overview" },
  { key: "scanner", label: "Scanner" },
  { key: "analysis", label: "Chart & analysis" },
  { key: "signals", label: "Signals" },
  { key: "risk", label: "Risk cockpit" },
  { key: "calendar", label: "Calendar" },
  { key: "journal", label: "Journal" },
  { key: "settings", label: "Settings" },
  { key: "glossary", label: "Glossary" },
];

const ADVANCED_PAGES = [
  { key: "backtest", label: "Backtest lab" },
  { key: "validation", label: "Validation" },
  { key: "research", label: "Research" },
];

const PAGE_EXPLANATIONS: Record<string, string> = {
  today: "This is your home screen. It gives one answer: TRADE ALLOWED, WAIT, or STOP FOR TODAY. It also shows how much money you can still lose today, the next big news, and your single next step.",
  dashboard: "This page shows the account summary, data health and the paper-trading workflow. It is a wider view of the same information.",
  scanner: "The scanner shows every symbol and why there is a trade or no trade. NO TRADE is normal. A stale or missing feed stops signals.",
  analysis: "The analysis page shows the chart, indicators and market state for one symbol. It helps you see why a signal appeared.",
  signals: "A signal is a trade plan with entry, stop and targets. ACTIONABLE means every check passed. WATCH ONLY means the symbol is not proven yet. BLOCKED means a rule stopped it.",
  risk: "The risk page shows your safety floor, the money you can still lose and the daily limits. Risk rules override every signal.",
  calendar: "The economic calendar lists high-impact news in Dubai time. New entries are blocked near important news.",
  journal: "The journal stores your paper trades and notes. Use it to review your results and rule following.",
  settings: "Settings holds your execution mode, watchlist, data health and real trading costs. Unverified default costs are clearly labelled.",
  glossary: "The glossary explains every trading term in simple words.",
  backtest: "The backtest replays history candle by candle with the same code as live. It tests one symbol and shows if it passes the validation gate. Backtest, Validation and Research live under Advanced because they use more trading terms.",
  validation: "Validation shows the gate result for every symbol. A green light means the symbol passed the out-of-sample test. It is the only place a symbol can become VALIDATED.",
  research: "Research tests strategy variations for study only. It never changes the gate. A change is promoted only if the normal default gate passes on more symbols.",
};

function AppInner() {
  const { plain, setPlain, today, refreshToday } = usePlain();
  const [page, setPage] = useState<string>(() => location.hash.replace("#/", "") || "today");
  const [status, setStatus] = useState<Json | null>(null);
  const [symbol, setSymbol] = useState("BTC");
  const [toast, setToast] = useState<string | null>(null);
  const [clock, setClock] = useState(new Date());
  const [showAdvancedNav, setShowAdvancedNav] = useState(false);
  const [explainOpen, setExplainOpen] = useState(false);
  const [tutorialOpen, setTutorialOpen] = useState<boolean>(() => {
    try {
      return localStorage.getItem("propdesk_tutorial_done") !== "1";
    } catch {
      return true;
    }
  });

  useEffect(() => {
    const onHash = () => setPage(location.hash.replace("#/", "") || "today");
    window.addEventListener("hashchange", onHash);
    const t = setInterval(() => setClock(new Date()), 1000);
    return () => {
      window.removeEventListener("hashchange", onHash);
      clearInterval(t);
    };
  }, []);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<Json>("/api/status")
        .then((s) => alive && setStatus(s))
        .catch(() => undefined);
    load();
    const t = setInterval(load, 20000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  useEffect(() => {
    let socket: WebSocket | null = null;
    let stopped = false;
    const connect = () => {
      try {
        const proto = location.protocol === "https:" ? "wss" : "ws";
        socket = new WebSocket(`${proto}://${location.host}/ws`);
        socket.onmessage = (event) => {
          try {
            const msg = JSON.parse(event.data);
            window.dispatchEvent(new CustomEvent("propdesk:ws", { detail: msg }));
          } catch {
            /* ignore bad frames */
          }
        };
        socket.onclose = () => {
          if (!stopped) setTimeout(connect, 3000);
        };
      } catch {
        /* browser without WebSocket support */
      }
    };
    connect();
    return () => {
      stopped = true;
      socket?.close();
    };
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 4000);
    return () => clearTimeout(t);
  }, [toast]);

  const go = (key: string, sym?: string) => {
    if (sym) setSymbol(sym);
    location.hash = `#/${key}`;
    setPage(key);
    setShowAdvancedNav(false);
    setExplainOpen(false);
  };

  const dubai = clock.toLocaleString("en-GB", {
    timeZone: "Asia/Dubai",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    day: "2-digit",
    month: "short",
  });

  const isAdvancedPage = ADVANCED_PAGES.some((p) => p.key === page);
  const pageLabel =
    PAGES.find((p) => p.key === page)?.label ||
    ADVANCED_PAGES.find((p) => p.key === page)?.label ||
    "Today";

  return (
    <div className="app">
      <header className="topbar">
        <button className="brand" onClick={() => go("today")}>
          <span className="brand-mark">PD</span>
          <span>
            PropDesk
            <small>Signal-only prop trading terminal · no orders</small>
          </span>
        </button>
        <nav className="nav">
          {PAGES.map((p) => (
            <button
              key={p.key}
              className={page === p.key ? "active" : ""}
              onClick={() => go(p.key)}
            >
              {p.label}
            </button>
          ))}
          <div className="nav-advanced">
            <button
              className={isAdvancedPage || showAdvancedNav ? "active" : ""}
              onClick={() => setShowAdvancedNav((v) => !v)}
            >
              Advanced ▾
            </button>
            {showAdvancedNav && (
              <div className="advanced-menu">
                {ADVANCED_PAGES.map((p) => (
                  <button
                    key={p.key}
                    className={page === p.key ? "active" : ""}
                    onClick={() => go(p.key)}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            )}
          </div>
        </nav>
        <div className="top-right">
          <div className="top-actions">
            <button
              className="btn ghost small"
              onClick={() => setPlain(!plain)}
              title="Plain English mode explains every term. Advanced mode uses trading words."
            >
              {plain ? "Advanced" : "Plain English"}
            </button>
            <button
              className="btn ghost small"
              onClick={() => setTutorialOpen(true)}
              title="Open the 5-screen first-run tutorial"
            >
              Tutorial
            </button>
          </div>
          <span className="clock" title="Dubai time (UTC+4)">
            {dubai} Dubai
          </span>
          <span className={`conn ${status?.ok ? "ok" : "bad"}`}>
            {status?.ok ? "local API live" : "API offline"}
          </span>
        </div>
      </header>

      <div className="today-strip">
        <span>
          <b>You can still lose today:</b>{" "}
          {today ? money(today.can_lose_today) : "—"}
        </span>
        <span>
          <b>Next step:</b> {today?.next_step || "Waiting for the first scan."}
        </span>
        <span className={`badge badge-${today?.status === "TRADE ALLOWED" ? "ok" : today?.status === "STOP FOR TODAY" ? "bad" : "warn"}`}>
          {today?.status || "WAIT"}
        </span>
      </div>

      <main className="main">
        <div className="page-head">
          <h1>{pageLabel}</h1>
          <button className="btn ghost small" onClick={() => setExplainOpen(true)}>
            Explain this page
          </button>
        </div>
        {page === "today" && <Today go={go} />}
        {page === "dashboard" && <Dashboard go={go} />}
        {page === "scanner" && <Scanner go={go} />}
        {page === "analysis" && <Analysis symbol={symbol} setSymbol={setSymbol} />}
        {page === "signals" && <Signals go={go} notify={setToast} />}
        {page === "risk" && <Risk notify={setToast} />}
        {page === "calendar" && <CalendarPage />}
        {page === "backtest" && <Backtest symbol={symbol} setSymbol={setSymbol} />}
        {page === "validation" && <Validation go={go} notify={setToast} />}
        {page === "research" && <Research notify={setToast} />}
        {page === "journal" && <Journal />}
        {page === "settings" && <Settings notify={setToast} />}
        {page === "glossary" && <Glossary />}
      </main>

      <footer className="footer">
        <span>Signals only. No orders are ever placed. Nothing here promises profit.</span>
        <span>
          {status?.time_dubai ? `Server time ${status.time_dubai} Dubai` : "Waiting for server…"}
        </span>
      </footer>
      {toast && <div className="toast">{toast}</div>}
      {explainOpen && (
        <div className="modal-backdrop" role="dialog" aria-modal="true">
          <div className="modal">
            <div className="modal-head">
              <h2>Explain this page · {pageLabel}</h2>
              <button className="btn ghost small" onClick={() => setExplainOpen(false)}>
                Close
              </button>
            </div>
            <p>{PAGE_EXPLANATIONS[page] || PAGE_EXPLANATIONS.today}</p>
            <p className="hint">
              Every abbreviation has a tooltip. Hover over a dotted word to see its meaning. Plain
              English mode is {plain ? "ON" : "OFF"}. You can change it with the Advanced button in
              the top bar.
            </p>
          </div>
        </div>
      )}
      {tutorialOpen && <Tutorial onClose={() => setTutorialOpen(false)} />}
    </div>
  );
}

export default function App() {
  return (
    <PlainProvider>
      <AppInner />
    </PlainProvider>
  );
}
