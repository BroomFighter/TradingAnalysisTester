import React, { useState } from "react";

const SLIDES = [
  {
    title: "1 · What this app does",
    body: "PropDesk looks at closed candles for your watchlist. It checks three trading rules and the risk limits. It tells you if a trade is allowed. It never sends an order to a broker. You stay in control.",
  },
  {
    title: "2 · What a signal is",
    body: "A signal is a plan. It shows the entry price, the stop price (where you leave if you are wrong) and the target price (where you take profit). A signal says ACTIONABLE only after the symbol passes the out-of-sample validation gate and the model has edge.",
  },
  {
    title: "3 · How to paper trade on TradingView",
    body: "Open the chart link on the signal card. Use TradingView paper trading to place the trade by hand. Then come back and log the fill price here. PropDesk checks the fill against the plan and your risk rules.",
  },
  {
    title: "4 · What the risk limits mean",
    body: "1R is the money you risk on one trade. With $100,000 and 0.5% risk, 1R = $500. The safety floor is the lowest equity you may reach. The Today page always shows how much you can still lose today.",
  },
  {
    title: "5 · Why “no trade” is normal",
    body: "Most H1 candles have no setup that passes every rule. WAIT is a good result. STOP FOR TODAY means a risk limit was reached. Both protect your account. Trade only when the page says TRADE ALLOWED.",
  },
];

export default function Tutorial({ onClose }: { onClose: () => void }) {
  const [index, setIndex] = useState(0);
  const slide = SLIDES[index];
  const last = index === SLIDES.length - 1;

  const finish = () => {
    try {
      localStorage.setItem("propdesk_tutorial_done", "1");
    } catch {
      /* private browsing */
    }
    onClose();
  };

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true">
      <div className="modal tutorial">
        <div className="modal-head">
          <h2>{slide.title}</h2>
          <button className="btn ghost small" onClick={finish}>
            Skip
          </button>
        </div>
        <p className="tutorial-body">{slide.body}</p>
        <div className="tutorial-dots">
          {SLIDES.map((_, i) => (
            <button
              key={i}
              className={`tutorial-dot ${i === index ? "active" : ""}`}
              onClick={() => setIndex(i)}
              aria-label={`Screen ${i + 1}`}
            />
          ))}
        </div>
        <div className="modal-actions">
          <button className="btn ghost" onClick={() => setIndex(Math.max(0, index - 1))} disabled={index === 0}>
            Back
          </button>
          {last ? (
            <button className="btn" onClick={finish}>
              Start using PropDesk
            </button>
          ) : (
            <button className="btn" onClick={() => setIndex(index + 1)}>
              Next
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
