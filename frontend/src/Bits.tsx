import React from "react";
import { STATUS_COLOURS } from "./api";
import { usePlain, rText } from "./plain";

export function Badge({ text, tone }: { text: string; tone?: string }) {
  const t = tone || STATUS_COLOURS[text] || "muted";
  return <span className={`badge badge-${t}`}>{text}</span>;
}

export function Card({
  title,
  right,
  children,
  className = "",
}: {
  title?: React.ReactNode;
  right?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <section className={`card ${className}`}>
      {(title || right) && (
        <header className="card-head">
          <h2>{title}</h2>
          <div>{right}</div>
        </header>
      )}
      {children}
    </section>
  );
}

export function Stat({
  label,
  value,
  sub,
  tone,
}: {
  label: React.ReactNode;
  value: React.ReactNode;
  sub?: React.ReactNode;
  tone?: "ok" | "warn" | "bad" | "muted";
}) {
  return (
    <div className={`stat ${tone ? "stat-" + tone : ""}`}>
      <span className="stat-label">{label}</span>
      <span className="stat-value">{value}</span>
      {sub && <span className="stat-sub">{sub}</span>}
    </div>
  );
}

export function Meter({
  value,
  max,
  label,
  tone = "ok",
  invert = false,
}: {
  value: number;
  max: number;
  label?: string;
  tone?: "ok" | "warn" | "bad";
  invert?: boolean;
}) {
  const ratio = max > 0 ? Math.max(0, Math.min(1, value / max)) : 0;
  const width = (invert ? 1 - ratio : ratio) * 100;
  return (
    <div className="meter">
      {label && (
        <div className="meter-label">
          <span>{label}</span>
          <span>{Math.round(ratio * 100)}%</span>
        </div>
      )}
      <div className="meter-track">
        <div className={`meter-fill meter-${tone}`} style={{ width: `${width}%` }} />
      </div>
    </div>
  );
}

export function Dot({ status }: { status?: string }) {
  const tone = STATUS_COLOURS[status || ""] || "muted";
  return <span className={`dot dot-${tone}`} title={status} />;
}

export function Toggle({
  checked,
  onChange,
  label,
  disabled,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <label className="toggle">
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span>{label}</span>
    </label>
  );
}

export function Loading({ text = "Loading…" }: { text?: string }) {
  return <div className="loading">{text}</div>;
}

export function ErrorBox({ error }: { error: string | null }) {
  if (!error) return null;
  return <div className="error-box">{error}</div>;
}

export function DirectionMark({ direction }: { direction?: string }) {
  if (!direction) return null;
  const up = direction === "BUY";
  return (
    <span className={`dir dir-${up ? "buy" : "short"}`}>
      {up ? "▲ BUY" : "▼ SHORT"}
    </span>
  );
}

export const TERMS: Record<string, string> = {
  ATR: "ATR means average true range. It measures how much price moves in one candle. Example: ATR 10 on gold means a normal H1 candle moves about $10.",
  R: "R means the money you risk on one trade. 1R is the amount you lose if the stop is hit. Example: with $100,000 and 0.5% risk, 1R = $500.",
  "Profit factor": "Profit factor = total money won divided by total money lost after costs. Example: 1.50 means you won $150 for every $100 lost. The gate needs 1.20 or more.",
  Drawdown: "Drawdown is the drop from the highest equity point. Example: equity falls from $102,000 to $99,000 means a $3,000 drawdown.",
  Expectancy: "Expectancy is the average result per trade in R. Example: +0.10R means on average you earn $50 for every $500 you risk.",
  Spread: "Spread is the gap between the buy price and the sell price. You pay it on every trade.",
  Slippage: "Slippage is the difference between the planned price and the price you get. It is a cost.",
  Bootstrap: "Bootstrap resamples the trades 5,000 times. The low end of the 95% range shows how bad the average could reasonably be.",
  "Win rate": "Win rate is the share of trades that made money. Example: 45% means 45 of every 100 trades won.",
  Gate: "The gate is the out-of-sample test a symbol must pass before it can be called VALIDATED.",
  Paper: "Paper trading means practice trading with fake money. You place the trade by hand on TradingView and log it here.",
  Stop: "A stop is the price where you leave a losing trade to protect your money.",
  Target: "A target is the price where you take profit.",
};

export function Term({ children, tip }: { children: React.ReactNode; tip?: string }) {
  const text = tip || TERMS[String(children)] || String(children);
  return (
    <span className="term" title={text} data-tip={text} tabIndex={0}>
      {children}
    </span>
  );
}

export function RValue({
  r,
  digits = 2,
  showMoney = true,
}: {
  r: number | null | undefined;
  digits?: number;
  showMoney?: boolean;
}) {
  const { plain, riskCash } = usePlain();
  if (r === null || r === undefined || Number.isNaN(Number(r))) return <span>—</span>;
  const value = Number(r);
  if (!showMoney || !plain) {
    return (
      <span>
        {value >= 0 ? "+" : ""}
        {value.toFixed(digits)}R
      </span>
    );
  }
  return (
    <span title={rText(value, riskCash, digits)}>
      {value >= 0 ? "+" : ""}
      {value.toFixed(digits)}R{" "}
      <span className="muted small">
        (≈ {value >= 0 ? "+" : "-"}${Math.abs(value * riskCash).toFixed(0)})
      </span>
    </span>
  );
}

export function TrafficLight({
  light,
}: {
  light?: { colour?: string; label?: string; reason?: string };
}) {
  if (!light) return null;
  const colour = light.colour || "AMBER";
  const tone = colour === "GREEN" ? "ok" : colour === "RED" ? "bad" : "warn";
  const dot = colour === "GREEN" ? "🟢" : colour === "RED" ? "🔴" : "🟠";
  return (
    <span className={`traffic traffic-${tone}`} title={light.reason || ""}>
      <span aria-hidden="true">{dot}</span> <b>{colour}</b>{" "}
      <span>{light.label}</span>
      {light.reason && <span className="muted small"> — {light.reason}</span>}
    </span>
  );
}

export function ProgressBar({ value, label }: { value: number; label?: string }) {
  const pct = Math.max(0, Math.min(100, Math.round(value * 100)));
  return (
    <div className="progress-wrap">
      {label && (
        <div className="meter-label">
          <span>{label}</span>
          <span>{pct}%</span>
        </div>
      )}
      <div className="progress-track">
        <div className="progress-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}
