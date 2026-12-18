/* QQQ Pilot dashboard. Vanilla JavaScript, no build step.
 * All dynamic values are written with textContent or createTextNode. No HTML
 * string injection is used anywhere in this file.
 */
(function () {
  "use strict";

  const STORAGE_TOKEN = "qqq_dashboard_token";
  const STORAGE_THEME = "qqq_theme";
  const LIVE_POLL_MS = 3000;

  const state = {
    token: sessionStorage.getItem(STORAGE_TOKEN) || "",
    view: "live",
    liveTimer: null,
    liveLoading: false,
    charts: [],
    lastTradeDetail: null,
    currentTradeId: null,
    bannerTimer: null,
  };

  // ------------------------------------------------------------------
  // Small DOM helpers (safe: textContent only)
  // ------------------------------------------------------------------
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [key, value] of Object.entries(attrs)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = String(value);
        else if (key === "dataset") Object.assign(node.dataset, value);
        else if (key.startsWith("on") && typeof value === "function") {
          node.addEventListener(key.slice(2), value);
        } else if (value === true) {
          node.setAttribute(key, "");
        } else {
          node.setAttribute(key, String(value));
        }
      }
    }
    appendChildren(node, children);
    return node;
  }

  function appendChildren(node, children) {
    for (const child of children) {
      if (child === null || child === undefined || child === false) continue;
      if (Array.isArray(child)) appendChildren(node, child);
      else if (child instanceof Node) node.appendChild(child);
      else node.appendChild(document.createTextNode(String(child)));
    }
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
    return node;
  }

  function $(id) {
    return document.getElementById(id);
  }

  // ------------------------------------------------------------------
  // Formatting
  // ------------------------------------------------------------------
  function num(value) {
    if (value === null || value === undefined || value === "") return null;
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }

  function money(value, signed) {
    const n = num(value);
    if (n === null) return "—";
    const sign = n < 0 ? "-" : signed && n > 0 ? "+" : "";
    return sign + "$" + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function price(value) {
    const n = num(value);
    if (n === null) return "—";
    return "$" + n.toFixed(2);
  }

  function plainNumber(value, digits) {
    const n = num(value);
    if (n === null) return "—";
    return n.toFixed(digits === undefined ? 2 : digits);
  }

  function pct(value, signed) {
    const n = num(value);
    if (n === null) return "—";
    const p = n * 100;
    const sign = signed && p > 0 ? "+" : "";
    return sign + p.toFixed(2) + "%";
  }

  function pnlClass(value) {
    const n = num(value);
    if (n === null || n === 0) return "";
    return n > 0 ? "good-text" : "bad-text";
  }

  function timeLocal(value) {
    if (!value) return "—";
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return String(value);
    return d.toLocaleString(undefined, {
      year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
    });
  }

  function valueOrDash(value) {
    if (value === null || value === undefined || value === "") return "—";
    return String(value);
  }

  // ------------------------------------------------------------------
  // API access, auth, banners
  // ------------------------------------------------------------------
  async function api(path, options) {
    const opts = options || {};
    const headers = Object.assign({ Authorization: "Bearer " + state.token }, opts.headers || {});
    if (opts.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
    const response = await fetch(path, {
      method: opts.method || "GET",
      headers,
      body: opts.body,
      cache: "no-store",
    });
    let data = null;
    try {
      data = await response.json();
    } catch (err) {
      data = null;
    }
    if (response.status === 401) {
      lock();
      throw new Error("Your dashboard token is missing or wrong. Please unlock again.");
    }
    if (!response.ok) {
      let message = "Request failed (" + response.status + ")";
      if (data && data.detail) {
        message = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
      }
      throw new Error(message);
    }
    return data;
  }

  function showBanner(message, kind) {
    const banner = $("banner");
    banner.textContent = message;
    banner.className = "banner" + (kind ? " " + kind : "");
    banner.hidden = false;
    if (state.bannerTimer) clearTimeout(state.bannerTimer);
    state.bannerTimer = setTimeout(() => {
      banner.hidden = true;
    }, kind === "error" ? 9000 : 6000);
  }

  function hideBanner() {
    $("banner").hidden = true;
  }

  function lock() {
    stopLivePolling();
    state.token = "";
    sessionStorage.removeItem(STORAGE_TOKEN);
    $("app").hidden = true;
    $("auth-screen").hidden = false;
    $("token-input").value = "";
    $("token-input").focus();
  }

  async function unlock(token) {
    state.token = token;
    const errorBox = $("auth-error");
    errorBox.hidden = true;
    try {
      await api("/api/status");
    } catch (err) {
      state.token = "";
      if (err.message.indexOf("token") === -1 && err.message.indexOf("401") === -1) {
        errorBox.textContent = err.message;
        errorBox.hidden = false;
      } else {
        errorBox.textContent = "That token did not work. Check DASHBOARD_TOKEN in your .env file.";
        errorBox.hidden = false;
      }
      return;
    }
    sessionStorage.setItem(STORAGE_TOKEN, token);
    $("auth-screen").hidden = true;
    $("app").hidden = false;
    setView("live");
  }

  // ------------------------------------------------------------------
  // Status wording helpers
  // ------------------------------------------------------------------
  function statusTone(status) {
    const s = String(status || "").toUpperCase();
    if (s.indexOf("HALTED") !== -1 || s.indexOf("STOPPED") !== -1) return "bad";
    if (s.indexOf("PAUSED") !== -1 || s.indexOf("STALE") !== -1) return "warn";
    if (s.indexOf("WAITING") !== -1) return "good";
    return "";
  }

  function blockReasonText(code) {
    const map = {
      REJECTED_PAUSED: "Entries are paused. Use Resume or remove the STOP file and resume.",
      REJECTED_DATA_STALE: "Data is stale. Entries wait until fresh QQQ bars and option quotes return.",
      REJECTED_DAILY_LIMIT: "The daily loss limit was reached. No new entries until the next session.",
      REJECTED_MAX_TRADES: "The maximum number of trades for today was reached.",
      REJECTED_MAX_LOSSES: "The maximum number of losses in a row was reached. No more entries today.",
      REJECTED_COOLDOWN: "Cooling down after a stop-based exit. Entries return after the cooldown.",
      REJECTED_OUTSIDE_WINDOW: "Outside the allowed entry window for this session.",
      REJECTED_DAILY_LOCK: "The daily lock is active.",
      HALTED: "The bot halted after repeated Alpaca API failures. Check Alpaca and the logs.",
    };
    return map[code] || "No block: the bot may take a valid signal.";
  }

  function stopRuleText(rule) {
    const map = {
      STOP_INITIAL: "Initial stop: 25% below the entry fill price.",
      PROFIT_LOCK: "Profit lock: the trade reached +20% and the stop rose to at least +5% above entry.",
      TRAILING: "Trailing stop: the trade reached +30% and the stop follows the peak, 12% below it.",
    };
    return map[rule] || "The stop is set by the exit rules.";
  }

  function signalReasonText(reason) {
    const map = {
      READY_FOR_GUARDS: "Cross detected; checking the guards.",
      TAKEN: "Taken. An order was sent.",
      REJECTED_COOLDOWN: "Cooling down after a stop-based exit.",
      REJECTED_POSITION_OPEN: "A position is already open, or the opposite signal only closes it.",
      REJECTED_CLOSING_PREVIOUS: "Opposite cross; closes the open trade and does not reverse on the same bar.",
      REJECTED_DAILY_LIMIT: "Daily loss limit or daily lock blocks new entries.",
      REJECTED_MAX_TRADES: "Maximum trades per day reached.",
      REJECTED_MAX_LOSSES: "Maximum consecutive losses reached.",
      REJECTED_SPREAD: "Option spread was wider than the allowed limit.",
      REJECTED_ZERO_BID: "Option bid was zero or negative.",
      REJECTED_ZERO_ASK: "Option ask was zero or negative.",
      REJECTED_CROSSED_QUOTE: "Option quote was crossed (ask below bid).",
      REJECTED_MID_RANGE: "Option mid price was outside the allowed $0.50 to $10.00 range.",
      REJECTED_OUTSIDE_WINDOW: "The bar was outside the allowed entry window.",
      REJECTED_DATA_STALE: "QQQ bar or option data was stale.",
      REJECTED_NO_CONTRACT: "No tradable QQQ contract matched the settings.",
      REJECTED_NO_QUOTE: "No valid option quote was available.",
      REJECTED_TOO_SMALL: "Risk sizing gave less than one contract.",
      REJECTED_TOO_EXPENSIVE: "The cost limit or buying power did not allow even one contract.",
      REJECTED_PAUSED: "Entries were paused or the bot was halted.",
      REJECTED_MIN_DISTANCE: "Close was not far enough beyond the nearest line.",
      REJECTED_NOT_STACKED: "EMAs were not stacked in the required order.",
      REJECTED_ENTRY_NOT_FILLED: "Entry limit order did not fill before the timeout; it was canceled.",
      REJECTED_ENTRY_SUBMIT_FAILED: "Alpaca rejected the entry order.",
      REJECTED_BROKER_STOP_UNAVAILABLE: "No broker stop could be armed and the settings require one; closed at once.",
    };
    return map[reason] || "";
  }

  // ------------------------------------------------------------------
  // Views and navigation
  // ------------------------------------------------------------------
  const VIEW_IDS = {
    live: "view-live",
    trades: "view-trades",
    "trade-detail": "view-trade-detail",
    signals: "view-signals",
    learn: "view-learn",
  };

  function stopLivePolling() {
    if (state.liveTimer) {
      clearInterval(state.liveTimer);
      state.liveTimer = null;
    }
  }

  function clearCharts() {
    for (const item of state.charts) {
      try {
        item.chart.remove();
      } catch (err) {
        // Chart already removed.
      }
    }
    state.charts = [];
  }

  function resizeCharts() {
    for (const item of state.charts) {
      const width = item.container.clientWidth;
      const height = item.container.clientHeight;
      if (width > 0 && height > 0) item.chart.applyOptions({ width: width, height: height });
    }
  }

  function showOnly(viewId) {
    for (const id of Object.values(VIEW_IDS)) {
      const section = $(id);
      if (section) section.hidden = id !== viewId;
    }
  }

  function setActiveTab(view) {
    const tabView = view === "trade-detail" ? "trades" : view;
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.classList.toggle("active", tab.dataset.view === tabView);
    });
  }

  function setView(view) {
    stopLivePolling();
    clearCharts();
    state.view = view;
    showOnly(VIEW_IDS[view]);
    setActiveTab(view);
    hideBanner();
    window.scrollTo(0, 0);
    if (view === "live") {
      loadLive();
      state.liveTimer = setInterval(() => {
        if (!document.hidden && state.view === "live") loadLive();
      }, LIVE_POLL_MS);
    } else if (view === "trades") {
      loadTrades();
    } else if (view === "signals") {
      loadSignals();
    } else if (view === "learn") {
      renderLearn();
    }
  }

  // ------------------------------------------------------------------
  // Live page
  // ------------------------------------------------------------------
  async function loadLive() {
    if (state.liveLoading) return;
    state.liveLoading = true;
    try {
      const data = await api("/api/status");
      if (state.view === "live") renderLive(data);
    } catch (err) {
      if (state.view === "live") {
        const root = $("view-live");
        if (!root.firstChild) {
          clear(root).appendChild(el("div", { class: "card" },
            el("h2", { text: "Live status" }),
            el("p", { class: "error-text", text: err.message }),
            el("button", { class: "btn", type: "button", onclick: loadLive, text: "Try again" })
          ));
        } else {
          showBanner(err.message, "error");
        }
      }
    } finally {
      state.liveLoading = false;
    }
  }

  function renderLive(data) {
    const root = clear($("view-live"));
    const s = data.state || {};
    const risk = data.risk || {};
    const status = s.status || "NO STATUS SAVED YET";
    const tone = statusTone(status);

    // --- Big status card ---
    const statusCard = el("div", { class: "card status-card " + tone });
    const statusLine = el("div", { class: "status-line" },
      el("span", { class: "dot " + tone }),
      el("span", { class: "status-big", text: status })
    );
    statusCard.appendChild(statusLine);
    statusCard.appendChild(el("div", { class: "actions-row" },
      el("span", { class: "chip " + (data.bot_alive ? "good" : "bad"), text: data.bot_alive ? "Bot heartbeat live" : "Bot heartbeat stale or missing" }),
      el("span", { class: "chip", text: "Session: " + valueOrDash(s.session_date) }),
      el("span", { class: "chip", text: "QQQ: " + price(s.qqq_price) }),
      el("span", { class: "chip", text: "Market: " + (s.market_open ? "open" : "closed") })
    ));
    const heartbeatText = s.heartbeat
      ? "Last heartbeat (New York / Dubai): " + (data.heartbeat_both || timeLocal(s.heartbeat))
      : "No heartbeat saved yet. Start the bot with: python -m bot run";
    statusCard.appendChild(el("p", { class: "small muted", text: heartbeatText }));
    if (s.entries_block_reason) {
      statusCard.appendChild(el("p", { class: "warn-text", text: "Entries blocked: " + blockReasonText(s.entries_block_reason) + " (" + s.entries_block_reason + ")" }));
    } else if (data.bot_alive) {
      statusCard.appendChild(el("p", { class: "small muted", text: blockReasonText(null) }));
    }
    statusCard.appendChild(el("p", { class: "small muted", text: s.data_source || "Data: QQQ bars IEX; option quotes indicative." }));
    root.appendChild(statusCard);

    // --- Risk and commands ---
    const grid = el("div", { class: "grid-2" });

    const riskCard = el("div", { class: "card" });
    riskCard.appendChild(el("h3", { text: "Today's profit against the daily loss limit" }));
    const dayPnl = num(risk.day_pnl);
    const limit = num(risk.daily_limit_dollars) || 0;
    riskCard.appendChild(el("div", { class: "stat-label", text: "Today's profit or loss (realized + open)" }));
    riskCard.appendChild(el("div", { class: "stat-value " + pnlClass(dayPnl), text: money(dayPnl, true) }));
    const realized = num(risk.realized_pnl) || 0;
    const unrealized = num(risk.unrealized_pnl) || 0;
    riskCard.appendChild(el("p", { class: "small muted", text: "Closed trades: " + money(realized, true) + " · Open trade mark: " + money(unrealized, true) }));

    const usedFraction = limit > 0 && dayPnl !== null ? Math.min(1, Math.max(0, -dayPnl / limit)) : 0;
    const progress = el("progress", { class: "loss-progress" + (usedFraction >= 1 ? " full" : ""), max: "100", value: String(Math.round(usedFraction * 10000) / 100) });
    riskCard.appendChild(el("div", { class: "progress-wrap" }, progress));
    const remaining = Math.max(0, limit + Math.min(0, dayPnl || 0));
    riskCard.appendChild(el("p", { class: "small" },
      "Loss budget used: " + money(Math.min(0, dayPnl || 0) < 0 ? -dayPnl : 0) + " of " + money(limit) +
      ". Remaining before stop: " + money(remaining) + "."
    ));
    riskCard.appendChild(el("p", { class: "small muted", text: "If today's loss reaches " + money(-limit) + ", the bot closes everything and blocks entries until the next session." }));
    if (risk.stopped_for_day) {
      riskCard.appendChild(el("p", { class: "bad-text", text: "STOPPED FOR THE DAY: " + (risk.stopped_reason || "risk rule") + ". The lock is saved in the database and survives a restart." }));
    }
    riskCard.appendChild(el("p", { class: "small muted", text: "Trades today: " + valueOrDash(risk.trades_count) + " · Consecutive losses: " + valueOrDash(risk.consecutive_losses) }));
    grid.appendChild(riskCard);

    const commandCard = el("div", { class: "card" });
    commandCard.appendChild(el("h3", { text: "Bot controls" }));
    commandCard.appendChild(el("p", { class: "small muted", text: "Commands are sent to the bot through files in runtime/control and are applied on its next tick. Every command needs confirmation. The bot is paper-only." }));
    const actions = el("div", { class: "actions-row" });
    const pauseBtn = el("button", { class: "btn", type: "button", text: "Pause entries", onclick: () => sendCommand("pause", "Pause new entries? The open trade will still be managed and exited by its rules.") });
    const resumeBtn = el("button", { class: "btn", type: "button", text: "Resume entries", onclick: () => sendCommand("resume", "Resume new entries? If the daily risk lock is active, entries stay blocked until the next session.") });
    const flattenBtn = el("button", { class: "btn danger", type: "button", text: "Flatten everything now", onclick: () => sendCommand("flatten", "Close the open position at market and pause entries? This creates a KILL_SWITCH exit in the paper account.") });
    actions.appendChild(pauseBtn);
    actions.appendChild(resumeBtn);
    actions.appendChild(flattenBtn);
    commandCard.appendChild(actions);
    if (s.paused || s.kill_switch) {
      commandCard.appendChild(el("p", { class: "small warn-text", text: "The bot is currently paused or the kill switch is active." }));
    }
    commandCard.appendChild(el("p", { class: "small muted", text: "Pause blocks new entries only. Flatten closes the open trade and pauses entries. Resume allows new entries again if no risk rule or STOP file blocks them." }));
    grid.appendChild(commandCard);
    root.appendChild(grid);

    // --- Open trade card ---
    const tradeCard = el("div", { class: "card" });
    const open = data.open_trade;
    if (!open) {
      tradeCard.appendChild(el("h3", { text: "Current trade" }));
      tradeCard.appendChild(el("p", { text: "No open position. The bot is waiting for a 1-minute QQQ candle to close above or below all four lines (EMA9, EMA21, EMA50 and VWAP) with every guard passing." }));
    } else {
      const head = el("div", { class: "card-head" },
        el("h3", { text: "Open trade #" + open.id + " · " + open.direction + " " + open.qty + " x " + open.contract_symbol }),
        el("button", { class: "btn small-btn", type: "button", text: "Full trade view", onclick: () => openTrade(open.id) })
      );
      tradeCard.appendChild(head);
      tradeCard.appendChild(el("p", { class: "small muted", text: "Entry " + price(open.entry_price) + " at " + (open.entry_time_both || timeLocal(open.entry_time)) }));
      if (open.entry_plain_english) {
        tradeCard.appendChild(el("div", { class: "plain-box" }, el("strong", { text: "Why it was bought" }), open.entry_plain_english));
      }
      const snap = open.latest_snapshot;
      const plan = open.stop_plan || {};
      if (snap) {
        const metrics = el("div", { class: "grid-3" });
        function metric(label, value, cls, sub) {
          const box = el("div", null,
            el("div", { class: "stat-label", text: label }),
            el("div", { class: "stat-value " + (cls || ""), text: value }),
            sub ? el("div", { class: "stat-sub", text: sub }) : null
          );
          metrics.appendChild(box);
        }
        metric("Option mark (mid)", price(snap.mark), "", "Bid " + price(snap.option_bid) + " / Ask " + price(snap.option_ask));
        metric("Profit / loss", money(snap.pnl_dollars, true) + " (" + pct(snap.pnl_pct, true) + ")", pnlClass(snap.pnl_dollars), "Peak mark " + price(snap.peak));
        metric("Stop now", price(snap.stop), "warn-text", String(snap.stop_rule || "") + " · distance " + price(snap.distance_to_stop));
        tradeCard.appendChild(metrics);

        tradeCard.appendChild(el("div", { class: "plain-box" },
          el("strong", { text: "Current stop reason (" + valueOrDash(snap.stop_rule) + ")" }),
          stopRuleText(snap.stop_rule)
        ));

        tradeCard.appendChild(el("h4", { text: "Stop ladder" }));
        const list = el("ul", { class: "steps" });
        const peak = num(snap.peak);
        const lockTrigger = num(plan.lock_trigger_price);
        const trailActivation = num(plan.trail_activation_price);
        const lockArmed = peak !== null && lockTrigger !== null && peak >= lockTrigger;
        const trailArmed = peak !== null && trailActivation !== null && peak >= trailActivation;
        list.appendChild(el("li", { text: "Initial stop at " + price(plan.initial_stop) + " = fill price x 0.75. Always armed from the moment the trade opens." }));
        list.appendChild(el("li", { text: "Profit lock: when the peak mark reaches " + price(plan.lock_trigger_price) + " (fill x 1.20), the stop rises to at least " + price(plan.lock_floor_price) + " (fill x 1.05). " + (lockArmed ? "ARMED." : "Not armed yet.") }));
        list.appendChild(el("li", { text: "Trailing stop: when the peak mark reaches " + price(plan.trail_activation_price) + " (fill x 1.30), the stop follows the peak, " + (num(plan.trail_distance_pct) !== null ? (num(plan.trail_distance_pct) * 100).toFixed(0) + "%" : "12%") + " below it. " + (trailArmed ? "ARMED." : "Not armed yet.") }));
        let brokerText = "Broker-side protective stop (crash insurance): ";
        if (plan.broker_stop_active && plan.broker_stop_id) brokerText += "active, order " + plan.broker_stop_id + ".";
        else if (plan.broker_stop_absent_reason) brokerText += "not active: " + plan.broker_stop_absent_reason + ". The software stop is still the primary control.";
        else brokerText += "not active. The software stop is still the primary control.";
        list.appendChild(el("li", { text: brokerText }));
        tradeCard.appendChild(list);
      } else {
        tradeCard.appendChild(el("p", { class: "muted", text: "No price snapshot has been saved yet for this open trade." }));
      }
      tradeCard.appendChild(el("p", { class: "small muted", text: "Latest snapshot: " + (snap && snap.ts_both ? snap.ts_both : (snap ? timeLocal(snap.ts) : "—")) }));
    }
    root.appendChild(tradeCard);

    // --- Warnings ---
    const warningsCard = el("div", { class: "card" });
    warningsCard.appendChild(el("h3", { text: "Recent warnings and feed messages" }));
    const warnings = Array.isArray(s.warnings) ? s.warnings.slice().reverse() : [];
    if (!warnings.length) {
      warningsCard.appendChild(el("p", { class: "small muted", text: "No warnings recorded." }));
    } else {
      const ul = el("ul", { class: "list-plain" });
      for (const warning of warnings) {
        ul.appendChild(el("li", null,
          el("div", { class: "small muted", text: valueOrDash(warning.ts_both || timeLocal(warning.ts)) }),
          el("div", null, el("span", { class: "chip warn", text: valueOrDash(warning.code) }), " ", valueOrDash(warning.message))
        ));
      }
      warningsCard.appendChild(ul);
    }
    root.appendChild(warningsCard);
  }

  async function sendCommand(command, question) {
    if (!window.confirm(question)) return;
    try {
      const result = await api("/api/command", {
        method: "POST",
        headers: { "X-Confirm": "yes" },
        body: JSON.stringify({ command: command }),
      });
      showBanner(result.message || ("Command '" + command + "' queued."), "success");
      setTimeout(loadLive, 1500);
    } catch (err) {
      showBanner(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // Trades list
  // ------------------------------------------------------------------
  async function loadTrades() {
    const root = clear($("view-trades"));
    root.appendChild(el("div", { class: "card" }, el("p", { class: "muted", text: "Loading trades..." })));
    try {
      const data = await api("/api/trades?limit=200");
      renderTrades(data.trades || []);
    } catch (err) {
      clear(root).appendChild(el("div", { class: "card" },
        el("p", { class: "error-text", text: err.message }),
        el("button", { class: "btn", type: "button", text: "Try again", onclick: loadTrades })
      ));
    }
  }

  function renderTrades(trades) {
    const root = clear($("view-trades"));
    const card = el("div", { class: "card" });
    const head = el("div", { class: "card-head" },
      el("div", null,
        el("h2", { text: "Trades" }),
        el("p", { class: "small muted", text: "Every trade the bot opened in the paper account. Click Details for the full story and charts." })
      ),
      el("button", { class: "btn small-btn", type: "button", text: "Refresh", onclick: loadTrades })
    );
    card.appendChild(head);
    if (!trades.length) {
      card.appendChild(el("p", { class: "muted", text: "No trades yet. When a valid cross passes every guard, the trade will appear here with its journal." }));
      root.appendChild(card);
      return;
    }
    const table = el("table");
    table.appendChild(el("thead", null, el("tr", null,
      el("th", { text: "Opened (New York / Dubai)" }),
      el("th", { text: "Trade" }),
      el("th", { class: "num", text: "Entry" }),
      el("th", { class: "num", text: "Exit" }),
      el("th", { class: "num", text: "Profit / loss" }),
      el("th", { class: "num", text: "R" }),
      el("th", { text: "Exit reason" }),
      el("th", { text: "" })
    )));
    const tbody = el("tbody");
    for (const trade of trades) {
      const tr = el("tr", null,
        el("td", { class: "small" }, trade.entry_time_both || timeLocal(trade.entry_time)),
        el("td", null,
          el("strong", { text: (trade.direction || "?") + " " + (trade.qty || "?") + " x " + (trade.contract_symbol || "?") }),
          el("div", { class: "small muted", text: "Trade #" + trade.id + " · " + (trade.status || "") })
        ),
        el("td", { class: "num" }, price(trade.entry_price)),
        el("td", { class: "num" }, trade.exit_price ? price(trade.exit_price) : "—"),
        el("td", { class: "num " + pnlClass(trade.pnl) },
          trade.pnl !== null && trade.pnl !== undefined ? money(trade.pnl, true) : "—",
          el("div", { class: "small muted", text: trade.pnl_pct !== null && trade.pnl_pct !== undefined ? pct(trade.pnl_pct, true) : "" })
        ),
        el("td", { class: "num" }, trade.r_multiple !== null && trade.r_multiple !== undefined ? plainNumber(trade.r_multiple, 2) + "R" : "—"),
        el("td", null, trade.exit_reason ? el("span", { class: "chip", text: trade.exit_reason }) : el("span", { class: "chip good", text: "OPEN" })),
        el("td", null, el("button", { class: "btn small-btn", type: "button", text: "Details", onclick: () => openTrade(trade.id) }))
      );
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    card.appendChild(el("div", { class: "table-wrap" }, table));
    root.appendChild(card);
  }

  // ------------------------------------------------------------------
  // Trade detail
  // ------------------------------------------------------------------
  async function openTrade(tradeId) {
    stopLivePolling();
    state.currentTradeId = tradeId;
    state.lastTradeDetail = null;
    state.view = "trade-detail";
    clearCharts();
    showOnly("view-trade-detail");
    setActiveTab("trade-detail");
    hideBanner();
    window.scrollTo(0, 0);
    const root = clear($("view-trade-detail"));
    root.appendChild(el("div", { class: "card" }, el("p", { class: "muted", text: "Loading trade #" + tradeId + "..." })));
    try {
      const data = await api("/api/trades/" + tradeId);
      state.lastTradeDetail = data;
      renderTradeDetail(data);
    } catch (err) {
      clear(root).appendChild(el("div", { class: "card" },
        el("button", { class: "btn small-btn", type: "button", text: "Back to trades", onclick: () => setView("trades") }),
        el("p", { class: "error-text", text: err.message })
      ));
    }
  }

  function kvList(pairs) {
    const dl = el("dl", { class: "kv" });
    for (const [key, value] of pairs) {
      if (value === null || value === undefined || value === "") continue;
      dl.appendChild(el("dt", { text: key }));
      if (value instanceof Node) dl.appendChild(el("dd", null, value));
      else dl.appendChild(el("dd", { text: String(value) }));
    }
    return dl;
  }

  function renderTradeDetail(data) {
    const root = clear($("view-trade-detail"));
    clearCharts();
    const trade = data.trade || {};
    const detail = data.detail || {};
    const chart = data.chart || {};
    const why = detail.why || {};
    const order = detail.order || {};
    const exitInfo = detail.exit || {};
    const events = data.events || [];
    const snapshots = data.snapshots || [];
    const orders = data.orders || [];

    const top = el("div", { class: "card" });
    top.appendChild(el("div", { class: "card-head" },
      el("div", null,
        el("button", { class: "link-btn", type: "button", text: "← Back to trades", onclick: () => setView("trades") }),
        el("h2", { text: "Trade #" + trade.id + " · " + (trade.direction || "") + " " + (trade.qty || "") + " x " + (trade.contract_symbol || "") })
      ),
      el("div", { class: "actions-row" },
        el("span", { class: "chip " + (trade.status === "OPEN" ? "good" : ""), text: trade.status || "" }),
        el("button", { class: "btn small-btn", type: "button", text: "Refresh", onclick: () => openTrade(trade.id) })
      )
    ));
    top.appendChild(el("p", { class: "small muted", text: "Opened " + (trade.entry_time_both || timeLocal(trade.entry_time)) + (trade.exit_time ? " · Closed " + (trade.exit_time_both || timeLocal(trade.exit_time)) : " · Still open") }));
    if (trade.entry_plain_english) {
      top.appendChild(el("div", { class: "plain-box" }, el("strong", { text: "Why it was bought" }), trade.entry_plain_english));
    }
    if (trade.exit_plain_english || exitInfo.plain_english) {
      top.appendChild(el("div", { class: "plain-box" }, el("strong", { text: "Why and how it closed" }), trade.exit_plain_english || exitInfo.plain_english));
    } else if (trade.status === "OPEN") {
      top.appendChild(el("p", { class: "small muted", text: "This trade is still open. The exit story will appear after it closes." }));
    }
    root.appendChild(top);

    const summary = el("div", { class: "card" });
    summary.appendChild(el("h3", { text: "Summary" }));
    const stats = el("div", { class: "grid-3" });
    function addStat(label, value, cls, sub) {
      stats.appendChild(el("div", null,
        el("div", { class: "stat-label", text: label }),
        el("div", { class: "stat-value " + (cls || ""), text: value }),
        sub ? el("div", { class: "stat-sub", text: sub }) : null
      ));
    }
    addStat("Entry", price(trade.entry_price), "", (trade.direction || "") + " " + (trade.qty || "") + " contract(s)");
    addStat("Exit", trade.exit_price !== null && trade.exit_price !== undefined ? price(trade.exit_price) : "—", "", trade.exit_reason || (trade.status === "OPEN" ? "Still open" : "—"));
    addStat("Profit / loss", trade.pnl !== null && trade.pnl !== undefined ? money(trade.pnl, true) : "—", pnlClass(trade.pnl), (trade.pnl_pct !== null && trade.pnl_pct !== undefined ? pct(trade.pnl_pct, true) : "—") + (trade.r_multiple !== null && trade.r_multiple !== undefined ? " · " + plainNumber(trade.r_multiple, 2) + "R" : ""));
    summary.appendChild(stats);
    if (exitInfo.reason || exitInfo.fill_price) {
      summary.appendChild(kvList([
        ["Exit reason", exitInfo.reason || trade.exit_reason],
        ["Exit fill", exitInfo.fill_price ? price(exitInfo.fill_price) : null],
        ["Exit time", exitInfo.fill_time ? timeLocal(exitInfo.fill_time) : null],
        ["Best point (MFE)", exitInfo.mfe_dollars !== undefined ? money(exitInfo.mfe_dollars, true) + " (" + pct(exitInfo.mfe_pct, true) + ")" : null],
        ["Worst point (MAE)", exitInfo.mae_dollars !== undefined ? money(exitInfo.mae_dollars, true) + " (" + pct(exitInfo.mae_pct, true) + ")" : null],
        ["Time in trade", exitInfo.time_in_trade || detail.exit_time_in_trade || null],
      ]));
    }
    root.appendChild(summary);

    // Charts
    const chartCard = el("div", { class: "card" });
    chartCard.appendChild(el("h3", { text: "QQQ price with entry, stop changes and exit" }));
    const legend = el("div", { class: "chart-legend" },
      legendItem("ema9", "EMA 9"), legendItem("ema21", "EMA 21"), legendItem("ema50", "EMA 50"),
      legendItem("vwap", "VWAP"), legendItem("entry", "Entry"), legendItem("exit", "Exit"), legendItem("stopchange", "Stop change")
    );
    chartCard.appendChild(legend);
    const qqqChartBox = el("div", { class: "chart-box tall" });
    chartCard.appendChild(qqqChartBox);
    chartCard.appendChild(el("p", { class: "chart-note", text: "Candles are 1-minute QQQ bars from the IEX feed. Lines are EMA 9, 21, 50 and session VWAP. Stop changes are small circles at the bar when the stop rose. Chart times follow this device's local timezone." }));
    root.appendChild(chartCard);

    const optionCard = el("div", { class: "card" });
    optionCard.appendChild(el("h3", { text: "Option mark against the stop" }));
    optionCard.appendChild(el("div", { class: "chart-legend" }, legendItem("mark", "Option mid mark"), legendItem("stop", "Software stop")));
    const optionChartBox = el("div", { class: "chart-box" });
    optionCard.appendChild(optionChartBox);
    optionCard.appendChild(el("p", { class: "chart-note", text: "The mark is the option quote mid price. The stop line only rises. When the mark touches the stop, the exit code closes the trade (or the broker stop fills as crash insurance)." }));
    root.appendChild(optionCard);

    // Why bought
    const whyCard = el("div", { class: "card" });
    whyCard.appendChild(el("h3", { text: "Why it was bought" }));
    if (why.plain_english) whyCard.appendChild(el("div", { class: "plain-box", text: why.plain_english }));
    const bar = why.bar;
    if (bar) {
      whyCard.appendChild(kvList([
        ["Bar time (New York / Dubai)", bar.timestamp_both || timeLocal(bar.timestamp)],
        ["Open / High / Low / Close", price(bar.open) + " / " + price(bar.high) + " / " + price(bar.low) + " / " + price(bar.close)],
        ["Volume (IEX)", valueOrDash(bar.volume)],
        ["Data source", why.data_source || "IEX bars / indicative option quotes"],
      ]));
    }
    if (why.indicators) {
      const lines = ["ema9", "ema21", "ema50", "vwap"];
      const table = el("table");
      table.appendChild(el("thead", null, el("tr", null,
        el("th", { text: "Line" }), el("th", { class: "num", text: "Value" }),
        el("th", { class: "num", text: "Close minus line" }), el("th", { class: "num", text: "% distance" })
      )));
      const tbody = el("tbody");
      for (const line of lines) {
        tbody.appendChild(el("tr", null,
          el("td", { text: line.toUpperCase() }),
          el("td", { class: "num" }, price(why.indicators[line])),
          el("td", { class: "num" }, why.distances_dollars && why.distances_dollars[line] !== undefined ? money(why.distances_dollars[line], true) : "—"),
          el("td", { class: "num" }, why.distances_pct && why.distances_pct[line] !== undefined ? pct(why.distances_pct[line], true) : "—")
        ));
      }
      table.appendChild(tbody);
      whyCard.appendChild(el("div", { class: "table-wrap" }, table));
    }
    if (why.previous) {
      const prev = why.previous;
      whyCard.appendChild(el("p", { class: "small muted", text: "Previous bar closed at " + price(prev.close) + ". Above all four lines: " + (prev.above_all ? "yes" : "no") + ". Below all four lines: " + (prev.below_all ? "yes" : "no") + "." }));
    }
    if (Array.isArray(why.guards) && why.guards.length) {
      const guardsList = el("ul", { class: "steps" });
      for (const guard of why.guards) {
        guardsList.appendChild(el("li", { class: guard.passed ? "good-text" : "warn-text", text: (guard.passed ? "PASS " : "BLOCK ") + (guard.guard || "guard") + (guard.note ? " — " + guard.note : "") }));
      }
      whyCard.appendChild(el("h4", { text: "Guards checked" }));
      whyCard.appendChild(guardsList);
    }
    if (Array.isArray(why.warnings) && why.warnings.length) {
      whyCard.appendChild(el("p", { class: "small warn-text", text: "Data warnings at entry: " + why.warnings.join("; ") }));
    }
    root.appendChild(whyCard);

    // Order
    const orderCard = el("div", { class: "card" });
    orderCard.appendChild(el("h3", { text: "The order" }));
    const contract = order.contract || {};
    orderCard.appendChild(kvList([
      ["Contract", (contract.symbol || "") + " (" + (contract.contract_type || "") + ", strike " + (contract.strike_price || "?") + ", expires " + (contract.expiration_date || "?") + ")"],
      ["Quantity", order.quantity !== undefined ? order.quantity + " contract(s)" : null],
      ["Bid / Ask / Mid at decision", order.bid !== undefined ? price(order.bid) + " / " + price(order.ask) + " / " + price(order.mid) : null],
      ["Limit price", order.limit_price !== undefined ? price(order.limit_price) : null],
      ["Fill price and time", order.fill_price !== undefined ? price(order.fill_price) + " at " + timeLocal(order.fill_time) : null],
      ["Slippage against the ask", order.slippage_vs_ask !== undefined ? money(order.slippage_vs_ask, true) : null],
      ["Spread at decision", order.spread !== undefined ? price(order.spread) : null],
      ["Order ids", Array.isArray(order.order_ids) ? order.order_ids.join(", ") : valueOrDash(order.order_ids)],
    ]));
    const plan = order.stop_plan;
    if (plan) {
      orderCard.appendChild(el("h4", { text: "Stop plan" }));
      orderCard.appendChild(kvList([
        ["Initial stop", price(plan.initial_stop)],
        ["Profit-lock trigger price", price(plan.lock_trigger_price)],
        ["Profit-lock floor price", price(plan.lock_floor_price)],
        ["Trailing activation price", price(plan.trail_activation_price)],
        ["Trail distance", plan.trail_distance_pct !== undefined ? pct(plan.trail_distance_pct) : null],
        ["Broker stop order id", plan.broker_stop_id || "none"],
        ["Broker stop active", plan.broker_stop_active ? "yes" : "no"],
        ["Broker stop absence reason", plan.broker_stop_absent_reason || null],
      ]));
    }
    root.appendChild(orderCard);

    // Holding events and snapshots
    const heldCard = el("div", { class: "card" });
    heldCard.appendChild(el("h3", { text: "How it was held" }));
    if (events.length) {
      const timeline = el("ul", { class: "timeline" });
      for (const event of events) {
        timeline.appendChild(el("li", null,
          el("div", { class: "event-time", text: event.ts_both || timeLocal(event.ts) }),
          el("div", { class: "event-type", text: event.event_type }),
          el("div", { text: event.message })
        ));
      }
      heldCard.appendChild(timeline);
    } else {
      heldCard.appendChild(el("p", { class: "muted", text: "No events recorded for this trade." }));
    }
    if (snapshots.length) {
      const details = el("details", null);
      details.appendChild(el("summary", { text: "Price snapshots while open (" + snapshots.length + ")" }));
      const table = el("table");
      table.appendChild(el("thead", null, el("tr", null,
        el("th", { text: "Time (NY / Dubai)" }), el("th", { class: "num", text: "QQQ" }),
        el("th", { class: "num", text: "Bid / Ask" }), el("th", { class: "num", text: "Mark" }),
        el("th", { class: "num", text: "P&L" }), el("th", { class: "num", text: "Peak" }),
        el("th", { class: "num", text: "Stop" }), el("th", { text: "Stop rule" }),
        el("th", { class: "num", text: "Distance to stop" }), el("th", { text: "Kind" })
      )));
      const tbody = el("tbody");
      for (const snap of snapshots) {
        tbody.appendChild(el("tr", null,
          el("td", { class: "small" }, snap.ts_both || timeLocal(snap.ts)),
          el("td", { class: "num" }, price(snap.qqq_price)),
          el("td", { class: "num" }, price(snap.option_bid) + " / " + price(snap.option_ask)),
          el("td", { class: "num" }, price(snap.mark)),
          el("td", { class: "num " + pnlClass(snap.pnl_dollars) }, money(snap.pnl_dollars, true) + " (" + pct(snap.pnl_pct, true) + ")"),
          el("td", { class: "num" }, price(snap.peak)),
          el("td", { class: "num" }, price(snap.stop)),
          el("td", { text: valueOrDash(snap.stop_rule) }),
          el("td", { class: "num" }, price(snap.distance_to_stop)),
          el("td", { text: valueOrDash(snap.kind) })
        ));
      }
      table.appendChild(tbody);
      details.appendChild(el("div", { class: "table-wrap" }, table));
      heldCard.appendChild(details);
    }
    root.appendChild(heldCard);

    // All orders
    const ordersCard = el("div", { class: "card" });
    ordersCard.appendChild(el("h3", { text: "Orders sent for this trade" }));
    if (!orders.length) {
      ordersCard.appendChild(el("p", { class: "muted", text: "No order rows recorded." }));
    } else {
      const table = el("table");
      table.appendChild(el("thead", null, el("tr", null,
        el("th", { text: "Time (NY / Dubai)" }), el("th", { text: "Role" }), el("th", { text: "Order id" }),
        el("th", { text: "Type / Side" }), el("th", { class: "num", text: "Qty / Filled" }),
        el("th", { class: "num", text: "Limit / Stop" }), el("th", { class: "num", text: "Fill price" }), el("th", { text: "Status" })
      )));
      const tbody = el("tbody");
      for (const ord of orders) {
        tbody.appendChild(el("tr", null,
          el("td", { class: "small" }, ord.ts_both || timeLocal(ord.ts)),
          el("td", { text: valueOrDash(ord.role) }),
          el("td", { class: "small" }, valueOrDash(ord.order_id)),
          el("td", { text: valueOrDash(ord.order_type) + " / " + valueOrDash(ord.side) }),
          el("td", { class: "num" }, valueOrDash(ord.qty) + " / " + valueOrDash(ord.filled_qty)),
          el("td", { class: "num" }, (ord.limit_price !== null && ord.limit_price !== undefined ? "L " + price(ord.limit_price) : "") + (ord.stop_price !== null && ord.stop_price !== undefined ? " S " + price(ord.stop_price) : "")),
          el("td", { class: "num" }, ord.filled_avg_price ? price(ord.filled_avg_price) : "—"),
          el("td", { text: valueOrDash(ord.status) })
        ));
      }
      table.appendChild(tbody);
      ordersCard.appendChild(el("div", { class: "table-wrap" }, table));
    }
    root.appendChild(ordersCard);

    // Draw charts after the DOM is attached. A timeout also works when the tab is hidden.
    setTimeout(() => {
      if (state.view !== "trade-detail" || state.lastTradeDetail !== data) return;
      drawQqqChart(qqqChartBox, chart, trade.direction);
      drawOptionChart(optionChartBox, chart);
    }, 0);
  }

  function legendItem(kind, label) {
    return el("span", { class: "legend-item" }, el("span", { class: "swatch " + kind }), label);
  }

  // ------------------------------------------------------------------
  // Charts (Lightweight Charts 5.4.0 from cdnjs)
  // ------------------------------------------------------------------
  function chartPalette() {
    const light = document.documentElement.dataset.theme === "light";
    return light
      ? { bg: "#ffffff", text: "#42526b", grid: "#e6ecf5", border: "#d8e0ee" }
      : { bg: "#121c30", text: "#9aa9c0", grid: "#22314b", border: "#2a3a56" };
  }

  function chartOptions(palette, width, height) {
    return {
      width: width, height: height,
      layout: { background: { type: "solid", color: palette.bg }, textColor: palette.text, fontFamily: "system-ui, sans-serif" },
      grid: { vertLines: { color: palette.grid }, horzLines: { color: palette.grid } },
      rightPriceScale: { borderColor: palette.border },
      timeScale: { borderColor: palette.border, timeVisible: true, secondsVisible: false },
      crosshair: { mode: 0 },
    };
  }

  function makeChart(container, palette) {
    const instance = window.LightweightCharts.createChart(
      container,
      chartOptions(palette, container.clientWidth || 800, container.clientHeight || 340)
    );
    state.charts.push({ chart: instance, container: container });
    return instance;
  }

  function uniqueSorted(points) {
    const byTime = new Map();
    for (const point of points) {
      if (point.time === null || point.time === undefined) continue;
      byTime.set(point.time, point);
    }
    return Array.from(byTime.values()).sort((a, b) => a.time - b.time);
  }

  function nearestBarTime(epoch, bars) {
    if (epoch === null || epoch === undefined || !bars.length) return null;
    let best = bars[0].time;
    for (const bar of bars) {
      if (bar.time <= epoch) best = bar.time;
      else break;
    }
    return best;
  }

  function drawQqqChart(container, chart, tradeDirection) {
    if (!window.LightweightCharts) {
      container.appendChild(el("p", { class: "muted", text: "Chart library could not load from cdnjs. Check your internet connection; the rest of the trade story is still shown." }));
      return;
    }
    const bars = (chart.qqq_bars || []).filter((b) => b.time !== null && b.time !== undefined);
    if (!bars.length) {
      container.appendChild(el("p", { class: "muted", text: "No QQQ bars were saved for this trade, so there is no chart to draw." }));
      return;
    }
    const palette = chartPalette();
    const lw = window.LightweightCharts;
    const instance = makeChart(container, palette);

    const candleSeries = instance.addSeries(lw.CandlestickSeries, {
      upColor: "#2fbf8f", downColor: "#ff6b6b", borderVisible: false,
      wickUpColor: "#2fbf8f", wickDownColor: "#ff6b6b",
    });
    candleSeries.setData(bars.map((b) => ({
      time: b.time, open: Number(b.open), high: Number(b.high), low: Number(b.low), close: Number(b.close),
    })));

    const lineDefs = [
      ["ema9", "#4f9cff"], ["ema21", "#f5a623"], ["ema50", "#b06cff"], ["vwap", "#2fbf8f"],
    ];
    for (const [key, color] of lineDefs) {
      const points = uniqueSorted(bars
        .filter((b) => num(b[key]) !== null)
        .map((b) => ({ time: b.time, value: Number(b[key]) })));
      if (!points.length) continue;
      const series = instance.addSeries(lw.LineSeries, {
        color: color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
      });
      series.setData(points);
    }

    // Entry, exit and stop-change markers, snapped to the nearest available bar time.
    const markers = [];
    const entry = chart.markers && chart.markers.entry;
    const exit = chart.markers && chart.markers.exit;
    const direction = tradeDirection || "";
    if (entry && entry.time !== null && entry.time !== undefined) {
      const t = nearestBarTime(entry.time, bars);
      if (t !== null) {
        markers.push({
          time: t, position: "belowBar", color: "#2fbf8f", shape: "arrowUp",
          text: "Entry " + price(entry.price) + (direction ? " " + direction : ""),
        });
      }
    }
    if (exit && exit.time !== null && exit.time !== undefined) {
      const t = nearestBarTime(exit.time, bars);
      if (t !== null) {
        markers.push({ time: t, position: "aboveBar", color: "#f5b955", shape: "arrowDown", text: "Exit " + price(exit.price) });
      }
    }
    const changesByBar = new Map();
    for (const change of chart.stop_changes || []) {
      const t = nearestBarTime(change.time, bars);
      if (t !== null) changesByBar.set(t, change.stop);
    }
    for (const [t, stop] of changesByBar.entries()) {
      markers.push({ time: t, position: "aboveBar", color: "#f5b955", shape: "circle", text: "Stop " + price(stop) });
    }
    markers.sort((a, b) => a.time - b.time);
    if (markers.length) {
      if (lw.createSeriesMarkers) lw.createSeriesMarkers(candleSeries, markers);
      else if (candleSeries.setMarkers) candleSeries.setMarkers(markers);
    }
    instance.timeScale().fitContent();
  }

  function drawOptionChart(container, chart) {
    if (!window.LightweightCharts) {
      container.appendChild(el("p", { class: "muted", text: "Chart library could not load from cdnjs. The option snapshots table still shows every mark and stop." }));
      return;
    }
    const snaps = chart.option_series || [];
    if (!snaps.length) {
      container.appendChild(el("p", { class: "muted", text: "No option price snapshots were saved for this trade yet." }));
      return;
    }
    const palette = chartPalette();
    const lw = window.LightweightCharts;
    const instance = makeChart(container, palette);

    const markPoints = uniqueSorted(snaps
      .filter((s) => s.time !== null && s.time !== undefined && num(s.mark) !== null)
      .map((s) => ({ time: s.time, value: Number(s.mark) })));
    const stopPoints = uniqueSorted(snaps
      .filter((s) => s.time !== null && s.time !== undefined && num(s.stop) !== null)
      .map((s) => ({ time: s.time, value: Number(s.stop) })));

    if (markPoints.length) {
      const markSeries = instance.addSeries(lw.LineSeries, { color: "#4f9cff", lineWidth: 2, priceLineVisible: false });
      markSeries.setData(markPoints);
    }
    if (stopPoints.length) {
      const lineType = (lw.LineType && lw.LineType.WithSteps) || 0;
      const stopSeries = instance.addSeries(lw.LineSeries, {
        color: "#ff6b6b", lineWidth: 2, lineType: lineType, lineStyle: 0, priceLineVisible: false,
      });
      stopSeries.setData(stopPoints);
    }
    instance.timeScale().fitContent();
  }

  // ------------------------------------------------------------------
  // Signals
  // ------------------------------------------------------------------
  async function loadSignals() {
    const root = clear($("view-signals"));
    root.appendChild(el("div", { class: "card" }, el("p", { class: "muted", text: "Loading signals..." })));
    try {
      const data = await api("/api/signals?limit=300");
      renderSignals(data.signals || []);
    } catch (err) {
      clear(root).appendChild(el("div", { class: "card" },
        el("p", { class: "error-text", text: err.message }),
        el("button", { class: "btn", type: "button", text: "Try again", onclick: loadSignals })
      ));
    }
  }

  function renderSignals(signals) {
    const root = clear($("view-signals"));
    const card = el("div", { class: "card" });
    card.appendChild(el("div", { class: "card-head" },
      el("div", null,
        el("h2", { text: "Signals, including rejected ones" }),
        el("p", { class: "small muted", text: "A signal is a 1-minute QQQ bar closing above all four lines (call) or below all four (put) after the previous bar was not. Every signal is logged with its result. A rejected signal is never retried." })
      ),
      el("button", { class: "btn small-btn", type: "button", text: "Refresh", onclick: loadSignals })
    ));
    if (!signals.length) {
      card.appendChild(el("p", { class: "muted", text: "No signals yet. They appear on the first close above or below all four lines." }));
      root.appendChild(card);
      return;
    }
    const table = el("table");
    table.appendChild(el("thead", null, el("tr", null,
      el("th", { text: "Bar time (New York / Dubai)" }), el("th", { text: "Direction" }),
      el("th", { class: "num", text: "QQQ close" }), el("th", { text: "Result" }),
      el("th", { text: "Reason" }), el("th", { text: "Guards and notes" })
    )));
    const tbody = el("tbody");
    for (const signal of signals) {
      const detail = signal.detail || {};
      const guards = Array.isArray(detail.guards) ? detail.guards : [];
      const failed = guards.filter((g) => !g.passed);
      const notes = failed.length
        ? failed.map((g) => (g.guard || "GUARD") + (g.note ? ": " + g.note : "")).join(" · ")
        : (detail.final_note || detail.note || "");
      tbody.appendChild(el("tr", null,
        el("td", { class: "small" }, signal.ts_both || timeLocal(signal.ts)),
        el("td", null, el("span", { class: "chip " + (signal.direction === "CALL" ? "good" : "bad"), text: signal.direction || "" })),
        el("td", { class: "num" }, price(signal.close)),
        el("td", null, el("span", { class: "chip " + (signal.taken ? "good" : "warn"), text: signal.taken ? "TAKEN" : "REJECTED" })),
        el("td", null,
          el("div", null, valueOrDash(signal.reason)),
          el("div", { class: "small muted", text: signalReasonText(signal.reason) })
        ),
        el("td", { class: "small" }, notes || "—")
      ));
    }
    table.appendChild(tbody);
    card.appendChild(el("div", { class: "table-wrap" }, table));
    root.appendChild(card);
  }

  // ------------------------------------------------------------------
  // Learn page
  // ------------------------------------------------------------------
  const GLOSSARY = [
    ["Call option", "A contract that tends to gain value when QQQ rises. The bot buys a call when price crosses up through all four lines."],
    ["Put option", "A contract that tends to gain value when QQQ falls. The bot buys a put when price crosses down through all four lines."],
    ["Premium", "The price of the option per share. One contract controls 100 shares, so a $2.00 premium costs $200 per contract."],
    ["Strike price", "The fixed QQQ price written into the option contract. The bot picks the strike nearest to the current QQQ price."],
    ["Expiration date", "The day the option stops existing. The bot only picks options 1 to 7 days away and closes before the session ends, so it never holds into expiration."],
    ["OCC symbol", "The option's official name, for example QQQ261218C00612000: QQQ, 18 Dec 2026, Call, strike 612.000."],
    ["Bid", "The highest price a buyer is currently offering. Selling at the bid is usually quick."],
    ["Ask", "The lowest price a seller is asking. Buying at the ask is usually quick."],
    ["Mid price", "Halfway between bid and ask. The bot marks the trade at the mid price, but pays the ask when buying."],
    ["Spread", "Ask minus bid. A wide spread is expensive to cross, so the bot skips trades when the spread is above its limits."],
    ["Indicative option quotes", "The free Alpaca option quote feed. They are approximate and delayed, not real OPRA quotes, so paper fills and exits are approximate."],
    ["IEX stock data", "The free Alpaca stock feed, which covers only part of total market volume. The bot uses IEX 1-minute bars and labels them IEX."],
    ["OPRA", "The official US options data feed with real-time quotes. It needs Alpaca's paid Algo Trader Plus plan."],
    ["1-minute candle (bar)", "One line of price data for one minute: open, high, low, close and volume. The bot only uses closed bars, never a forming bar."],
    ["Look-ahead", "Using information from the future. The bot decides only from candles that have already closed."],
    ["EMA", "Exponential moving average: a smoothed average that reacts more to recent prices. The bot uses EMA 9, 21 and 50."],
    ["VWAP", "Volume-weighted average price, calculated by the bot from 9:30 New York time each day. It resets every session."],
    ["Cross", "When price moves from one side of the lines to the other. The bot needs a fresh close above all four lines for calls, or below all four for puts."],
    ["ATR", "Average true range: a measure of how much QQQ usually moves. The signal report uses ATR to compare moves fairly across days."],
    ["Limit order", "An order with a maximum buy price or minimum sell price. The entry uses a limit at the ask plus one cent."],
    ["Market order", "An order that fills at the current best price. The bot uses it only as a fallback to get out."],
    ["Stop loss", "A price where the bot exits to limit a loss. The initial stop is 25% below the entry fill."],
    ["Profit lock", "Once the option mark reaches 20% above entry, the stop rises to at least 5% above entry to protect a gain."],
    ["Trailing stop", "Once the mark reaches 30% above entry, the stop follows the peak, 12% below it, and only rises."],
    ["Broker stop", "A protective sell order resting at Alpaca as crash insurance. The software stop is still the main control. Alpaca does not support trailing stops or bracket/OCO orders for options."],
    ["Daily loss limit", "If today's loss reaches 1% of the previous day's equity, the bot closes everything, stops for the day and saves that lock in the database."],
    ["Cooldown", "After a stop-based exit, the bot waits 5 minutes before taking another entry."],
    ["Slippage", "The difference between the price you expected and the fill price. Sizing includes a $0.02 slippage allowance."],
    ["MFE (best point)", "The most the trade was worth in profit at any point while it was open."],
    ["MAE (worst point)", "The worst unrealized loss the trade showed while it was open."],
    ["R multiple", "Profit divided by the dollars risked at entry. +1R means the trade made as much as it risked."],
    ["P&L", "Profit and loss in dollars. The dashboard shows closed and still-open trades separately."],
    ["Reconciliation", "Comparing the bot's database with Alpaca's real positions and orders. Orphan positions are flattened and stale orders are canceled."],
    ["Kill switch / flatten", "An emergency command that closes everything and pauses new entries. It is triggered by the STOP file, python -m bot flatten, or the dashboard Flatten button."],
    ["Paper trading", "Simulated trading with fake money at Alpaca. No live trading exists anywhere in QQQ Pilot."],
    ["Watchdog / stale data", "If no valid option quote arrives for 30 seconds the bot warns; after 90 seconds it closes the position with DATA_STALE. Stale QQQ bars pause new entries."],
  ];

  function renderLearn() {
    const root = clear($("view-learn"));

    const intro = el("div", { class: "card" });
    intro.appendChild(el("h2", { text: "Learn: what the bot does and what the words mean" }));
    intro.appendChild(el("p", { text: "QQQ Pilot is a learning exercise. It watches closed 1-minute QQQ candles. When price closes above EMA 9, EMA 21, EMA 50 and VWAP after the previous candle was not above all four, it buys a call option. When price closes below all four after the previous candle was not below all four, it buys a put. It never uses real money." }));
    intro.appendChild(el("p", { class: "muted", text: "Every trade has a stop from the moment it opens. Risk rules override signals: the daily loss limit, maximum trades, maximum consecutive losses, cooldown, spread limits and entry window can all block a signal. Every signal, taken or rejected, is in the Signals page with its reason." }));
    root.appendChild(intro);

    const flow = el("div", { class: "card" });
    flow.appendChild(el("h3", { text: "How a trade happens" }));
    const steps = el("ol", { class: "steps" });
    [
      "A closed 1-minute QQQ bar creates a cross signal. The bot logs it first.",
      "Guards are checked: session window, daily risk lock, cooldown, open position, fresh data.",
      "A QQQ option is chosen: nearest expiration 1 to 7 days out, then the strike nearest to QQQ. The quote must have a positive bid, an uncrossed spread and a mid between $0.50 and $10.00.",
      "Position size is calculated from the account equity, the option ask and the stop. Less than one contract means no trade.",
      "A buy-to-open limit order is sent. If it does not fill in 20 seconds it is canceled and any partial fill becomes the position.",
      "A software stop and (when possible) a broker protective stop are armed immediately. If the broker rejects the stop, the software stop remains and the dashboard shows a warning. If the settings require a broker stop, the bot closes at once.",
      "The bot marks the trade with every quote. The stop only rises: initial stop, profit lock, trailing stop. Opposite crosses, time stop, stale data, end of day, daily loss limit and the kill switch can also close it.",
      "The exit is sent as a limit sell near the bid, re-priced up to 3 times, then a market order. The broker stop is canceled first and its cancel is confirmed, so only one exit can fill.",
    ].forEach((text) => steps.appendChild(el("li", { text: text })));
    flow.appendChild(steps);
    root.appendChild(flow);

    const free = el("div", { class: "card" });
    free.appendChild(el("h3", { text: "Free data limits and paper trading" }));
    free.appendChild(el("p", { text: "The free Alpaca plan gives IEX stock prices and indicative option quotes. IEX is only a fraction of market volume, and indicative option quotes are approximations of real quotes. That means paper exits and fills are approximate. Real OPRA option quotes need Alpaca's paid Algo Trader Plus plan." }));
    free.appendChild(el("p", { class: "small muted", text: "Paper account rules and third-party behaviour can change. Check Alpaca's current documentation. The bot uses time in force day, single-leg option orders, and a client-side limit of 120 Alpaca calls per minute." }));
    root.appendChild(free);

    const glossaryCard = el("div", { class: "card" });
    glossaryCard.appendChild(el("h3", { text: "Words explained" }));
    const grid = el("div", { class: "glossary" });
    for (const [term, meaning] of GLOSSARY) {
      grid.appendChild(el("div", { class: "term-card" }, el("h4", { text: term }), el("p", { text: meaning })));
    }
    glossaryCard.appendChild(grid);
    root.appendChild(glossaryCard);
  }

  // ------------------------------------------------------------------
  // Theme and startup
  // ------------------------------------------------------------------
  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem(STORAGE_THEME, theme);
    const button = $("theme-toggle");
    if (button) button.textContent = theme === "dark" ? "Light theme" : "Dark theme";
    if (state.view === "trade-detail" && state.lastTradeDetail) renderTradeDetail(state.lastTradeDetail);
  }

  function init() {
    const savedTheme = localStorage.getItem(STORAGE_THEME) === "light" ? "light" : "dark";
    document.documentElement.dataset.theme = savedTheme;
    $("theme-toggle").textContent = savedTheme === "dark" ? "Light theme" : "Dark theme";

    $("theme-toggle").addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
      applyTheme(next);
    });
    $("logout-btn").addEventListener("click", lock);
    $("auth-form").addEventListener("submit", (event) => {
      event.preventDefault();
      const token = $("token-input").value.trim();
      if (token) unlock(token);
    });
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.addEventListener("click", () => setView(tab.dataset.view));
    });
    window.addEventListener("resize", resizeCharts);

    // Try a token saved for this tab.
    if (state.token) {
      $("auth-screen").hidden = true;
      $("app").hidden = false;
      api("/api/status")
        .then(() => setView("live"))
        .catch(() => {
          $("app").hidden = true;
          $("auth-screen").hidden = false;
        });
    } else {
      $("token-input").focus();
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
