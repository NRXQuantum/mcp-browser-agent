"use strict";
const $ = (id) => document.getElementById(id);
const el = (tag, attrs = {}, ...kids) => {            // DOM builder: text only, never innerHTML (page data is untrusted)
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) { if (k === "class") e.className = v; else if (k.startsWith("on")) e[k] = v; else e.setAttribute(k, v); }
  for (const c of kids) e.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return e;
};
let S = {}, ws = null, vw = 1280, vh = 800, tab = "activity", feed = [], sentMove = 0;
const post = async (path, body) => {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), credentials: "same-origin" });
  const j = await r.json().catch(() => ({})); if (!r.ok) alert(j.error || r.statusText); return j;
};

async function boot() {
  const frag = new URLSearchParams(location.hash.slice(1));
  if (frag.get("token")) {                           // token travels in the URL fragment: never sent to any server, never logged
    history.replaceState(null, "", location.pathname);
    const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ secret: frag.get("token") }) });
    if (!r.ok) $("loginErr").textContent = "Token rejected.";
  }
  const r = await fetch("/api/state", { credentials: "same-origin" });
  if (r.status === 401) { $("login").classList.remove("hidden"); return; }
  $("login").classList.add("hidden"); $("app").classList.remove("hidden");
  S = await r.json(); connect(); render();
}
$("loginForm").onsubmit = async (e) => {
  e.preventDefault();
  const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ secret: $("secret").value }) });
  if (r.ok) { $("secret").value = ""; boot(); } else $("loginErr").textContent = (await r.json()).error || "failed";
};

function connect() {
  ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onopen = () => setStatus();
  ws.onclose = () => { $("status").textContent = "disconnected"; setTimeout(boot, 2000); };
  ws.onmessage = (m) => handle(JSON.parse(m.data));
}
function handle(ev) {
  switch (ev.t) {
    case "hello": S = ev.state; ev.recent.forEach(addFeed); render(); break;
    case "frame": vw = ev.w; vh = ev.h; $("screen").src = "data:image/jpeg;base64," + ev.data; break;
    case "cursor": moveCursor(ev.x, ev.y, ev.ms); break;
    case "click": moveCursor(ev.x, ev.y, 0); ripple(ev.x, ev.y); addFeed(ev); break;
    case "keys": $("keys").textContent = (ev.secret ? "🔒 " : "⌨ ") + ev.text; addFeed(ev); break;
    case "state": Object.assign(S, ev); render(); break;
    case "tabs": S.tabs = ev.tabs; renderTabs(); break;
    case "nav": S.tabs = ev.tabs; $("urlbar").textContent = ev.url; renderTabs(); addFeed(ev); break;
    case "approval": S.approvals = (S.approvals || []).filter(a => a.id !== ev.approval.id).concat(ev.approval); render(); if (tab !== "approvals") { tab = "approvals"; render(); } break;
    case "approval_done": S.approvals = (S.approvals || []).filter(a => a.id !== ev.id); render(); break;
    default: addFeed(ev);
  }
}
function moveCursor(x, y, ms) {
  const c = $("cursor"); c.classList.remove("hidden");
  c.style.transitionDuration = Math.min(ms || 0, 600) + "ms";
  c.style.left = (x / vw * 100) + "%"; c.style.top = (y / vh * 100) + "%";
}
function ripple(x, y) {
  const r = el("div", { class: "ripple" }); r.style.left = (x / vw * 100) + "%"; r.style.top = (y / vh * 100) + "%";
  $("stage").append(r); setTimeout(() => r.remove(), 700);
}
function addFeed(ev) {
  let line = null;
  if (ev.t === "action" && ev.phase === "start") line = `▶ ${ev.tool} ${JSON.stringify(ev.args || {}).slice(0, 120)}`;
  else if (ev.t === "action") line = `${ev.status === "ok" ? "✔" : "✖"} ${ev.tool} ${ev.status}${ev.error ? ": " + ev.error : ""} (${ev.ms}ms)`;
  else if (ev.t === "click") line = `🖱 click ${Math.round(ev.x)},${Math.round(ev.y)} ${ev.button}`;
  else if (ev.t === "keys") line = `${ev.secret ? "🔒" : "⌨"} ${ev.text}`;
  else if (ev.t === "nav") line = `🌐 ${ev.url}`;
  else if (ev.t === "blocked") line = `⛔ blocked ${ev.url}: ${ev.reason}`;
  else if (ev.t === "dialog") line = `💬 dialog ${ev.type}: ${ev.message}`;
  if (line) { feed.push(line); if (feed.length > 300) feed.shift(); if (tab === "activity") renderPanel(); }
}
function setStatus() {
  const b = $("status"); let t = "agent running", cls = "badge";
  if (S.killed) { t = "STOPPED (kill switch)"; cls = "badge warn"; } else if (S.takeover) { t = "YOU have control"; cls = "badge warn"; } else if (S.paused) { t = "paused"; cls = "badge warn"; }
  b.textContent = t; b.className = cls;
}
function render() {
  const trusted = S.mode === "trusted";
  $("modeBadge").textContent = trusted ? "FULL CONTROL" : "SAFE"; $("modeBadge").className = "badge " + (trusted ? "trusted" : "safe");
  const bn = $("banner"); bn.classList.toggle("hidden", !trusted);
  bn.textContent = `⚠ FULL CONTROL: no per-action prompts. Scope: ${(S.trusted_scope || []).join(", ")}. Hard URL guards, audit log and STOP remain active.`;
  $("btnPause").textContent = S.paused ? "Resume" : "Pause";
  $("btnTake").textContent = S.takeover ? "Release control" : "Take over"; $("btnTake").classList.toggle("on", !!S.takeover);
  $("btnMode").textContent = trusted ? "Back to SAFE" : "Full Control…";
  $("btnStop").textContent = S.killed ? "Re-arm agent" : "■ STOP";
  $("stage").className = S.takeover ? "takeover" : S.killed ? "killed" : "";
  $("urlbar").textContent = S.url || ""; setStatus(); renderTabs(); renderNav(); renderPanel();
}
function renderTabs() { const t = $("tabs"); t.replaceChildren(...(S.tabs || []).map(x => el("span", { class: x.active ? "active" : "" }, `${x.index}: ${x.url}`))); }
const NAV = ["activity", "approvals", "tools", "domains", "plugins", "audit"];
function renderNav() {
  const n = $("navtabs");
  n.replaceChildren(...NAV.map(k => el("button", { class: tab === k ? "on" : "", onclick: () => { tab = k; renderNav(); renderPanel(); } },
    k === "approvals" ? `approvals (${(S.approvals || []).length})` : k === "plugins" ? `plugins (${Object.keys(S.pending_plugins || {}).length})` : k)));
}
async function renderPanel() {
  const p = $("panel");
  if (tab === "activity") { p.replaceChildren(...feed.slice(-120).reverse().map(l => el("div", { class: "row" }, l))); }
  else if (tab === "approvals") {
    const a = S.approvals || [];
    p.replaceChildren(...(a.length ? a.map(card) : [el("div", { class: "mut" }, "No pending approvals.")]));
  } else if (tab === "tools") {
    const rows = []; let last = "";
    for (const t of S.tools || []) {
      if (t.group !== last) { last = t.group; rows.push(el("div", { class: "row" }, el("b", {}, last), "  ",
        t.core ? el("span", { class: "mut" }, "always on") : el("button", { onclick: () => post("/api/tools", { action: "enable", name: t.group }).then(refresh) }, "enable group"))); }
      rows.push(el("div", { class: "row", title: t.security }, el("span", { class: "risk-" + t.risk }, t.risk), " ", t.name, " ",
        el("span", { class: "mut" }, t.scope), " ", t.core ? "" : el("button", { onclick: () => post("/api/tools", { action: t.enabled ? "disable" : "enable", name: t.name }).then(refresh) }, t.enabled ? "disable" : "enable")));
    }
    p.replaceChildren(...rows);
  } else if (tab === "domains") {
    const inp = el("input", { placeholder: "example.com or *.example.com" });
    const mk = (kind) => (S.domains?.[kind] || []).map(d => el("div", { class: "row" }, d, " ", el("button", { onclick: () => post("/api/domains", { action: "remove_" + kind, domain: d }).then(refresh) }, "remove")));
    p.replaceChildren(el("div", {}, inp, el("button", { onclick: () => post("/api/domains", { action: "allow", domain: inp.value }).then(refresh) }, "allow"),
      el("button", { onclick: () => post("/api/domains", { action: "deny", domain: inp.value }).then(refresh) }, "block")),
      el("h4", {}, "Allowed"), ...mk("allow"), el("h4", {}, "Blocked"), ...mk("deny"),
      el("div", { class: "mut" }, "Private/loopback/metadata addresses and non-http(s) schemes are always blocked."));
  } else if (tab === "plugins") {
    const pend = Object.entries(S.pending_plugins || {}), ok = Object.entries(S.loaded_plugins || {});
    p.replaceChildren(el("div", { class: "mut" }, "Plugins are Python code. Review the file, then approve its exact hash. Any edit re-quarantines it."),
      ...pend.map(([f, h]) => el("div", { class: "card" }, el("b", {}, f), el("div", { class: "mut" }, "sha256 " + h), el("button", { onclick: () => post("/api/plugins", { action: "approve", file: f, sha256: h }).then(refresh) }, "Approve this exact version"))),
      ...ok.map(([f, h]) => el("div", { class: "row" }, "✔ " + f + " ", el("button", { onclick: () => post("/api/plugins", { action: "revoke", file: f }).then(refresh) }, "revoke"))),
      ...Object.entries(S.plugin_errors || {}).map(([f, e]) => el("div", { class: "row err" }, f + ": " + e)));
  } else if (tab === "audit") {
    const r = await fetch("/api/audit"); const j = r.ok ? await r.json() : [];
    p.replaceChildren(...j.reverse().map(x => el("div", { class: "row" }, `#${x.seq} ${x.event} ${x.tool || ""} ${x.status || x.decision || x.state || ""} ${x.error || ""}`)));
  }
}
function card(a) {
  return el("div", { class: "card" }, el("b", { class: "risk-" + a.risk }, `[${a.risk}] ${a.kind}`), el("div", {}, a.summary),
    el("pre", { class: "mut" }, JSON.stringify(a.details, null, 1).slice(0, 600)),
    ...a.options.map(o => el("button", { class: o === "deny" ? "danger" : "", onclick: () => post("/api/approval", { id: a.id, decision: o }) }, o.replace("_", " "))));
}
async function refresh() { S = { ...S, ...(await (await fetch("/api/state")).json()) }; render(); }

$("btnPause").onclick = () => post("/api/control", { action: S.paused ? "resume" : "pause" });
$("btnTake").onclick = () => post("/api/control", { action: S.takeover ? "takeover_off" : "takeover_on" }).then(() => $("stage").focus());
$("btnStop").onclick = () => post("/api/control", { action: S.killed ? "rearm" : "stop" });
$("btnMode").onclick = () => {
  if (S.mode === "trusted") return post("/api/control", { action: "mode", mode: "safe" });
  const scope = el("input", { value: "*", size: 30 }), conf = el("input", { placeholder: "type ENABLE FULL CONTROL", size: 30 });
  $("modalBox").replaceChildren(el("h3", {}, "⚠ Enable FULL CONTROL"),
    el("p", {}, "The agent will act WITHOUT asking for confirmation (including payments, uploads, cookie edits). Safeguards that stay on: audit log, STOP button, authentication, private-network/URL guards, executable-download blocking, sandboxed profile."),
    el("label", {}, "Allowed domains (comma-separated, * = any public site)"), scope, conf,
    el("div", {}, el("button", { class: "danger", onclick: async () => { const j = await post("/api/control", { action: "mode", mode: "trusted", confirm: conf.value, scope: scope.value.split(",").map(s => s.trim()).filter(Boolean) }); if (j.ok) $("modal").classList.add("hidden"); } }, "Enable"),
      el("button", { onclick: () => $("modal").classList.add("hidden") }, "Cancel")));
  $("modal").classList.remove("hidden");
};

// ---- user takeover: forward real mouse/keyboard to the sandboxed browser -------------------
const send = (m) => { if (S.takeover && ws && ws.readyState === 1) ws.send(JSON.stringify(m)); };
const pos = (e) => { const r = $("screen").getBoundingClientRect(); return { x: (e.clientX - r.left) / r.width * vw, y: (e.clientY - r.top) / r.height * vh }; };
const btn = (e) => ["left", "middle", "right"][e.button] || "left";
const st = $("stage");
st.addEventListener("mousemove", (e) => { const n = Date.now(); if (n - sentMove > 33) { sentMove = n; send({ t: "mouse", type: "move", ...pos(e) }); } });
st.addEventListener("mousedown", (e) => { st.focus(); if (S.takeover) { e.preventDefault(); send({ t: "mouse", type: "down", button: btn(e), ...pos(e) }); } });
st.addEventListener("mouseup", (e) => { if (S.takeover) { e.preventDefault(); send({ t: "mouse", type: "up", button: btn(e), ...pos(e) }); } });
st.addEventListener("wheel", (e) => { if (S.takeover) { e.preventDefault(); send({ t: "mouse", type: "wheel", dx: e.deltaX, dy: e.deltaY, ...pos(e) }); } }, { passive: false });
st.addEventListener("contextmenu", (e) => { if (S.takeover) e.preventDefault(); });
st.addEventListener("keydown", (e) => { if (S.takeover) { e.preventDefault(); send({ t: "key", type: "down", key: e.key }); } });
st.addEventListener("keyup", (e) => { if (S.takeover) { e.preventDefault(); send({ t: "key", type: "up", key: e.key }); } });
st.addEventListener("paste", (e) => { if (S.takeover) { e.preventDefault(); send({ t: "text", text: e.clipboardData.getData("text") }); } });
boot();
