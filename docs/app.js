// Gold SniperZ — dashboard controller.
// Rules for this file:
//  * All server-supplied text is inserted with textContent, never innerHTML.
//  * The token is kept in sessionStorage, or in localStorage only when the owner ticks "Remember on this device". It is never written to the repository.
//  * The UI never shows an order, position or close as done unless the backend says so.
import { NeuralGlobe } from "./globe.js";

const DEFAULT_API = "https://desktop-8gvrf5u.tail1bfa51.ts.net";
const LIVE_PHRASE = "I AUTHORIZE LIVE TRADING";
const RESUME_PHRASE = "RESUME ENTRIES";
const MODE_LABEL = {
  ANALYSIS_ONLY: { text: "ANALYSIS ONLY", note: "No orders can be placed", cls: "mode-analysis" },
  PAPER: { text: "PAPER", note: "Simulated fills at live quotes", cls: "mode-paper" },
  LIVE: { text: "LIVE", note: "Real orders to the broker", cls: "mode-live" },
};
const LOG_KINDS_FOR_NOTIFY = new Set(["connection", "emergency", "mode", "authorization", "rejected"]);

const $ = (id) => document.getElementById(id);
const state = {
  api: DEFAULT_API,
  token: sessionStorage.getItem("nt369.token") || localStorage.getItem("nt369.token") || "",
  status: null,
  selected: "XAUUSD",
  signal: null,
  preview: null,
  previewAt: 0,
  lastSeq: 0,
  events: [],
  ws: null,
  wsBackoff: 1000,
  busy: false,
};

// ------------------------------------------------------------------ helpers
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

function fmt(n, digits = 2) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
  return Number(n).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function clock(ts) {
  return new Date(ts * 1000).toLocaleTimeString("en-US", { hour12: false, timeZone: "America/New_York" }) + " ET";
}

function toast(message, level = "info") {
  const node = el("div", { class: `toast toast-${level}` }, message);
  $("toasts").append(node);
  setTimeout(() => node.remove(), 6000);
}

async function api(path, { method = "GET", body, idempotency } = {}) {
  const headers = { Authorization: `Bearer ${state.token}` };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (idempotency) headers["Idempotency-Key"] = idempotency;
  let res;
  // A request that takes longer than this is reported as slow, not as unreachable.
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 25000);
  try {
    res = await fetch(`${state.api}${path}`, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined, signal: controller.signal });
  } catch (err) {
    if (err.name === "AbortError")
      throw new Error(`${path} took longer than 25 seconds. The backend is busy; try again in a moment.`);
    throw new Error(`Could not reach ${path} on the backend. If this keeps happening, open ${state.api}/api/health on the PC's browser.`);
  } finally {
    clearTimeout(timer);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join("; ") : data.detail;
    const err = new Error(detail || `HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

// -------------------------------------------------------------------- globe
const globe = new NeuralGlobe($("globe"));
globe.setConnected(false);
globe.setPhase("DISCONNECTED");

// ------------------------------------------------------------------- header
function renderHeader(s) {
  $("max-open-wrap").hidden = s.mode === "ANALYSIS_ONLY";
  $("risk-wrap").hidden = s.mode === "ANALYSIS_ONLY";
  state.mode = s.mode;
  if (s.mode !== "ANALYSIS_ONLY") loadRiskPerTrade().catch(() => {});
  $("test-trade-wrap").hidden = s.mode !== "PAPER";   // test trades are demo only
  $("ticket-panel").hidden = s.mode !== "LIVE";
  const conn = s.connection;
  const connPill = $("conn-pill");
  connPill.textContent = conn;
  connPill.className = `pill conn-${conn.toLowerCase()}`;
  $("latency").textContent = s.latency_ms !== null && s.latency_ms !== undefined ? `${fmt(s.latency_ms, 0)} ms` : "—";
  const acct = s.account;
  $("acct-balance").textContent = acct ? `${fmt(acct.balance)} ${acct.currency}` : "—";
  $("acct-equity").textContent = acct ? `${fmt(acct.equity)} ${acct.currency}` : "—";

  const m = MODE_LABEL[s.mode] || MODE_LABEL.ANALYSIS_ONLY;
  const modePill = $("mode-pill");
  modePill.textContent = m.text;
  modePill.className = `pill ${m.cls}`;
  $("mode-note").textContent = m.note;

  $("agent-status").textContent = s.agent_status || "Idle";
  // While the scanner is running, the narration owns the phase label and the globe.
  if (!state.globePhase) $("phase-label").textContent = s.phase.replace(/_/g, " ");
  $("emergency-banner").hidden = !s.emergency_stop;
  $("emergency-reason").textContent = s.emergency_reason || "";
  $("emergency-btn").textContent = s.emergency_stop ? "RESUME ENTRIES" : "EMERGENCY STOP";
  $("emergency-btn").dataset.action = s.emergency_stop ? "resume" : "stop";

  // Globe state comes from the backend status snapshot, not from the UI.
  globe.setConnected(conn === "CONNECTED");
  globe.setEmergency(s.emergency_stop);
  globe.setPhase(state.globePhase || s.phase);
}

// ---------------------------------------------------------------- watchlist
function renderWatchlist(symbols) {
  const list = $("watchlist");
  list.replaceChildren();
  for (const s of symbols) {
    const row = el("button", { class: `watch-row${s.symbol === state.selected ? " active" : ""}`, type: "button",
      onclick: () => selectSymbol(s.symbol) });
    row.append(el("div", { class: "watch-sym" }, s.symbol));
    if (s.available && s.bid !== undefined) {
      row.append(el("div", { class: "watch-px" },
        el("span", { class: "bid" }, fmt(s.bid, s.digits)), el("span", { class: "ask" }, fmt(s.ask, s.digits))));
      row.append(el("div", { class: "watch-meta" },
        `spread ${fmt(s.spread_points, 1)} pts · quote ${s.quote_age_seconds}s`));
    } else {
      row.append(el("div", { class: "watch-meta muted" }, s.reason || "unavailable"));
    }
    list.append(row);
  }
}

function selectSymbol(symbol) {
  state.selected = symbol;
  $("analysis-symbol").textContent = symbol;
  document.querySelectorAll(".watch-row").forEach((r) => r.classList.toggle("active", r.querySelector(".watch-sym").textContent === symbol));
  state.signal = null;
  renderSignal();
  prefillTicket();
  // Every pair click moves the MT5 chart, whether or not the scanner is on.
  if (state.token) api("/api/agent/chart-switch", { method: "POST", body: { symbol } })
    .catch((err) => toast(`MT5 chart did not switch to ${symbol}: ${err.message}`, "warning"));
  // If the scanner is running, move it to the pair just clicked instead of leaving it on the old one.
  if ($("analyze-btn").dataset.scanning === "1") {
    api("/api/agent/scanner", { method: "POST", body: { enabled: true, symbol } })
      .then(() => { loadScanner(); refreshLive(); })
      .catch((err) => toast(err.message, "error"));
  }
}

// ------------------------------------------------------------------ analysis
const CONDITION_LABEL = { true: "MET", false: "NOT MET", null: "NOT EVALUATED" };

function renderSignal() {
  const box = $("conditions");
  box.replaceChildren();
  const scalp = state.scalp;
  if (scalp) {
    const key = scalp.valid ? "true" : "false";
    box.append(el("div", { class: `cond cond-${key}` },
      el("span", { class: "cond-name" }, "SCALP SETUP"),
      el("span", { class: "cond-state" }, scalp.valid ? `${scalp.direction} READY` : "NOT READY"),
      el("span", { class: "cond-detail" }, scalp.valid
        ? `Entry ${scalp.entry} · Stop ${scalp.stop} · Target ${scalp.target} · R:R ${scalp.reward_risk}`
        : scalp.reason)));
    for (const c of scalp.conditions) {
      const k = c.met === true ? "true" : c.met === false ? "false" : "null";
      box.append(el("div", { class: `cond cond-${k}` },
        el("span", { class: "cond-name" }, c.name),
        el("span", { class: "cond-state" }, CONDITION_LABEL[k]),
        el("span", { class: "cond-detail" }, c.detail)));
    }
  }
  const sig = state.signal;
  if (!sig) {
    if (!scalp) box.append(el("p", { class: "muted" }, "Run analysis to evaluate the enabled conditions for this symbol."));
    $("signal-summary").textContent = scalp ? (scalp.valid ? "Scalp setup ready" : "Scalp: no setup yet") : "No analysis yet";
    return;
  }
  $("signal-summary").textContent = sig.valid
    ? `${sig.direction} setup: all enabled conditions met`
    : sig.direction ? `${sig.direction} bias: not all conditions met` : "No valid setup";
  $("signal-summary").className = sig.valid ? "ok" : "muted";
  for (const c of sig.conditions) {
    const key = c.met === true ? "true" : c.met === false ? "false" : "null";
    box.append(el("div", { class: `cond cond-${key}` },
      el("span", { class: "cond-name" }, c.name.replace(/_/g, " ")),
      el("span", { class: "cond-state" }, CONDITION_LABEL[key]),
      el("span", { class: "cond-detail" }, c.detail)));
  }
}

// -------------------------------------------------------------- narration
// Plain-English account of what the agent sees and what it is waiting for.
// Built by the backend from real market data; the stages light up as it moves.
const STAGE_HIGHLIGHT = { OBSERVE: "observe", VALIDATE: "validate", VERIFY: "verify", READY: "verify" };
async function refreshNarration() {
  let n;
  try {
    n = await api("/api/agent/narration");
  } catch (err) {
    return; // keep the last text on screen while the backend is unreachable
  }
  $("agent-feed").replaceChildren(...n.lines.map((line) => el("li", {}, line)));
  const active = STAGE_HIGHLIGHT[n.stage];
  for (const k of ["observe", "validate", "verify"]) {
    $(`stage-${k}`).classList.toggle("stage-active", k === active);
  }
  // Map each narration stage to a globe phase the globe knows, and show the stage name.
  const STAGE_GLOBE = { OBSERVE: "SCANNING", VALIDATE: "ANALYZING", VERIFY: "RISK_CHECK", READY: "SETUP_DETECTED", NO_DATA: "DISCONNECTED" };
  if (n.stage !== "IDLE") {
    state.globePhase = STAGE_GLOBE[n.stage] || "SCANNING";
    $("phase-label").textContent = n.label;
    globe.setPhase(state.globePhase);
  } else {
    state.globePhase = null;
  }
}

// ------------------------------------------------------------------ scanner
// While the scanner runs, the full strategy panel refreshes on its own every 5 seconds, quietly
// (no feed or audit rows). Clicking a pair refreshes it straight away.
async function refreshLive() {
  if ($("analyze-btn").dataset.scanning !== "1" || !state.token) return;
  if (!state.status || state.status.connection !== "CONNECTED") return;
  const symbol = state.selected;
  try {
    const res = await api("/api/agent/analyze", { method: "POST", body: { symbol, quiet: true } });
    const scalpRes = await api("/api/agent/scalp", { method: "POST", body: { symbol, quiet: true } });
    if (state.selected !== symbol) return;     // the pair changed while we waited
    if (res.ok) state.signal = res.signal;
    state.scalp = scalpRes.ok ? scalpRes.scalp : null;
    renderSignal();
  } catch (_) {
    // A missed refresh is simply retried on the next tick.
  }
}
setInterval(refreshLive, 5000);

// What the MT5 chart actually shows, as the EA reports it. If it differs from the pair you picked, say so.
async function refreshChartStatus() {
  if (!state.token) return;
  const el = $("mt5-chart");
  try {
    const s = await api("/api/agent/chart-status");
    if (!s.ok) { el.textContent = `MT5 chart: ${s.reason}`; return; }
    const stale = s.age_seconds > 20 ? " (EA not reporting; is MT5 open and the EA attached?)" : "";
    const mismatch = s.chart_symbol !== state.selected ? `, dashboard is on ${state.selected}` : "";
    const failed = s.result && s.result !== "OK" ? ` · last command: ${s.result}` : "";
    el.textContent = `MT5 chart: ${s.chart_symbol}${mismatch}${failed}${stale}`;
  } catch (err) {
    el.textContent = `MT5 chart: ${err.message}`;
  }
}
setInterval(refreshChartStatus, 4000);

// Run analysis starts the scanner; pressing it again stops it. In PAPER (demo) mode the
// backend trades each ready setup itself. In LIVE mode it only alerts and you confirm.
$("markup-toggle").addEventListener("change", async (e) => {
  try {
    const res = await api("/api/agent/markup", { method: "POST", body: { enabled: e.target.checked } });
    toast(res.markup ? "MT5 chart markup on" : "MT5 chart markup off", "info");
  } catch (err) {
    e.target.checked = !e.target.checked;
    toast(err.message, "error");
  }
});

// Max open positions: shown only in PAPER or LIVE, where trades can be placed.
async function loadMaxOpen() {
  const limits = await api("/api/risk/limits");
  $("max-open").value = String(limits.max_open_positions);
}

// Risk per trade: a separate value for demo (PAPER) and live. The control shows and
// changes the value for the mode the agent is currently in.
async function loadRiskPerTrade() {
  const limits = await api("/api/risk/limits");
  const key = state.mode === "LIVE" ? "risk_live_pct" : "risk_paper_pct";
  $("risk-per-trade").value = String(limits[key]);
}

$("risk-per-trade").addEventListener("change", async (e) => {
  const pct = Number(e.target.value);
  const key = state.mode === "LIVE" ? "risk_live_pct" : "risk_paper_pct";
  try {
    await api("/api/risk/limits", { method: "PUT", body: { updates: { [key]: pct } } });
    toast(`${state.mode === "LIVE" ? "Live" : "Demo"} risk per trade set to ${pct}%`, "info");
  } catch (err) {
    toast(err.message, "error");
    loadRiskPerTrade().catch(() => {});
  }
});

$("max-open").addEventListener("change", async (e) => {
  const n = Number(e.target.value);
  try {
    await api("/api/risk/limits", { method: "PUT", body: { updates: { max_open_positions: n } } });
    toast(`Max open positions set to ${n}`, "info");
  } catch (err) {
    toast(err.message, "error");
    loadMaxOpen().catch(() => {});
  }
});

function setScannerButton(on) {
  $("analyze-btn").textContent = on ? "Stop analysis" : "Run analysis";
  $("analyze-btn").dataset.scanning = on ? "1" : "0";
}

async function loadScanner() {
  const s = await api("/api/agent/scanner");
  setScannerButton(s.enabled);
  $("markup-toggle").checked = !!s.markup;
  $("signal-summary").textContent = s.enabled
    ? `Scanning ${s.symbol} every ${s.interval_seconds} seconds (${s.mode === "PAPER" ? "demo trades placed automatically" : s.mode === "LIVE" ? "alerts only, live orders need your click" : "analysis only"}).`
    : $("signal-summary").textContent;
}

async function toggleScanner() {
  const on = $("analyze-btn").dataset.scanning !== "1";
  try {
    const res = await api("/api/agent/scanner", { method: "POST", body: { enabled: on, symbol: state.selected } });
    setScannerButton(res.enabled);
    if (res.note) toast(res.note, "warning");
  } catch (err) {
    toast(err.message, "error");
  }
}

async function runAnalysis() {
  const symbol = state.selected;
  // Say exactly what is missing instead of failing quietly.
  if (!state.token) {
    toast("Open Settings and enter your token first.", "warning");
    return;
  }
  if (!state.status || state.status.connection !== "CONNECTED") {
    toast("MT5 is not connected, so there is no market data to analyse. Log in to MT5 on the PC and check the address in Settings.", "warning");
    return;
  }
  try {
    const res = await api("/api/agent/analyze", { method: "POST", body: { symbol } });
    if (!res.ok) {
      toast(res.reason, "warning");
      return;
    }
    state.signal = res.signal;
    // The scalp rule runs on the same request cycle. It only reports; it never places an order.
    const scalpRes = await api("/api/agent/scalp", { method: "POST", body: { symbol } });
    state.scalp = scalpRes.ok ? scalpRes.scalp : null;
    renderSignal();
    prefillTicket();
  } catch (err) {
    toast(err.message, "error");
  }
}

// -------------------------------------------------------------- trade ticket
let side = "BUY";
function setSide(next) {
  side = next;
  $("side-buy").classList.toggle("active", next === "BUY");
  $("side-sell").classList.toggle("active", next === "SELL");
  prefillTicket();
}

function prefillTicket() {
  // Suggestions only. The backend re-derives sizing and re-verifies every value.
  const scalp = state.scalp;
  if (scalp && scalp.valid && scalp.direction === side) {
    $("sl").value = String(scalp.stop);
    $("tp").value = String(scalp.target);
    return;
  }
  const sig = state.signal;
  const quote = state.status && state.status._quotes && state.status._quotes[state.selected];
  const ref = sig && sig.stop_reference;
  if (!ref) {
    $("sl").value = "";
    $("tp").value = "";
    return;
  }
  const entry = quote ? (side === "BUY" ? quote.ask : quote.bid) : null;
  if (entry === null) return;
  const buffer = Math.abs(entry) * 0.0005;
  const stop = side === "BUY" ? ref - buffer : ref + buffer;
  const target = side === "BUY" ? entry + 2 * (entry - stop) : entry - 2 * (stop - entry);
  $("sl").value = stop.toFixed(5);
  $("tp").value = target.toFixed(5);
}

function ticketBody() {
  const sl = parseFloat($("sl").value);
  const tp = parseFloat($("tp").value);
  const riskRaw = $("risk").value.trim();
  // Empty or invalid numbers would be sent as null and fail with an unclear message.
  if (!Number.isFinite(sl) || !Number.isFinite(tp)) {
    throw new Error("Enter a stop-loss and take-profit first. Run Analysis to fill them in.");
  }
  if (riskRaw && !Number.isFinite(parseFloat(riskRaw))) {
    throw new Error("Risk % must be a number, or left empty for the backend default.");
  }
  const body = { symbol: state.selected, side, stop_loss: sl, take_profit: tp };
  if (riskRaw) body.risk_pct = parseFloat(riskRaw);
  return body;
}

function renderPreviewSummary(p) {
  const sum = $("preview-summary");
  sum.replaceChildren();
  if (!p) return;
  sum.append(el("div", { class: "kv" }, el("span", {}, "Entry"), el("b", {}, fmt(p.entry, 5))));
  sum.append(el("div", { class: "kv" }, el("span", {}, "Lot"), el("b", {}, p.lot)));
  sum.append(el("div", { class: "kv" }, el("span", {}, "Risk"), el("b", {}, `${fmt(p.risk_money)} ${p.account_currency}`)));
  sum.append(el("div", { class: "kv" }, el("span", {}, "Reward:risk"), el("b", {}, p.reward_to_risk ? fmt(p.reward_to_risk, 2) : "—")));
  const verdict = p.summary.can_execute ? "Verification passed" : `Blocked: ${p.summary.failed.length} check(s) failed`;
  sum.append(el("p", { class: p.summary.can_execute ? "ok" : "bad" }, verdict));
}

function updateRing(results) {
  const total = results ? results.length : 0;
  const passed = results ? results.filter((r) => r.status === "PASSED").length : 0;
  const pct = total ? Math.round((passed / total) * 100) : 0;
  $("ring-arc").setAttribute("stroke-dasharray", `${pct} 100`);
  $("ring-value").textContent = total ? `${passed}/${total}` : "—";
  $("ring-label").textContent = total ? "Checks passed" : "Run a preview";
}

function renderChecklist(results) {
  updateRing(results);
  const box = $("checklist");
  box.replaceChildren();
  if (!results || results.length === 0) {
    box.append(el("p", { class: "muted" }, "Run a preview to verify the 18 checks."));
    return;
  }
  for (const r of results) {
    box.append(el("div", { class: `check check-${r.status.toLowerCase()}` },
      el("span", { class: "check-id" }, String(r.id).padStart(2, "0")),
      el("span", { class: "check-name" }, r.name),
      el("span", { class: "check-status" }, r.status),
      el("span", { class: "check-reason" }, r.reason)));
  }
}

function updateExecuteButton() {
  const mode = state.status ? state.status.mode : "ANALYSIS_ONLY";
  const p = state.preview;
  const fresh = p && Date.now() - state.previewAt < 60_000;
  const matches = p && p.symbol === state.selected && p.side === side;
  const ok = fresh && matches && p.summary.can_execute && mode !== "ANALYSIS_ONLY" &&
    !(state.status && state.status.emergency_stop) && state.status && state.status.connection === "CONNECTED";
  $("execute-btn").disabled = !ok || state.busy;
  $("execute-btn").textContent = mode === "LIVE" ? "Execute LIVE order" : mode === "PAPER" ? "Execute paper order" : "Execute (analysis only)";
}

async function preview() {
  try {
    const p = await api("/api/trades/preview", { method: "POST", body: ticketBody() });
    state.preview = p;
    state.previewAt = Date.now();
    renderPreviewSummary(p);
    renderChecklist(p.checklist);
    updateExecuteButton();
    setTab("verify");
  } catch (err) {
    toast(err.message, "error");
  }
}

async function execute() {
  if (!confirm(`Send ${side} ${state.selected} (${state.status.mode})?`)) return;
  state.busy = true;
  updateExecuteButton();
  const key = crypto.randomUUID();
  try {
    const res = await api("/api/trades/execute", { method: "POST", body: ticketBody(), idempotency: key });
    const level = res.status.includes("CONFIRMED") || res.status === "PAPER_OPEN" ? "info" : "warning";
    toast(`${res.status}${res.reason ? ": " + res.reason : ""}`, level);
    state.preview = null;
    renderPreviewSummary(null);
    refreshPositions();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    state.busy = false;
    updateExecuteButton();
  }
}

// ---------------------------------------------------------- positions & account
async function refreshAccount() {
  try {
    const a = await api("/api/account");
    if (!a.available) return;
    const acct = a.account;
    $("acct-balance").textContent = `${fmt(acct.balance)} ${acct.currency}`;
    $("acct-equity").textContent = `${fmt(acct.equity)} ${acct.currency}`;
    $("acct-floating").textContent = fmt(acct.profit);
    $("acct-floating").className = acct.profit >= 0 ? "ok" : "bad";
    $("acct-margin").textContent = `${fmt(acct.margin)} / free ${fmt(acct.free_margin)}`;
    $("acct-level").textContent = acct.margin_level ? `${fmt(acct.margin_level, 0)}%` : "—";
    $("acct-login").textContent = acct.login;
  } catch (err) { /* shown by connection indicator */ }
}

async function refreshPositions() {
  try {
    const p = await api("/api/positions");
    const rows = [
      ...p.live.map((x) => ({ ...x, mode: "LIVE" })),
      ...p.paper.map((x) => ({ ...x, mode: "PAPER", price_open: x.entry, sl: x.stop_loss, tp: x.take_profit, profit: null })),
    ];
    const box = $("positions");
    box.replaceChildren();
    if (rows.length === 0) box.append(el("p", { class: "muted" }, "No open positions."));
    let lots = 0;
    for (const r of rows) {
      lots += Number(r.volume) || 0;
      box.append(el("div", { class: `pos pos-${r.mode.toLowerCase()}` },
        el("div", {}, el("b", {}, `${r.side} ${r.symbol}`), el("span", { class: "tag" }, r.mode)),
        el("div", { class: "muted" }, `#${r.ticket} · ${r.volume} lots · open ${fmt(r.price_open, 5)}`),
        el("div", { class: "muted" }, `SL ${r.sl ?? "—"} · TP ${r.tp ?? "—"}`),
        el("div", {}, r.profit === null || r.profit === undefined ? "P/L: paper, see History" : `P/L ${fmt(r.profit)}`),
        el("button", { class: "btn btn-small", type: "button", onclick: () => closePosition(r) }, "Close position"),
        ...(r.suggested_stop ? [el("button", { class: "btn btn-small", type: "button",
          onclick: () => moveStop(r) }, `Move stop to ${r.suggested_stop}`)] : [])));
    }
    $("risk-exposure").textContent = `${fmt(lots, 2)} lots open`;
    globe.setMonitoring(rows.length > 0, state.status ? state.status.mode : "LIVE");
  } catch (err) { /* keep last view */ }
}

async function moveStop(row) {
  if (!confirm(`Move the stop on ${row.side} ${row.symbol} ticket ${row.ticket} to ${row.suggested_stop}?`)) return;
  try {
    const res = await api("/api/trades/stop", { method: "POST", body: { ticket: row.ticket, stop: row.suggested_stop },
      idempotency: crypto.randomUUID() });
    toast(`${res.status}${res.reason ? ": " + res.reason : ""}`, res.status === "STOP_MOVED" ? "info" : "warning");
    refreshPositions();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function closePosition(row) {
  if (!confirm(`Close ${row.mode} ${row.side} ${row.symbol} ticket ${row.ticket}?`)) return;
  try {
    const res = await api("/api/trades/close", { method: "POST", body: { ticket: row.ticket },
      idempotency: crypto.randomUUID() });
    toast(`${res.status}${res.reason ? ": " + res.reason : ""}`, res.status.includes("CONFIRMED") || res.status === "PAPER_CLOSED" ? "info" : "warning");
    refreshPositions();
  } catch (err) {
    toast(err.message, "error");
  }
}

// ------------------------------------------------------------------ history
async function refreshHistory() {
  try {
    const h = await api("/api/history?days=7");
    const box = $("history");
    box.replaceChildren();
    box.append(el("h4", {}, "Live deals (broker)"));
    if (!h.live_available) box.append(el("p", { class: "muted" }, "MT5 disconnected: live history unavailable."));
    for (const d of h.live_deals.slice(-50).reverse()) {
      box.append(el("div", { class: "hist-row" }, `${clock(d.time)} · ${d.symbol} · type ${d.type} · ${d.volume} · ${fmt(d.price, 5)} · P/L ${fmt(d.profit)}`));
    }
    box.append(el("h4", {}, "Paper trades (simulated)"));
    for (const t of h.paper_trades.slice(-50).reverse()) {
      box.append(el("div", { class: "hist-row paper" }, `#${t.ticket} · ${t.side} ${t.symbol} · ${t.volume} · in ${fmt(t.entry, 5)} · out ${fmt(t.exit_price, 5)} · P/L ${fmt(t.pnl)}`));
    }
  } catch (err) { toast(err.message, "error"); }
}

// ---------------------------------------------------------------- activity
function addEvent(ev) {
  if (ev.seq <= state.lastSeq) return;
  state.lastSeq = ev.seq;
  state.events.push(ev);
  if (state.events.length > 400) state.events.shift();

  const feed = $("activity");
  feed.append(el("div", { class: `ev ev-${ev.level}` },
    el("span", { class: "ev-time" }, clock(ev.ts)),
    el("span", { class: "ev-kind" }, ev.kind),
    el("span", { class: "ev-msg" }, ev.message)));
  while (feed.childElementCount > 300) feed.firstElementChild.remove();
  feed.scrollTop = feed.scrollHeight;

  if (LOG_KINDS_FOR_NOTIFY.has(ev.kind) || ev.level !== "info") {
    const n = $("notifications");
    n.append(el("div", { class: `ev ev-${ev.level}` }, el("span", { class: "ev-time" }, clock(ev.ts)), el("span", { class: "ev-msg" }, ev.message)));
    while (n.childElementCount > 200) n.firstElementChild.remove();
  }
  routeToGlobe(ev);
}

// Each globe effect is triggered by a specific backend event, never by a click.
function routeToGlobe(ev) {
  const d = ev.data || {};
  if (ev.phase && !state.globePhase) globe.setPhase(ev.phase);
  if (ev.kind === "strategy" && ev.phase === "SETUP_DETECTED") globe.pulse("setup");
  if (ev.kind === "verification") globe.pulse("risk");
  if (ev.kind === "order" && ev.phase === "EXECUTING") globe.pulse("energy");
  if (ev.kind === "trade" && (d.status === "OPENED_CONFIRMED" || d.status === "PAPER_OPEN")) {
    globe.pulse("confirm");
    globe.setMonitoring(true, d.mode || "LIVE");
  }
  if (ev.kind === "trade" && (d.status === "CLOSED_CONFIRMED" || d.status === "PAPER_CLOSED")) {
    refreshPositions();
  }
}

function setTab(name) {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".tab-panel").forEach((p) => p.hidden = p.dataset.panel !== name);
  if (name === "history") refreshHistory();
  if (name === "verify") renderChecklist(state.preview ? state.preview.checklist : []);
}

// ---------------------------------------------------- mode, live auth, emergency
async function setMode(mode) {
  if (mode === "LIVE") {
    $("live-dialog").showModal();
    return;
  }
  try {
    await api("/api/agent/mode", { method: "POST", body: { mode } });
    toast(`Mode set to ${mode}`);
    refreshStatus();
  } catch (err) { toast(err.message, "error"); }
}

async function authoriseLive(event) {
  event.preventDefault();
  const phrase = $("live-phrase").value.trim();
  const minutes = parseInt($("live-minutes").value, 10) || 15;
  try {
    await api("/api/agent/authorize", { method: "POST", body: { confirmation: phrase, minutes } });
    await api("/api/agent/mode", { method: "POST", body: { mode: "LIVE" } });
    $("live-dialog").close();
    toast("LIVE trading authorized for a limited window", "warning");
    refreshStatus();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function emergencyButton() {
  const s = state.status;
  if (!s) return;
  try {
    if (s.emergency_stop) {
      const phrase = prompt(`Type exactly: ${RESUME_PHRASE}`);
      if (phrase === null) return;
      await api("/api/emergency-stop", { method: "POST", body: { active: false, confirmation: phrase } });
      toast("Entries re-enabled");
    } else {
      if (!confirm("Block all new entries now? Existing positions are NOT closed automatically.")) return;
      await api("/api/emergency-stop", { method: "POST", body: { active: true, reason: "Operator emergency stop" } });
      toast("Emergency stop active: new entries blocked", "warning");
    }
    refreshStatus();
  } catch (err) { toast(err.message, "error"); }
}

// ---------------------------------------------------------------- polling
async function refreshStatus() {
  try {
    const s = await api("/api/status");
    s._quotes = state.status ? state.status._quotes : {};
    state.status = s;
    renderHeader(s);
    updateExecuteButton();
  } catch (err) {
    setOffline(err.message);
  }
}

function setOffline(reason) {
  globe.setConnected(false);
  globe.setPhase("DISCONNECTED");
  $("conn-pill").textContent = "NO API";
  $("conn-pill").className = "pill conn-disconnected";
  $("agent-status").textContent = reason;
}

async function refreshWatchlist() {
  try {
    const w = await api("/api/market/watchlist");
    if (state.status) {
      state.status._quotes = {};
      for (const s of w.symbols) if (s.available && s.bid !== undefined) state.status._quotes[s.symbol] = s;
    }
    renderWatchlist(w.symbols);
  } catch (err) { /* offline already shown */ }
}

async function refreshChecklistOnLoad() {
  try {
    const c = await api("/api/agent/checklist");
    if (c && c.results && c.results.length) {
      state.preview = { symbol: c.symbol, side: c.side, summary: c.summary, checklist: c.results };
      state.previewAt = (c.at || 0) * 1000;
    }
  } catch (err) { /* ignore */ }
}

// -------------------------------------------------------------- websocket
function connectWs() {
  if (!state.token) return;
  const url = state.api.replace(/^http/, "ws") + "/ws";
  const ws = new WebSocket(url);
  state.ws = ws;
  ws.onopen = () => ws.send(JSON.stringify({ token: state.token }));
  ws.onmessage = (msg) => {
    const data = JSON.parse(msg.data);
    state.wsBackoff = 1000;
    if (data.type === "status") {
      data.data._quotes = state.status ? state.status._quotes : {};
      state.status = data.data;
      renderHeader(state.status);
      updateExecuteButton();
    } else if (data.type === "event") {
      addEvent(data.data);
    } else if (data.type === "error") {
      toast("Live feed refused the token.", "error");
    }
  };
  ws.onclose = () => {
    if (state.ws !== ws) return; // a newer socket replaced this one; do not reconnect twice
    globe.setConnected(false);
    setTimeout(connectWs, state.wsBackoff);
    state.wsBackoff = Math.min(state.wsBackoff * 2, 15000);
  };
}

// ----------------------------------------------------------------- settings
try { localStorage.removeItem("nt369.api"); } catch (_) { /* storage may be blocked */ }
function openSettings() {
  $("api-token").value = state.token;
  $("remember-token").checked = !!localStorage.getItem("nt369.token");
  $("settings-dialog").showModal();
}

async function saveSettings(event) {
  event.preventDefault();
  state.token = $("api-token").value.trim();
  sessionStorage.setItem("nt369.token", state.token);
  if ($("remember-token").checked) localStorage.setItem("nt369.token", state.token);
  else localStorage.removeItem("nt369.token");
  $("settings-dialog").close();
  if (state.ws) {
    const old = state.ws;
    state.ws = null;
    old.close();
  }
  boot();
}

// -------------------------------------------------------------------- boot
function boot() {
  if (!state.token) {
    openSettings();
    return;
  }
  refreshStatus().then(refreshWatchlist);
  refreshAccount();
  refreshPositions();
  refreshChecklistOnLoad();
  connectWs();
  selectSymbol(state.selected);
}

function wire() {
  $("settings-btn").addEventListener("click", openSettings);
  $("settings-form").addEventListener("submit", saveSettings);
  $("analyze-btn").addEventListener("click", async () => {
    const starting = $("analyze-btn").dataset.scanning !== "1";
    await toggleScanner();
    if (starting) runAnalysis();
  });
  loadScanner().catch(() => {});
  loadMaxOpen().catch(() => {});
  $("side-buy").addEventListener("click", () => setSide("BUY"));
  $("side-sell").addEventListener("click", () => setSide("SELL"));
  $("preview-btn").addEventListener("click", preview);
  $("execute-btn").addEventListener("click", execute);
  $("emergency-btn").addEventListener("click", emergencyButton);
  $("live-form").addEventListener("submit", authoriseLive);
  $("live-cancel").addEventListener("click", () => $("live-dialog").close());
  document.querySelectorAll("[data-mode]").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => setTab(t.dataset.tab)));
  setSide("BUY");
  setTab("activity");
  setInterval(refreshStatus, 5000);
setInterval(refreshNarration, 4000);
  setInterval(refreshWatchlist, 5000);
  setInterval(refreshAccount, 5000);
  setInterval(refreshPositions, 5000);
  setInterval(updateExecuteButton, 1000);
  boot();
}

wire();

// -------------------------------------------------------------------- test trades (demo only)
function testTradeMessage(text, level = "info") {
  const node = $("test-trade-msg");
  node.textContent = text;
  node.dataset.level = level;
}

$("test-trade-btn").addEventListener("click", async () => {
  const btn = $("test-trade-btn");
  btn.disabled = true;
  testTradeMessage("Placing a test trade...");
  try {
    const res = await api("/api/test-trade", { method: "POST", body: {} });
    if (res.ok) testTradeMessage(`Test ${res.side} ${res.symbol} placed at ${res.entry}, stop ${res.stop}, target ${res.target}.`, "ok");
    else testTradeMessage(`Test trade not placed: ${res.reason || "unknown reason"}`, "warn");
  } catch (err) {
    testTradeMessage(`Test trade failed: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
});

$("close-test-btn").addEventListener("click", async () => {
  const btn = $("close-test-btn");
  btn.disabled = true;
  testTradeMessage("Closing paper trades...");
  try {
    const res = await api("/api/trades/close-all", { method: "POST", body: {} });
    if (res.closed === 0 && res.ok) testTradeMessage(res.reason || "No open trades to close.", "ok");
    else if (res.ok) testTradeMessage(`Closed ${res.closed} trade(s) together.`, "ok");
    else testTradeMessage(`Closed ${res.closed}; ${res.failed} did not close: ${res.reason || "unknown reason"}`, "warn");
  } catch (err) {
    testTradeMessage(`Close failed: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
});


// Living background and cursor interaction. Pointer moves light up the panel under the cursor
// and shift the background a little; nothing here touches the trading state.
(function artBackground() {
  if (document.querySelector(".bg-art")) return;
  const art = document.createElement("div");
  art.className = "bg-art";
  art.setAttribute("aria-hidden", "true");
  art.innerHTML = '<i class="b1"></i><i class="b2"></i><i class="b3"></i><i class="b4"></i><i class="sweep"></i>';
  document.body.prepend(art);
  const root = document.documentElement;
  let raf = 0;
  window.addEventListener("pointermove", (e) => {
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      root.style.setProperty("--px", (e.clientX / window.innerWidth - 0.5).toFixed(3));
      root.style.setProperty("--py", (e.clientY / window.innerHeight - 0.5).toFixed(3));
      const panel = e.target.closest && e.target.closest(".glass, .panel");
      if (panel) {
        const r = panel.getBoundingClientRect();
        panel.style.setProperty("--mx", `${e.clientX - r.left}px`);
        panel.style.setProperty("--my", `${e.clientY - r.top}px`);
      }
    });
  }, { passive: true });
})();
