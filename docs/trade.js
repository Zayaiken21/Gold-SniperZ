// Gold SniperZ · trade page. Sends order intents to the user's own computer through the relay.
// Nothing here stores a broker password. Only the server address (no secrets) is kept in localStorage.
const API_KEY = "gsz.api";
const SESSION_KEY = "gsz.session";
const DEFAULT_API = "https://desktop-8gvrf5u.tail1bfa51.ts.net";

const state = {
  api: safeGet(localStorage, API_KEY) || DEFAULT_API,
  token: safeGet(sessionStorage, SESSION_KEY) || "",
  side: "BUY",
  me: null,
  poll: null,
};

// Storage can be blocked (private mode, disabled site data). Everything still works without it.
function safeGet(store, key) {
  try { return store.getItem(key); } catch { return null; }
}
function safeSet(store, key, value) {
  try { store.setItem(key, value); } catch { /* not persisted, page still works */ }
}
function safeRemove(store, key) {
  try { store.removeItem(key); } catch { /* ignore */ }
}

const $ = (id) => document.getElementById(id);

function toast(message, tone = "info") {
  const el = document.createElement("div");
  el.className = `toast toast-${tone}`;
  el.textContent = message;
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function api(path, { method = "GET", body, idem, auth = true } = {}) {
  if (!state.api) throw new Error("Set the server address first.");
  const headers = { "Content-Type": "application/json" };
  if (auth && state.token) headers.Authorization = `Bearer ${state.token}`;
  if (idem) headers["Idempotency-Key"] = idem;
  let response;
  try {
    response = await fetch(state.api.replace(/\/$/, "") + path, {
      method, headers, body: body ? JSON.stringify(body) : undefined, credentials: "omit",
    });
  } catch {
    throw new Error("Cannot reach the server. Check the address and that it is online.");
  }
  let data = null;
  try { data = await response.json(); } catch { /* empty body */ }
  if (!response.ok) {
    const detail = data && data.detail;
    const message = typeof detail === "string" ? detail
      : Array.isArray(detail) ? detail.map((d) => d.msg).join("; ") : `Request failed (${response.status})`;
    const err = new Error(message);
    err.status = response.status;
    throw err;
  }
  return data;
}

// ---------------------------------------------------------------- rendering
function setSignedIn(signedIn) {
  $("auth-panel").hidden = signedIn;
  for (const id of ["account-panel", "device-panel", "ticket-panel", "orders-panel"]) $(id).hidden = !signedIn;
  $("signout-btn").hidden = !signedIn;
}

function renderMe(me) {
  state.me = me;
  $("who").textContent = me.email;
  $("device-state").textContent = me.device_online ? "Online" : "Offline";
  $("device-state").className = me.device_online ? "ok" : "warn";
  $("relay-state").textContent = me.paused ? "Paused by you" : me.halted ? "Paused by operator" : "Active";
  $("relay-state").className = me.paused || me.halted ? "warn" : "ok";
  $("pause-btn").textContent = me.paused ? "Resume my relay" : "Pause my relay";
  $("halt-note").hidden = !me.halted;
  $("send-btn").disabled = !me.device_online || me.paused || me.halted;
  $("ticket-error").textContent = me.device_online ? "" : "Your computer is offline. Start MetaTrader 5 with the relay running.";
  $("t-volume").max = me.limits.max_volume;

  const list = $("device-list");
  list.replaceChildren();
  if (!me.devices.length) {
    const empty = document.createElement("li");
    empty.className = "muted";
    empty.textContent = "No computers connected yet.";
    list.appendChild(empty);
  }
  for (const d of me.devices) {
    const li = document.createElement("li");
    li.className = "device";
    const name = document.createElement("span");
    name.textContent = `${d.name} · ${d.online ? "online" : "offline"}`;
    const revoke = document.createElement("button");
    revoke.className = "btn small";
    revoke.type = "button";
    revoke.textContent = "Remove";
    revoke.addEventListener("click", () => revokeDevice(d.id));
    li.append(name, revoke);
    list.appendChild(li);
  }
}

const STATUS_TEXT = {
  QUEUED: "Waiting for your computer",
  LEASED: "Sent to your computer",
  EXECUTED: "Filled",
  REJECTED: "Rejected by MT5",
  UNKNOWN: "UNKNOWN: check MT5 history",
  EXPIRED: "Expired before your computer picked it up",
};

function renderOrders(orders) {
  const list = $("orders");
  list.replaceChildren();
  if (!orders.length) {
    const empty = document.createElement("li");
    empty.className = "muted";
    empty.textContent = "No orders yet.";
    list.appendChild(empty);
    return;
  }
  for (const o of orders.slice(0, 20)) {
    const li = document.createElement("li");
    li.className = `order status-${o.status.toLowerCase()}`;
    const head = document.createElement("div");
    head.className = "order-head";
    const title = document.createElement("b");
    title.textContent = `${o.side} ${o.volume} ${o.symbol}`;
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = STATUS_TEXT[o.status] || o.status;
    head.append(title, badge);
    const detail = document.createElement("div");
    detail.className = "muted small";
    const when = new Date(o.created * 1000).toLocaleTimeString();
    const fill = o.fill_price ? ` · fill ${o.fill_price}` : "";
    const ticket = o.ticket ? ` · ticket ${o.ticket}` : "";
    detail.textContent = `${when}${fill}${ticket}${o.message ? ` · ${o.message}` : ""}`;
    li.append(head, detail);
    list.appendChild(li);
  }
}

// ---------------------------------------------------------------- actions
async function refresh() {
  if (!state.token) return;
  try {
    const [me, orders] = await Promise.all([api("/api/relay/me"), api("/api/relay/orders")]);
    renderMe(me);
    renderOrders(orders.orders);
  } catch (err) {
    if (err.status === 401) return signOut(true);
    $("device-state").textContent = "Unavailable";
    $("device-state").className = "warn";
    $("device-state").title = err.message;
  }
}

function startPolling() {
  stopPolling();
  refresh();
  state.poll = setInterval(() => { if (!document.hidden) refresh(); }, 3000);
}
function stopPolling() {
  if (state.poll) clearInterval(state.poll);
  state.poll = null;
}

async function signIn(mode) {
  const email = $("auth-email").value.trim();
  const password = $("auth-password").value;
  $("auth-error").textContent = "";
  try {
    if (mode === "register") {
      await api("/api/relay/auth/register", { method: "POST", body: { email, password }, auth: false });
      toast("Account created. Sign in to continue.", "ok");
      setAuthTab("login");
      return;
    }
    const data = await api("/api/relay/auth/login", { method: "POST", body: { email, password }, auth: false });
    state.token = data.token;
    safeSet(sessionStorage, SESSION_KEY, data.token);
    $("auth-password").value = "";
    setSignedIn(true);
    startPolling();
  } catch (err) {
    $("auth-error").textContent = err.message;
  }
}

function signOut(silent = false) {
  const token = state.token;
  state.token = "";
  safeRemove(sessionStorage, SESSION_KEY);
  stopPolling();
  setSignedIn(false);
  if (token && !silent) api("/api/relay/auth/logout", { method: "POST" }).catch(() => {});
  if (silent) toast("Your session ended. Sign in again.", "warn");
}

async function createDevice() {
  try {
    const name = navigator.platform ? `${navigator.platform} computer` : "My computer";
    const data = await api("/api/relay/devices", { method: "POST", body: { name } });
    const box = $("key-box");
    box.textContent = `DeviceKey: ${data.key}\n\nCopy this now. It will not be shown again.`;
    box.hidden = false;
    refresh();
  } catch (err) {
    toast(err.message, "warn");
  }
}

async function revokeDevice(id) {
  if (!confirm("Remove this computer? Its key stops working immediately.")) return;
  try {
    await api(`/api/relay/devices/${encodeURIComponent(id)}`, { method: "DELETE" });
    toast("Computer removed.", "ok");
    refresh();
  } catch (err) {
    toast(err.message, "warn");
  }
}

async function togglePause() {
  if (!state.me) return;
  try {
    await api("/api/relay/pause", { method: "POST", body: { paused: !state.me.paused } });
    refresh();
  } catch (err) {
    toast(err.message, "warn");
  }
}

function setSide(side) {
  state.side = side;
  document.querySelectorAll("[data-side]").forEach((b) => b.classList.toggle("active", b.dataset.side === side));
}

async function sendOrder(event) {
  event.preventDefault();
  $("ticket-error").textContent = "";
  const body = {
    symbol: $("t-symbol").value.trim().toUpperCase(),
    side: state.side,
    volume: Number($("t-volume").value),
    stop_loss: Number($("t-sl").value),
    take_profit: Number($("t-tp").value),
  };
  // One key per click: a double tap or a network retry cannot place the order twice.
  const idem = crypto.randomUUID().replace(/-/g, "").slice(0, 32);
  $("send-btn").disabled = true;
  try {
    await api("/api/relay/orders", { method: "POST", body, idem });
    toast("Order sent to your computer.", "ok");
    refresh();
  } catch (err) {
    $("ticket-error").textContent = err.message;
  } finally {
    refresh();
  }
}

function setAuthTab(mode) {
  const login = mode === "login";
  $("tab-login").classList.toggle("active", login);
  $("tab-register").classList.toggle("active", !login);
  $("auth-submit").textContent = login ? "Sign in" : "Create account";
  $("auth-submit").dataset.mode = mode;
  $("auth-password").autocomplete = login ? "current-password" : "new-password";
}

// ---------------------------------------------------------------- boot
function boot() {
  $("api-input").value = state.api;
  $("api-note").textContent = state.api ? `Using ${state.api}` : "Enter the address of your Gold SniperZ server.";
  $("save-api").addEventListener("click", () => {
    const value = $("api-input").value.trim();
    if (value && !/^https:\/\//i.test(value) && !/^http:\/\/localhost/i.test(value)) {
      $("api-note").textContent = "Use an https:// address.";
      return;
    }
    state.api = value;
    safeSet(localStorage, API_KEY, value);
    $("api-note").textContent = value ? `Saved ${value}` : "Address cleared.";
    setSignedIn(false);
    $("auth-panel").hidden = !value;
    if (state.token) startPolling();
  });
  $("auth-panel").hidden = !state.api;
  $("tab-login").addEventListener("click", () => setAuthTab("login"));
  $("tab-register").addEventListener("click", () => setAuthTab("register"));
  $("auth-form").addEventListener("submit", (e) => {
    e.preventDefault();
    signIn($("auth-submit").dataset.mode || "login");
  });
  $("signout-btn").addEventListener("click", () => signOut(false));
  $("new-device-btn").addEventListener("click", createDevice);
  $("pause-btn").addEventListener("click", togglePause);
  document.querySelectorAll("[data-side]").forEach((b) => b.addEventListener("click", () => setSide(b.dataset.side)));
  $("ticket-form").addEventListener("submit", sendOrder);
  setAuthTab("login");
  if (state.token && state.api) {
    setSignedIn(true);
    startPolling();
  } else {
    setSignedIn(false);
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden && state.token) refresh(); });
}

boot();
