import React, { useEffect, useState } from "react";
import { api, dubaiTime, fmt, money, price, Json } from "./api";
import { Badge, DirectionMark, RValue, Term, TrafficLight } from "./Bits";

function useTick() {
  const [, set] = useState(0);
  useEffect(() => {
    const t = setInterval(() => set((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, []);
}

export default function SignalCard({
  signal,
  onPaper,
  notify,
}: {
  signal: Json;
  onPaper?: () => void;
  notify?: (m: string) => void;
}) {
  useTick();
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const [fillOpen, setFillOpen] = useState(false);
  const [fill, setFill] = useState(String(signal.entry ?? ""));
  const [stop, setStop] = useState(String(signal.stop ?? ""));
  const [lots, setLots] = useState(
    signal.position?.lots ? String(signal.position.lots) : ""
  );

  const secondsLeft = signal.expires_at
    ? Math.max(0, Math.floor((new Date(signal.expires_at).getTime() - Date.now()) / 1000))
    : 0;
  const expireText =
    secondsLeft > 0
      ? `${Math.floor(secondsLeft / 60)}m ${secondsLeft % 60}s`
      : "expired";

  async function takePaper(fillPrice?: number, venue = "tradingview_paper") {
    setBusy(true);
    try {
      await api.post(`/api/signals/${signal.id}/paper`, {
        fill_price: fillPrice ?? null,
        lots: lots ? Number(lots) : null,
        stop: stop ? Number(stop) : null,
        venue,
      });
      notify?.(`Trade logged for ${signal.symbol}. Now manage it in TradingView and here.`);
      setFillOpen(false);
      onPaper?.();
    } catch (err) {
      notify?.(String(err));
    } finally {
      setBusy(false);
    }
  }

  function copyPlan() {
    const text = [
      `${signal.direction} ${signal.symbol} (${signal.strategy_name})`,
      `Entry ${signal.entry} | Stop ${signal.stop} | TP1 ${signal.tp1 ?? "—"} | TP2 ${signal.tp2 ?? "—"}`,
      `Size ${signal.position?.lots ?? "—"} lots | Risk ${signal.position?.risk_cash ?? "—"}`,
      `Score ${signal.score}/100 | ${signal.status}`,
    ].join("\n");
    navigator.clipboard?.writeText(text).then(
      () => notify?.("Plan copied. Paste it into your journal if you want."),
      () => notify?.("Copy failed. Select the values with the mouse.")
    );
  }

  const isWatchOnly = signal.status === "WATCH ONLY";
  const canFill = signal.status === "ACTIONABLE";
  const score = signal.score_breakdown || {};
  const position = signal.position || {};
  const risk = signal.risk || {};
  const model = signal.model || {};
  const view = signal.validation_view;
  const bt = view?.gate || signal.backtest || {};
  const checks = view?.checks || signal.backtest?.checks || [];
  const modelInfo = view?.model || {};
  const historyInfo = view?.history || {};

  return (
    <article className={`signal-card ${signal.status?.toLowerCase().replace(/\s/g, "-") || ""}`}>
      <header className="signal-head">
        <div>
          <div className="signal-title">
            <button className="linkish" onClick={() => (location.hash = `#/analysis`)}>
              {signal.symbol}
            </button>
            <DirectionMark direction={signal.direction} />
            {signal.status === "NO TRADE" && <span className="dir dir-none">⏸ NO TRADE</span>}
            <Badge text={signal.status} />
          </div>
          <div className="signal-sub">
            {signal.strategy_name} · {signal.timeframe} · candle closed{" "}
            {dubaiTime(signal.created_at || signal.candle_time)} Dubai · score {signal.score}/100
            {signal.hours_note && <span className="muted"> · {signal.hours_note}</span>}
            {signal.execution && (
              <span className="venue">
                {signal.execution === "tradingview_paper" ? "TradingView paper" : "PropDesk paper"}
              </span>
            )}
          </div>
        </div>
        <div className="signal-actions">
          <span className={`expiry ${secondsLeft <= 0 ? "bad" : ""}`}>expires in {expireText}</span>
          {signal.tradingview?.url && (
            <a className="btn ghost small" href={signal.tradingview.url} target="_blank" rel="noreferrer"
               title={`Open ${signal.tradingview.symbol} on TradingView`}>
              TradingView ↗
            </a>
          )}
          <button className="btn ghost small" onClick={copyPlan}>Copy plan</button>
          {signal.id && (
            <button
              className="btn"
              onClick={() => setFillOpen((v) => !v)}
              disabled={busy || !canFill}
              title={
                canFill
                  ? "Type the price TradingView gave you. The risk engine re-checks the fill."
                  : `Fills are off. This signal is ${signal.status}.`
              }
            >
              {fillOpen
                ? "Close form"
                : canFill
                ? "Log TradingView fill"
                : "Fills off: " + (signal.status || "not actionable")}
            </button>
          )}
        </div>
      </header>

      {isWatchOnly && (
        <div className="fill-blocked">
          <strong>Paper fills are off for this signal.</strong>
          <p>
            WATCH ONLY means at least one validation check is not met. The exact missing check and
            numbers are in the status line and the Backtest checklist below. PropDesk will not log
            a fill. Watch the setup on TradingView only.
          </p>
          <div className="inline gap">
            <button className="btn ghost small" onClick={() => (location.hash = "#/backtest")}>
              Open the backtest lab
            </button>
            <button className="btn ghost small" onClick={() => (location.hash = "#/validation")}>
              Open validation checklist
            </button>
          </div>
        </div>
      )}

      {fillOpen && !isWatchOnly && (
        <div className="fill-panel">
          <div className="fill-steps">
            <strong>Place it in TradingView first.</strong> Then type the real fill here. PropDesk
            checks the fill against the plan and the risk rules.
          </div>
          <div className="fill-grid">
            <label>
              Fill price
              <input value={fill} onChange={(e) => setFill(e.target.value)} inputMode="decimal" />
            </label>
            <label>
              Stop
              <input value={stop} onChange={(e) => setStop(e.target.value)} inputMode="decimal" />
            </label>
            <label>
              Lots
              <input value={lots} onChange={(e) => setLots(e.target.value)} inputMode="decimal" placeholder="Auto" />
            </label>
            <button className="btn" onClick={() => takePaper(Number(fill))} disabled={busy}>
              {busy ? "Saving…" : "Save fill"}
            </button>
            <button className="btn ghost" onClick={() => takePaper()} disabled={busy}>
              Fill at signal price
            </button>
          </div>
          <p className="hint">
            Planned entry {fmt(signal.entry, 5)}. Stop must stay on the correct side. Max chase is
            0.25 ATR, so a fill too far from the plan is refused.
          </p>
        </div>
      )}

      <div className="trade-grid">
        <div>
          <span className="k">Entry (next price)</span>
          <strong>{price(signal.entry)}</strong>
        </div>
        <div>
          <span className="k">Stop</span>
          <strong className="neg">{price(signal.stop)}</strong>
        </div>
        <div>
          <span className="k">TP1</span>
          <strong className="pos">{price(signal.tp1)}</strong>
        </div>
        <div>
          <span className="k">TP2</span>
          <strong className="pos">{signal.tp2 ? price(signal.tp2) : "single target"}</strong>
        </div>
        <div>
          <span className="k"><Term>Target</Term> reward : risk</span>
          <strong>
            {signal.rr_tp1 ? <RValue r={signal.rr_tp1} showMoney={false} /> : "—"}
            {signal.rr_tp2 ? <> / <RValue r={signal.rr_tp2} showMoney={false} /></> : ""}
          </strong>
        </div>
        <div>
          <span className="k"><Term>ATR</Term> (H1)</span>
          <strong>{price(signal.atr)}</strong>
        </div>
      </div>

      <div className="status-line">
        {signal.status_reasons?.map((r: string, i: number) => (
          <p key={i}>{r}</p>
        ))}
      </div>

      <div className="signal-columns">
        <div>
          <h4>Position size</h4>
          {position.below_min ? (
            <p className="warn">Below the minimum lot: NO TRADE.</p>
          ) : (
            <ul className="facts">
              <li>
                <span>Size</span>
                <b>{fmt(position.lots, 4)} lots (TradingView units)</b>
              </li>
              <li>
                <span>Money at risk</span>
                <b>{money(position.risk_cash)}</b>
              </li>
              <li>
                <span>Risk % of initial</span>
                <b>{fmt(position.risk_pct_of_initial, 2)}%</b>
              </li>
              <li>
                <span>Commission</span>
                <b>{money(position.commission)}</b>
              </li>
              <li>
                <span>Lost per lot at stop</span>
                <b>{money(position.loss_per_lot)}</b>
              </li>
            </ul>
          )}
          <p className="hint">
            Sizing uses the broker symbol spec: floor(risk ÷ loss per lot ÷ lot step) × lot step.
          </p>
        </div>

        <div>
          <h4>Risk engine</h4>
          <ul className="facts">
            <li>
              <span>Headroom before</span>
              <b>{money(risk.headroom_before)}</b>
            </li>
            <li>
              <span>Headroom after</span>
              <b>{money(risk.headroom_after)}</b>
            </li>
            <li>
              <span>Binding floor</span>
              <b>{money(risk.floors?.binding_floor)}</b>
            </li>
            <li>
              <span>Safety buffer</span>
              <b>{money(risk.buffer_cash)}</b>
            </li>
            <li>
              <span>Size multiplier</span>
              <b>{fmt(risk.size_multiplier, 2)}×</b>
            </li>
          </ul>
          <button className="linkish small" onClick={() => setOpen(!open)}>
            {open ? "Hide arithmetic" : "Show arithmetic and checks"}
          </button>
          {open && (
            <div className="checks">
              <p className="mono">{risk.arithmetic}</p>
              {risk.checks?.map((c: Json, i: number) => (
                <p key={i} className={c.passed ? "pass" : "fail"}>
                  {c.passed ? "✔" : "✖"} {c.name}: {c.detail}
                </p>
              ))}
            </div>
          )}
        </div>

        <div>
          <h4>Model probability</h4>
          {view?.traffic_light && (
            <div style={{ marginBottom: 8 }}><TrafficLight light={view.traffic_light} /></div>
          )}
          {model.probability_tp1_before_stop ? (
            <>
              <div className="big-prob">{Math.round(model.probability_tp1_before_stop * 100)}%</div>
              <p className="hint">chance TP1 is hit before the stop within 48 H1 candles</p>
            </>
          ) : (
            <Badge text={model.status || "NO EDGE"} tone="muted" />
          )}
          <p className="hint">{model.note}</p>
          {modelInfo.trained && (
            <p className="hint">
              Labelled signals {modelInfo.rows ?? "—"} (need {modelInfo.min_labelled ?? 120});
              test signals {modelInfo.test_rows ?? "—"} (need {modelInfo.min_test_rows ?? 300});
              Brier {modelInfo.brier ?? "—"} vs baseline {modelInfo.brier_baseline ?? "—"}.
            </p>
          )}
          {model.break_even ? (
            <p className="hint">
              Break-even probability {fmt(model.break_even * 100, 1)}%; the model must beat it by 5
              points for ACTIONABLE.
            </p>
          ) : null}
          <h4 style={{ marginTop: 14 }}>Backtest</h4>
          {bt.status || bt.trades !== undefined || bt.out_of_sample_trades !== undefined ? (
            <>
              <ul className="facts">
                <li>
                  <span>Out-of-sample status</span>
                  <b>
                    <Badge
                      text={bt.status || "NO GATE RUN"}
                      tone={bt.status === "VALIDATED" ? "ok" : "warn"}
                    />
                  </b>
                </li>
                <li>
                  <span>Tested on</span>
                  <b className="small">{view?.tested || "unknown"}</b>
                </li>
                <li>
                  <span>Last gate run</span>
                  <b className="small">{bt.last_run ? dubaiTime(bt.last_run) : "—"}</b>
                </li>
              </ul>
              {checks.length > 0 && (
                <div className="checks">
                  {checks.map((c: Json) => (
                    <p key={c.key} className={c.passes ? "pass" : "fail"}>
                      {c.passes ? "✔" : "✖"} {c.name}: {c.display} (need {c.target})
                    </p>
                  ))}
                </div>
              )}
              {historyInfo.needs_rerun && bt.last_run && (
                <p className="hint">
                  History changed since the gate run ({historyInfo.note}). Re-run the gate on the
                  Validation page to refresh the evidence.
                </p>
              )}
            </>
          ) : (
            <p className="hint">No validation run yet for this symbol. It stays WATCH ONLY.</p>
          )}
        </div>

        <div>
          <h4>Score breakdown</h4>
          {Object.entries(score).map(([k, v]) => (
            <div className="score-row" key={k}>
              <span>{k.replace(/_/g, " ")}</span>
              <div className="score-track">
                <div
                  className="score-fill"
                  style={{
                    width: `${
                      ((v as number) /
                        ({ htf_alignment: 30, market_state: 20, level_quality: 20, momentum: 15, session_liquidity: 15 } as any)[k]) *
                      100
                    }%`,
                  }}
                />
              </div>
              <b>{String(v)}</b>
            </div>
          ))}
          <p className="hint">
            A score ranks signals. It is not a probability of winning and it never bypasses a rule.
          </p>
        </div>
      </div>

      <div className="signal-columns">
        <div>
          <h4>Why this signal</h4>
          <ul className="bullets">
            {signal.reasons?.map((r: string, i: number) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        </div>
        <div>
          <h4>What invalidates it</h4>
          <ul className="bullets">
            {signal.invalidations?.map((r: string, i: number) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        </div>
      </div>
    </article>
  );
}
