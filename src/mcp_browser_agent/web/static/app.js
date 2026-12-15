"use strict";
// MCP Browser Agent live view. Strict CSP: no inline script/style; DOM is built with el() (text only, never innerHTML).
const $ = (id) => document.getElementById(id);
const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) { if (k === "class") e.className = v; else if (k.startsWith("on")) e[k] = v; else e.setAttribute(k, v); }
  for (const c of kids) if (c !== null && c !== undefined && c !== false) e.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return e;
};
const NS = "http://www.w3.org/2000/svg";
const ICONS = {
  pause: "M6 4h4v16H6zM14 4h4v16h-4z", play: "M6 4l14 8-14 8z", hand: "M9 11V5a2 2 0 014 0v6m0-3a2 2 0 014 0v4m0-1a2 2 0 014 0v3a7 7 0 01-7 7h-2a7 7 0 01-6-3l-2-3a2 2 0 013-2l2 2V8a2 2 0 014 0",
  shield: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z", stop: "M6 6h12v12H6z", menu: "M4 6h16M4 12h16M4 18h16",
  scroll: "M12 3v18M8 7l4-4 4 4M8 17l4 4 4-4", right: "M5 3l6 16 2-7 7-2z", hold: "M12 3a4 4 0 014 4v6a4 4 0 01-8 0V7a4 4 0 014-4zM12 3v6", kbd: "M3 6h18v12H3zM7 10h.01M11 10h.01M15 10h.01M7 14h10", rel: "M5 12h14M12 5l7 7-7 7"
};
const icon = (n) => { const s = document.createElementNS(NS, "svg"); s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("class", "ic"); const p = document.createElementNS(NS, "path"); p.setAttribute("d", ICONS[n]); s.append(p); return s; };
const setBtn = (id, ic, label) => { $(id).replaceChildren(icon(ic), el("span", { class: "lbl" }, label)); };

let S = {}, ws = null, vw = 1280, vh = 800, tab = "activity", feed = [], sentMove = 0, reconnectT = null, wsEpoch = 0;
const LS = { get: (k, d) => { try { const v = localStorage.getItem("mba_" + k); return v === null ? d : JSON.parse(v); } catch { return d; } }, set: (k, v) => { try { localStorage.setItem("mba_" + k, JSON.stringify(v)); } catch { /* private mode */ } } };

function toast(msg, kind = "", ms = 4500) {
  const t = el("div", { class: "toast " + kind }, msg); $("toasts").append(t); setTimeout(() => t.remove(), ms);
}
const post = async (path, body) => {
  let r, j = {};
  try { r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), credentials: "same-origin" }); j = await r.json().catch(() => ({})); }
  catch (e) { toast("Network error: " + e.message, "error"); return { error: "network" }; }
  if (!r.ok) toast(j.error || r.statusText, "error"); return j;
};

// ---------- human uploads (live view -> sandbox uploads dir) ----------
const UPLOAD_ACCEPT = "image/*,video/*,audio/*,.pdf,.txt,.csv,.md,.json,.zip";
const fmtSize = (n) => n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(1) + " MB";
function putFile(file) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/uploads");
    xhr.setRequestHeader("X-File-Name", encodeURIComponent(file.name || "paste.png"));
    xhr.setRequestHeader("Content-Type", file.type || "application/octet-stream");
    xhr.onload = () => {
      let j = {}; try { j = JSON.parse(xhr.responseText); } catch { /* empty */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(j);
      else reject(new Error(j.error || ("HTTP " + xhr.status)));
    };
    xhr.onerror = () => reject(new Error("network error"));
    xhr.send(file);
  });
}
async function uploadFiles(files) {
  const list = [...(files || [])];
  if (!list.length || $("app").classList.contains("hidden")) return;
  let ok = 0;
  for (const f of list) {
    toast("Uploading " + (f.name || "file") + "…", "", 3000);
    try {
      const j = await putFile(f);
      if (j && j.ok) { ok++; toast((j.upload?.name || f.name) + " added to Files", "ok", 2200); }
      else throw new Error((j && j.error) || "upload failed");
    } catch (e) { toast((f.name || "file") + ": " + e.message, "error", 6000); }
  }
  if (ok && tab === "files") renderPanel(); else if (ok) toast("Open the Files tab to see it; ask the agent to use it.", "ok", 3000);
}
function bindDrop(node) {
  if (!node) return;
  node.addEventListener("dragover", (e) => {
    if (![...((e.dataTransfer && e.dataTransfer.types) || [])].includes("Files")) return;
    e.preventDefault(); node.classList.add("dragover");
  });
  node.addEventListener("dragleave", () => node.classList.remove("dragover"));
  node.addEventListener("drop", (e) => {
    if (!e.dataTransfer || !e.dataTransfer.files.length) return;
    e.preventDefault(); node.classList.remove("dragover");
    uploadFiles(e.dataTransfer.files);
  });
}
bindDrop($("stage"));
bindDrop($("panel"));
window.addEventListener("paste", (e) => {
  const files = [...((e.clipboardData && e.clipboardData.files) || [])];
  if (files.length) { e.preventDefault(); uploadFiles(files); }
});
async function deleteUpload(name) {
  if (!confirm("Delete " + name + " from the uploads folder?")) return;
  const j = await post("/api/uploads/delete", { name });
  if (j.ok) { toast("Deleted " + name, "ok", 2000); if (tab === "files") renderPanel(); }
}

async function boot() {
  const frag = new URLSearchParams(location.hash.slice(1));
  if (frag.get("token")) {                      // token travels in the URL fragment: never sent to a server, never logged
    history.replaceState(null, "", location.pathname);
    const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ secret: frag.get("token") }) });
    if (!r.ok) $("loginErr").textContent = "Token rejected.";
  }
  let r; try { r = await fetch("/api/state", { credentials: "same-origin" }); } catch { reconnectT = setTimeout(boot, 2000); return; }
  if (r.status === 401) { $("login").classList.remove("hidden"); $("app").classList.add("hidden"); return; }
  $("login").classList.add("hidden"); $("app").classList.remove("hidden");
  S = await r.json(); connect(); render();
}
$("loginForm").onsubmit = async (e) => {
  e.preventDefault();
  const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ secret: $("secret").value }) });
  if (r.ok) { $("secret").value = ""; $("loginErr").textContent = ""; boot(); } else $("loginErr").textContent = (await r.json().catch(() => ({}))).error || "failed";
};

function connect() {
  if (ws && ws.readyState <= 1) return;
  const my = ++wsEpoch;
  ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onopen = () => setStatus();
  ws.onclose = () => { if (my !== wsEpoch) return; $("status").textContent = "reconnecting…"; clearTimeout(reconnectT); reconnectT = setTimeout(boot, 2000); };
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
    case "nav": S.tabs = ev.tabs; $("urlbar").textContent = ev.url; $("urlbar").title = ev.url; renderTabs(); addFeed(ev); break;
    case "approval": S.approvals = (S.approvals || []).filter(a => a.id !== ev.approval.id).concat(ev.approval); tab = "approvals"; openSheetIfMobile(); render(); notifyAttention("Approval needed"); break;
    case "approval_done": S.approvals = (S.approvals || []).filter(a => a.id !== ev.id); render(); break;
    case "mouse_state": S.buttons = ev.buttons; if (!(ev.buttons || []).length) stopHoldClock(); renderHold(); break;
    case "focus": onFocus(ev); break;
    case "verification": onVerification(ev); break;
    case "recording": S.recording = !!ev.active; setStatus(); break;
    case "uploads": if (tab === "files") renderPanel(); break;
    case "tunnel": S.tunnel = ev; if (tab === "add-ons") renderPanel(); break;
    default: addFeed(ev);
  }
}
function moveCursor(x, y, ms) {
  const c = $("cursor"); c.classList.remove("hidden");
  c.style.transitionDuration = Math.min(ms || 0, 600) + "ms";
  c.style.left = (x / vw * 100) + "%"; c.style.top = (y / vh * 100) + "%";
}
function ripple(x, y, hold) {
  const r = el("div", { class: "ripple" + (hold ? " hold" : "") }); r.style.left = (x / vw * 100) + "%"; r.style.top = (y / vh * 100) + "%";
  $("stage").append(r); setTimeout(() => r.remove(), 1100);
}
function addFeed(ev) {
  let line = null;
  if (ev.t === "blocked_group") {
    // Sinkholed ad/tracker hosts (DNS -> 0.0.0.0 / ::) are grouped into one line instead of
    // flooding the feed; every request is still in the audit log.
    const n = ev.count || 1;
    const i = feed.findIndex((x) => x.startsWith("⛔ blocked ") && x.includes("tracker/ad request"));
    let total = n;
    if (i >= 0) {
      const m = feed[i].match(/^⛔ blocked (\d+)/);
      total = (m ? +m[1] : 0) + n;
      feed.splice(i, 1);
    }
    feed.push(`⛔ blocked ${total} tracker/ad request${total === 1 ? "" : "s"} (DNS sinkhole → 0.0.0.0/::, SSRF guard; details in the audit log)`);
    if (feed.length > 300) feed.shift();
    if (tab === "activity") renderPanel();
    return;
  }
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
  const b = $("status"); let t = "agent running · shared", cls = "badge";
  if (S.killed) { t = "STOPPED (kill switch)"; cls = "badge warn"; }
  else if (S.takeover) { t = "YOU have control"; cls = "badge warn"; }
  else if (S.paused) { t = "paused"; cls = "badge warn"; }
  else if (S.human_active > 0) { t = "you are interacting"; cls = "badge"; }
  if (S.recording) t += " · ● REC";
  b.textContent = t; b.className = cls;
}

// ---------- rendering ----------
let lastVerif = false;
function render() {
  const trusted = S.mode === "trusted";
  $("modeBadge").textContent = trusted ? "FULL CONTROL" : "SAFE"; $("modeBadge").className = "badge " + (trusted ? "trusted" : "safe");
  const bn = $("banner"); bn.classList.toggle("hidden", !trusted);
  bn.textContent = `⚠ FULL CONTROL: no per-action prompts. Scope: ${(S.trusted_scope || []).join(", ")}. Hard URL guards, audit log and STOP remain active.`;
  setBtn("btnPause", S.paused ? "play" : "pause", S.paused ? "Resume" : "Pause");
  setBtn("btnTake", "hand", S.takeover ? "Release control" : "Take over"); $("btnTake").classList.toggle("on", !!S.takeover);
  setBtn("btnMode", "shield", trusted ? "Back to SAFE" : "Full Control…");
  setBtn("btnStop", "stop", S.killed ? "Re-arm agent" : "STOP");
  $("btnPanel").replaceChildren(icon("menu"));
  const v = S.verification;
  $("stage").className = (S.takeover ? "takeover " : "") + (S.killed ? "killed " : "") + (v ? "verify" : "");
  $("vbanner").classList.toggle("hidden", !v);
  if (v) { $("vtext").textContent = `Human check (${v.kind}) — ${v.hint || "complete it in the view below"}. The agent is waiting.`; $("btnVSkip").textContent = "Hide"; }
  if (!v && !holdStart) holdTip(""); else holdGuide();
  lastVerif = !!v;
  $("touchbar").classList.toggle("hidden", !!S.killed);
  setChip("btnDrag", "scroll", "Drag = scroll", dragScroll); setChip("btnRight", "right", "Right-click", oneRight);
  setChip("btnHold", "hold", holdMode ? "Holding — tap to release" : "Hold button", holdMode); setChip("btnKbd", "kbd", "Keyboard", kbdOpen);
  setBtn("btnRelease", "rel", "Release held button"); $("btnRelease").classList.toggle("hidden", !(S.buttons || []).length);
  renderHold();
  $("urlbar").textContent = S.url || ""; $("urlbar").title = S.url || "";
  setStatus(); renderTabs(); renderNav(); renderPanel();
}
function setChip(id, ic, label, on) { $(id).replaceChildren(icon(ic), label); $(id).setAttribute("aria-pressed", on ? "true" : "false"); }
function renderHold() { $("holdBadge").classList.toggle("hidden", !(S.buttons || []).length); $("holdBadge").textContent = "Button held: " + (S.buttons || []).join(", "); $("btnRelease").classList.toggle("hidden", !(S.buttons || []).length); }
function renderTabs() { const t = $("tabs"); t.replaceChildren(...(S.tabs || []).map(x => el("span", { class: x.active ? "active" : "" }, `${x.index}: ${x.url}`))); }
const NAV = ["activity", "approvals", "files", "tools", "domains", "plugins", "add-ons", "settings", "audit"];
function renderNav() {
  const n = $("navtabs");
  n.replaceChildren(...NAV.map(k => el("button", { class: tab === k ? "on" : "", role: "tab", onclick: () => { tab = k; renderNav(); renderPanel(); } },
    k === "approvals" ? `approvals (${(S.approvals || []).length})` : k === "plugins" ? `plugins (${Object.keys(S.pending_plugins || {}).length})` : k)));
}
const copyLine = (text) => el("div", { class: "copyline" }, el("input", { readonly: "readonly", value: text, onfocus: (e) => e.target.select() }),
  el("button", { onclick: async () => { try { await navigator.clipboard.writeText(text); toast("Copied", "ok", 1500); } catch { toast("Select the text and copy it manually", "warn"); } } }, "Copy"));
async function refresh() { try { S = { ...S, ...(await (await fetch("/api/state")).json()) }; } catch { /* offline */ } render(); }

function addonCard(a) {
  const t = S.tunnel || {};
  const kids = [el("div", {}, el("b", {}, a.title), " ", el("span", { class: "pill " + (a.installed ? "ok" : "") }, a.installed ? "installed" : "not installed")),
    el("div", { class: "muted" }, a.summary), el("div", { class: "muted" }, "⚠ " + a.warning)];
  if (a.name === "cloudflare-tunnel" && a.installed) {
    const lv = (t.targets && t.targets.live) || {};
    kids.push(el("div", {}, "MCP status: ", el("span", { class: "pill " + (t.status === "running" ? "ok" : t.status === "error" ? "bad" : "warn") }, t.status || "stopped")));
    if (t.transport !== "streamable-http") kids.push(el("div", { class: "err" }, "Server is running the stdio transport. Restart with --transport streamable-http (or --tunnel) to publish MCP."));
    kids.push(el("div", { class: "muted" }, `Command (follows MCP port ${t.port}):`), copyLine(t.command || ""));
    if (t.mcp_url) kids.push(el("div", {}, "Public MCP URL:"), copyLine(t.mcp_url), el("div", { class: "muted" }, "Paste this into Claude / Gemini / any MCP client as a remote (streamable HTTP) server." + (S.addons?.includes("external-access") ? " No token needed." : " Install the Token-Free add-on to skip the token header.")));
    if (t.error) kids.push(el("div", { class: "err" }, t.error));
    kids.push(el("div", { class: "muted" }, "The MCP tunnel publishes only /mcp. The live view is a separate, explicit opt-in and still requires sign-in."));
    kids.push(el("div", {}, "Live-view tunnel: ", el("span", { class: "pill " + (lv.status === "running" ? "ok" : lv.status === "error" ? "bad" : "warn") }, lv.status || "stopped")));
    if (lv.live_url) kids.push(el("div", {}, "Public live view:"), copyLine(lv.live_url + "/"), el("div", { class: "muted" }, "Open it and sign in with the live-view token/password. Origin checks accept this tunnel only while it runs."));
    if (lv.error) kids.push(el("div", { class: "err" }, lv.error));
  }
  const btns = [];
  if (a.name === "cloudflare-tunnel" && a.installed) {
    const t = S.tunnel || {};
    const lv = (t.targets && t.targets.live) || {};
    const run = t.status === "running" || t.status === "starting";
    const lvRun = lv.status === "running" || lv.status === "starting";
    btns.push(el("button", { class: run ? "" : "primary", onclick: async () => { await post("/api/tunnel", { action: run ? "stop" : "start", target: "mcp" }); refresh(); } }, run ? "Stop MCP tunnel" : "▶ Start MCP tunnel"));
    btns.push(el("button", { class: lvRun ? "" : "primary", onclick: async () => { await post("/api/tunnel", { action: lvRun ? "stop" : "start", target: "live" }); refresh(); } }, lvRun ? "Stop live-view tunnel" : "Publish live view (opt-in)"));
  }
  if (a.managed_by_config) btns.push(el("span", { class: "muted" }, "Enabled by config/CLI/env — remove it there."));
  else if (a.installed) btns.push(el("button", { onclick: async () => { const j = await post("/api/addons", { action: "uninstall", name: a.name }); if (j.ok) { toast("Removed " + a.title, "ok"); refresh(); } } }, "Uninstall"));
  else btns.push(el("button", { class: "primary", onclick: () => installModal(a) }, "Install…"));
  kids.push(el("div", { class: "btns" }, ...btns));
  return el("div", { class: "card item" + (a.installed ? "" : "") }, ...kids);
}
function installModal(a) {
  const conf = el("input", { placeholder: `type ${a.phrase}`, autocomplete: "off" });
  $("modalBox").replaceChildren(el("h3", {}, "Install: " + a.title), el("p", {}, a.summary), el("p", { class: "err" }, "⚠ " + a.warning),
    el("label", {}, "To confirm, type: ", el("code", {}, a.phrase)), conf,
    el("div", { class: "btns" }, el("button", { onclick: () => $("modal").classList.add("hidden") }, "Cancel"),
      el("button", { class: "primary", onclick: async () => { const j = await post("/api/addons", { action: "install", name: a.name, confirm: conf.value }); if (j.ok) { $("modal").classList.add("hidden"); toast(a.title + " installed", "ok"); refresh(); } } }, "Install")));
  $("modal").classList.remove("hidden"); conf.focus();
}
async function renderPanel() {
  const p = $("panel");
  if (tab === "activity") { p.replaceChildren(...feed.slice(-120).reverse().map(l => el("div", { class: "row" }, l))); }
  else if (tab === "approvals") {
    const a = S.approvals || [];
    p.replaceChildren(...(a.length ? a.map(card) : [el("div", { class: "mut" }, "No pending approvals.")]));
  } else if (tab === "files") {
    let data = { uploads: [] };
    try { const r = await fetch("/api/uploads", { credentials: "same-origin" }); if (r.ok) data = await r.json(); } catch { /* offline */ }
    const picker = el("input", { type: "file", multiple: "", accept: UPLOAD_ACCEPT, class: "hidden",
      onchange: async (e) => { await uploadFiles(e.target.files); e.target.value = ""; } });
    const rows = (data.uploads || []).map((u) => {
      const thumb = u.kind === "image"
        ? el("img", { class: "thumb", src: "/api/uploads/raw/" + encodeURIComponent(u.name), alt: "" })
        : el("span", { class: "thumb file" }, u.kind);
      const dims = u.width ? " · " + u.width + "×" + u.height : "";
      const bad = u.kind === "blocked" ? " · blocked" : "";
      return el("div", { class: "card item upload" }, thumb,
        el("div", { class: "grow" }, el("b", {}, u.name),
          el("div", { class: "mut" }, fmtSize(u.size) + " · " + u.kind + dims + bad)),
        el("button", { onclick: () => deleteUpload(u.name) }, "Delete"));
    });
    p.replaceChildren(
      el("div", { class: "btns" }, el("button", { class: "primary", onclick: () => picker.click() }, "Choose files"), picker),
      el("div", { class: "mut" }, "Pick a file, paste it (Ctrl+V) or drag it anywhere in the live view. Images, video, audio, PDF, text or a .zip whose contents pass the scan. The agent can then attach it with upload_file."),
      el("div", { class: "mut" }, `Used ${fmtSize(data.used || 0)} of ${data.quota_mb || 0} MB · max ${data.max_mb || 0} MB per file`),
      ...(rows.length ? rows : [el("div", { class: "mut" }, "No uploads yet.")]));
  } else if (tab === "tools") {
    const rows = []; let last = "";
    for (const t of S.tools || []) {
      if (t.group !== last) {
        last = t.group;
        const gen = (S.tools || []).some(x => x.group === last && x.enabled);
        rows.push(el("div", { class: "row" }, el("b", {}, last), "  ",
          t.core ? el("span", { class: "mut" }, "always on")
                 : el("button", { onclick: () => post("/api/tools", { action: gen ? "disable" : "enable", name: t.group }).then(refresh) }, gen ? "disable group" : "enable group")));
      }
      rows.push(el("div", { class: "row", title: t.security }, el("span", { class: "risk-" + t.risk }, t.risk), " ", t.name, " ",
        el("span", { class: "mut" }, t.scope), " ", t.core ? "" : el("button", { onclick: () => post("/api/tools", { action: t.enabled ? "disable" : "enable", name: t.name }).then(refresh) }, t.enabled ? "disable" : "enable")));
    }
    p.replaceChildren(el("div", { class: "mut" }, "All built-in tools are on by default. Disable anything you do not want the agent to use."), ...rows);
  } else if (tab === "domains") {
    const inp = el("input", { placeholder: "example.com or *.example.com" });
    const mk = (kind) => (S.domains?.[kind] || []).map(d => el("div", { class: "row" }, d, " ", el("button", { onclick: () => post("/api/domains", { action: "remove_" + kind, domain: d }).then(refresh) }, "remove")));
    p.replaceChildren(el("div", { class: "btns" }, inp, el("button", { onclick: () => post("/api/domains", { action: "allow", domain: inp.value }).then(refresh) }, "allow"),
      el("button", { onclick: () => post("/api/domains", { action: "deny", domain: inp.value }).then(refresh) }, "block")),
      el("h4", {}, "Allowed"), ...mk("allow"), el("h4", {}, "Blocked"), ...mk("deny"),
      el("div", { class: "mut" }, "Loopback dev servers (localhost / 127.0.0.1) are allowed, except the agent's own control ports. Private LAN, metadata addresses and non-http(s) schemes stay blocked."));
  } else if (tab === "plugins") {
    const pend = Object.entries(S.pending_plugins || {}), ok = Object.entries(S.loaded_plugins || {});
    p.replaceChildren(el("div", { class: "mut" }, "Plugins are Python code. Review the file, then approve its exact hash. Any edit re-quarantines it."),
      ...pend.map(([f, h]) => el("div", { class: "card item" }, el("b", {}, f), el("div", { class: "mut" }, "sha256 " + h), el("div", { class: "btns" }, el("button", { onclick: () => post("/api/plugins", { action: "approve", file: f, sha256: h }).then(refresh) }, "Approve this exact version")))),
      ...ok.map(([f]) => el("div", { class: "row" }, "✔ " + f + " ", el("button", { onclick: () => post("/api/plugins", { action: "revoke", file: f }).then(refresh) }, "revoke"))),
      ...Object.entries(S.plugin_errors || {}).map(([f, e]) => el("div", { class: "row err" }, f + ": " + e)));
  } else if (tab === "add-ons") {
    p.replaceChildren(el("div", { class: "muted" }, "Optional, human-only switches. The AI agent cannot install or remove these."), ...(S.addon_info || []).map(addonCard));
  } else if (tab === "settings") {
    const hv = el("input", { type: "checkbox", onchange: async (e) => { const j = await post("/api/settings", { human_verification: e.target.checked }); if (j.ok) { S.human_verification = j.human_verification; toast("Human-verification assistance " + (j.human_verification ? "ON" : "OFF"), "ok", 2000); } else e.target.checked = !!S.human_verification; } });
    hv.checked = !!S.human_verification;
    const th = el("input", { type: "checkbox", onchange: (e) => { LS.set("hide_hint", !e.target.checked); } }); th.checked = !LS.get("hide_hint", false);
    p.replaceChildren(
      el("label", { class: "switch card item" }, hv, el("span", {}, el("b", {}, "Human-verification assistance"), el("div", { class: "muted" }, "Detects CAPTCHA / “verify you are human” pages, pauses the agent and shows a small badge. You can solve it in the view; it never solves them for you."))),
      el("div", { class: "card item" }, el("b", {}, "Shared control"), el("div", { class: "muted" }, "You can click, tap, drag and type at any time. While your finger or button is down, the agent holds new actions and runs them after you lift it. Use “Take over” for exclusive control.")),
      el("label", { class: "switch card item" }, th, el("span", {}, el("b", {}, "Show touch hints"))),
      el("dl", { class: "kv" }, el("dt", {}, "Version"), el("dd", {}, S.version || ""), el("dt", {}, "MCP transport"), el("dd", {}, S.mcp_transport || ""),
        el("dt", {}, "Compatibility mode"), el("dd", {}, S.stealth ? "on" : "off"), el("dt", {}, "Add-ons"), el("dd", {}, (S.addons || []).join(", ") || "none")));
  } else if (tab === "audit") {
    const r = await fetch("/api/audit"); const j = r.ok ? await r.json() : [];
    p.replaceChildren(...j.reverse().map(x => el("div", { class: "row" }, `#${x.seq} ${x.event} ${x.tool || ""} ${x.status || x.decision || x.state || ""} ${x.error || ""}`)));
  }
}
function card(a) {
  return el("div", { class: "card item attention" }, el("b", { class: "risk-" + a.risk }, `[${a.risk}] ${a.kind}`), el("div", {}, a.summary),
    el("pre", { class: "mut" }, JSON.stringify(a.details, null, 1).slice(0, 600)),
    el("div", { class: "btns" }, ...a.options.map(o => el("button", { class: o === "deny" ? "danger" : "", onclick: () => post("/api/approval", { id: a.id, decision: o }) }, o.replace("_", " ")))));
}

// ---------- header buttons ----------
$("btnPause").onclick = () => post("/api/control", { action: S.paused ? "resume" : "pause" });
$("btnTake").onclick = () => post("/api/control", { action: S.takeover ? "takeover_off" : "takeover_on" }).then(() => $("stage").focus());
$("btnStop").onclick = () => post("/api/control", { action: S.killed ? "rearm" : "stop" });
$("btnVSkip").onclick = () => post("/api/control", { action: "verification_skip" });
$("btnRelease").onclick = () => post("/api/control", { action: "release_buttons" });
const openSheetIfMobile = () => { if (matchMedia("(max-width:900px)").matches) setSheet(true); };
function setSheet(on) { document.body.classList.toggle("sheet", on); $("btnPanel").setAttribute("aria-expanded", on ? "true" : "false"); }
$("btnPanel").onclick = () => setSheet(!document.body.classList.contains("sheet"));
$("stageWrap").addEventListener("pointerdown", () => { if (document.body.classList.contains("sheet")) setSheet(false); });
$("btnMode").onclick = () => {
  if (S.mode === "trusted") return post("/api/control", { action: "mode", mode: "safe" });
  if (!(S.addons || []).includes("full-control")) {
    const a = (S.addon_info || []).find(x => x.name === "full-control");
    toast("FULL CONTROL needs the separate Full-Control add-on. Opening Add-ons…", "warn");
    tab = "add-ons"; openSheetIfMobile(); render(); if (a) installModal(a); return;
  }
  const scope = el("input", { value: "*", size: 30 }), conf = el("input", { placeholder: "type ENABLE FULL CONTROL", size: 30 });
  $("modalBox").replaceChildren(el("h3", {}, "⚠ Enable FULL CONTROL"),
    el("p", {}, "The agent will act WITHOUT asking for confirmation (including payments, uploads, cookie edits). Safeguards that stay on: audit log, STOP button, authentication, private-network/URL guards, executable-download blocking, sandboxed profile."),
    el("label", {}, "Allowed domains (comma-separated, * = any public site)"), scope, conf,
    el("div", { class: "btns" }, el("button", { onclick: () => $("modal").classList.add("hidden") }, "Cancel"),
      el("button", { class: "danger", onclick: async () => { const j = await post("/api/control", { action: "mode", mode: "trusted", confirm: conf.value, scope: scope.value.split(",").map(s => s.trim()).filter(Boolean) }); if (j.ok) $("modal").classList.add("hidden"); } }, "Enable")));
  $("modal").classList.remove("hidden");
};
$("modal").addEventListener("pointerdown", (e) => { if (e.target === $("modal")) $("modal").classList.add("hidden"); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("modal").classList.contains("hidden")) $("modal").classList.add("hidden"); });

// ---------- human verification feedback ----------
let titleT = null; const baseTitle = document.title;
function notifyAttention(msg) {
  try { navigator.vibrate && navigator.vibrate([200, 100, 200]); } catch { /* unsupported */ }
  clearInterval(titleT); let n = 0; titleT = setInterval(() => { document.title = (n++ % 2 ? "" : "🔔 " + msg + " — ") + baseTitle; if (n > 12 || !document.hidden && n > 4) { clearInterval(titleT); document.title = baseTitle; } }, 800);
}
function onVerification(ev) {
  if (ev.state === "needed") {
    S.verification = { kind: ev.kind, hint: ev.hint, url: ev.url };
    notifyAttention("Human check needed"); toast("Human check — take your time, the agent is waiting", "", 5000);
    if (isHoldChallenge()) holdTip("Press & hold the button — keep holding until it finishes (often 8-10s).");
  } else {
    S.verification = null;
    if (!holdStart) holdTip("");
    toast("Check cleared — agent resumed", "ok", 2500);
  }
  render();
}

// ---------- shared control: mouse, touch, pen via pointer events ----------
const send = (m) => { if (!S.killed && ws && ws.readyState === 1) { ws.send(JSON.stringify(m)); return true; } return false; };
const human = (on) => send({ t: "human", active: on });
const pos = (e) => { const r = $("screen").getBoundingClientRect(); return { x: Math.max(0, Math.min(vw, (e.clientX - r.left) / r.width * vw)), y: Math.max(0, Math.min(vh, (e.clientY - r.top) / r.height * vh)) }; };
const btnName = (e) => ["left", "middle", "right"][e.button] || "left";
const st = $("stage");
let dragScroll = false, oneRight = false, holdMode = false, kbdOpen = false, lastType = "mouse";
let g = null;                      // active touch gesture
let lastTap = { t: 0, x: 0, y: 0 };
let lastHumanAt = 0;
let sharedHintSeen = LS.get("shared_hint_seen", false);
let holdStart = 0, holdTimer = null;
const LONG_MS = 450, SLOP = 10;

function holdTip(msg) {
  const t = $("holdTip");
  if (!msg) { t.textContent = ""; t.classList.add("hidden"); return; }
  t.textContent = msg; t.classList.remove("hidden");
}
function startHoldClock() {
  holdStart = Date.now();
  clearInterval(holdTimer);
  const tick = () => {
    const s = ((Date.now() - holdStart) / 1000).toFixed(1);
    holdTip(`Holding ${s}s — keep holding until it finishes`);
  };
  tick(); holdTimer = setInterval(tick, 200);
}
function stopHoldClock() {
  if (!holdStart) return;
  clearInterval(holdTimer); holdTimer = null;
  const secs = (Date.now() - holdStart) / 1000;
  holdStart = 0;
  if (secs < 0.4) { holdTip(""); holdGuide(); return; }   // a quick tap, not a hold attempt
  if (S.verification && secs < 6) {
    holdTip(`Released after ${secs.toFixed(1)}s — HUMAN often needs 8-10s. Try again and keep holding.`);
    setTimeout(() => { if (!holdStart) holdTip(""); }, 4500);
  } else {
    holdTip(`Held ${secs.toFixed(1)}s`);
    setTimeout(() => { if (!holdStart) holdTip(""); }, 1600);
  }
}
function isHoldChallenge() {
  return !!(S.verification && (S.verification.kind === "px-challenge" || /press\s*(?:&|and)\s*hold/i.test(S.verification.hint || "")));
}
function holdGuide() {
  // Show the guidance when a challenge is (re)loaded in a fresh view too, without stepping on
  // a "released too early" / "hold kept" message that is still on screen.
  if (S.verification && isHoldChallenge() && !holdStart && $("holdTip").classList.contains("hidden"))
    holdTip("Press & hold the button — keep holding until it finishes (often 8-10s).");
}

function hint(msg) {
  if (LS.get("hide_hint", false)) return;
  const h = $("tapHint"); h.textContent = msg; h.classList.remove("hidden", "nudge"); void h.offsetWidth; h.classList.add("nudge");
  clearTimeout(hint.t); hint.t = setTimeout(() => h.classList.add("hidden"), 3500);
}
$("tapHint").onclick = () => $("tapHint").classList.add("hidden");
function firstTouchHint() {
  if (sharedHintSeen) return;
  sharedHintSeen = true; LS.set("shared_hint_seen", true);
  hint("Shared control — the agent waits while you touch");
}
const flush = (msgs) => { for (const m of msgs) send(m); };

st.addEventListener("pointerdown", (e) => {
  lastType = e.pointerType; lastHumanAt = Date.now();
  if (S.killed) { toast("Agent is STOPPED. Re-arm it to interact.", "warn"); return; }
  e.preventDefault(); st.focus({ preventScroll: true }); firstTouchHint();
  // A press that survived an Android pointercancel is still down. Lift it first so the
  // page never sees a second down without an up (and the Release chip is the normal way).
  if ((S.buttons || []).length) {
    for (const b of S.buttons) send({ t: "mouse", type: "up", button: b, ...pos(e) });
    stopHoldClock();
  }
  if (e.pointerType === "mouse") {                                     // desktop: 1:1 mouse
    try { st.setPointerCapture(e.pointerId); } catch { /* ignore */ }
    human(true);
    const button = btnName(e);
    send({ t: "mouse", type: "down", button, ...pos(e) });
    if (button === "left" && isHoldChallenge()) startHoldClock();
    return;
  }
  if (g) return;                                                       // ignore 2nd finger
  try { st.setPointerCapture(e.pointerId); } catch { /* ignore */ }
  const p = pos(e);
  g = { id: e.pointerId, sx: e.clientX, sy: e.clientY, lx: e.clientX, ly: e.clientY, hx: p.x, hy: p.y, mode: "pending", p, t0: Date.now(), buf: [] };
  human(true);
  if (isHoldChallenge()) {
    // A HUMAN/PerimeterX "press & hold" check must see the pointer go down NOW and stay
    // down for the whole hold. Waiting for the 450 ms long-press timer would shorten the
    // hold (and treating movement as scroll would cancel it), so during a hold check the
    // touch goes straight to the page as a real press. Other checks keep normal scrolling.
    g.mode = "hold";
    send({ t: "mouse", type: "down", button: oneRight ? "right" : "left", ...p });
    startHoldClock();
    ripple(p.x, p.y, true);
    return;
  }
  g.timer = setTimeout(() => {                                         // long-press => press & hold, then drag
    if (!g || g.mode !== "pending") return;
    g.mode = "hold"; navigator.vibrate && navigator.vibrate(30);
    send({ t: "mouse", type: "down", button: oneRight ? "right" : "left", ...g.p });
    if (isHoldChallenge()) startHoldClock();
    ripple(g.p.x, g.p.y, true);
  }, LONG_MS);
}, { passive: false });

st.addEventListener("pointermove", (e) => {
  if (e.pointerType === "mouse") { const n = Date.now(); if (n - sentMove > 33) { sentMove = n; send({ t: "mouse", type: "move", ...pos(e) }); } return; }
  if (!g || e.pointerId !== g.id) return;
  const moved = Math.hypot(e.clientX - g.sx, e.clientY - g.sy);
  if (g.mode === "pending" && moved > SLOP) {
    clearTimeout(g.timer); g.mode = dragScroll ? "scroll" : "drag";
    if (g.mode === "drag") { g.buf.push({ t: "mouse", type: "move", ...g.p }, { t: "mouse", type: "down", button: "left", ...g.p }); }
  }
  if (g.mode === "hold") {
    // Do not stream a fixed 40 Hz grid of identical positions: that is a clean automation
    // signal. The server adds a small irregular tremor while the button is down; here we
    // only forward real finger movement.
    const p = pos(e);
    if (Math.hypot(p.x - g.hx, p.y - g.hy) < 0.8) return;
    const n = Date.now();
    if (n - sentMove > 30 + Math.random() * 25) { sentMove = n; g.hx = p.x; g.hy = p.y; send({ t: "mouse", type: "move", ...p }); }
  }
  else if (g.mode === "drag") { const n = Date.now(); if (n - sentMove > 25) { sentMove = n; g.buf.push({ t: "mouse", type: "move", ...pos(e) }); } }
  else if (g.mode === "scroll") {
    const r = $("screen").getBoundingClientRect(), k = vw / r.width;
    g.buf.push({ t: "mouse", type: "wheel", dx: (g.lx - e.clientX) * k, dy: (g.ly - e.clientY) * k, ...pos(e) });
  }
  g.lx = e.clientX; g.ly = e.clientY;
}, { passive: false });

const endPointer = (e, cancel) => {
  if (e.pointerType === "mouse") {
    send({ t: "mouse", type: "up", button: btnName(e), ...pos(e) });
    stopHoldClock();
    human(false);
    return;
  }
  if (!g || e.pointerId !== g.id) return;
  clearTimeout(g.timer); const gg = g; g = null; const p = pos(e);
  if (gg.mode === "hold") {
    if (cancel) {
      // Android may cancel a long press (context menu / gesture) even with touch-action:none.
      // Do not lift a press the human is still holding: keep it down and let the Release
      // chip (or the server's 30 s safety net) end it.
      holdTip("Hold kept — tap Release when done");
      toast("Long-press was interrupted; the button is still held. Tap Release to let go.", "warn", 5000);
      human(false);                                                   // the held button still keeps the agent waiting
      return;
    }
    send({ t: "mouse", type: "move", ...p }); send({ t: "mouse", type: "up", button: oneRight ? "right" : "left", ...p });
    stopHoldClock();
    if (oneRight) setRight(false);
  } else if (gg.mode === "drag") {
    gg.buf.push({ t: "mouse", type: "move", ...p }, { t: "mouse", type: "up", button: "left", ...p });
    flush(gg.buf);
  } else if (gg.mode === "scroll") {
    flush(gg.buf);
  } else if (!cancel) {
    tap(gg.p);                                                         // plain tap runs on lift
  }
  human(false);
};
st.addEventListener("pointerup", (e) => endPointer(e, false));
st.addEventListener("pointercancel", (e) => endPointer(e, true));
function tap(p) {
  const now = Date.now(), dbl = now - lastTap.t < 320 && Math.hypot(p.x - lastTap.x, p.y - lastTap.y) < 25 * vw / Math.max(1, $("screen").getBoundingClientRect().width);
  lastTap = dbl ? { t: 0, x: 0, y: 0 } : { t: now, ...p };
  const button = oneRight ? "right" : "left";
  send({ t: "mouse", type: "move", ...p });
  if (holdMode) {                                                      // Hold toggle: tap = press, next tap = release
    const held = (S.buttons || []).includes(button);
    send({ t: "mouse", type: held ? "up" : "down", button, ...p });
    if (!held) ripple(p.x, p.y, true); setRight(false); return;
  }
  send({ t: "mouse", type: "down", button, count: dbl ? 2 : 1, ...p }); send({ t: "mouse", type: "up", button, count: dbl ? 2 : 1, ...p });
  ripple(p.x, p.y); setRight(false);
  setTimeout(() => send({ t: "focus_query" }), 250);
}
st.addEventListener("wheel", (e) => { if (!S.killed) { e.preventDefault(); send({ t: "mouse", type: "wheel", dx: e.deltaX, dy: e.deltaY, ...pos(e) }); } }, { passive: false });
st.addEventListener("contextmenu", (e) => { e.preventDefault(); });
st.addEventListener("dragstart", (e) => e.preventDefault());
st.addEventListener("keydown", (e) => { lastHumanAt = Date.now(); if (!S.killed) { e.preventDefault(); send({ t: "key", type: "down", key: e.key }); } });
st.addEventListener("keyup", (e) => { if (!S.killed) { e.preventDefault(); send({ t: "key", type: "up", key: e.key }); } });
st.addEventListener("paste", (e) => { if (!S.killed) { e.preventDefault(); send({ t: "text", text: e.clipboardData.getData("text") }); } });

// touch chips
function setRight(v) { oneRight = v; setChip("btnRight", "right", "Right-click", oneRight); }
$("btnDrag").onclick = () => { dragScroll = !dragScroll; setChip("btnDrag", "scroll", "Drag = scroll", dragScroll); toast(dragScroll ? "One-finger drag now scrolls the page" : "One-finger drag now drags (press & move)", "", 2000); };
$("btnRight").onclick = () => setRight(!oneRight);
$("btnHold").onclick = () => { holdMode = !holdMode; setChip("btnHold", "hold", holdMode ? "Holding — tap to release" : "Hold button", holdMode); if (holdMode) toast("Tap = press and hold. Tap again to release.", "", 2500); };

// ---------- mobile keyboard ----------
const kbd = $("kbd"), SENT = "\u200b";                                  // sentinel char keeps Backspace detectable on Android
const resetKbd = () => { kbd.value = SENT; try { kbd.setSelectionRange(1, 1); } catch { /* ignore */ } };
function openKbd(info) {
  kbd.setAttribute("inputmode", info?.inputmode || (info?.type === "number" ? "numeric" : info?.type === "email" ? "email" : info?.type === "url" ? "url" : info?.type === "tel" ? "tel" : "text"));
  kbd.setAttribute("enterkeyhint", info?.multiline ? "enter" : "go");
  kbd.style.pointerEvents = "auto"; resetKbd(); kbd.focus({ preventScroll: true }); kbdOpen = true; setChip("btnKbd", "kbd", "Keyboard", true);
}
function closeKbd() { kbd.blur(); kbd.style.pointerEvents = "none"; kbdOpen = false; setChip("btnKbd", "kbd", "Keyboard", false); }
function onFocus(ev) {
  if (S.killed) return;
  const recent = kbdOpen || Date.now() - lastHumanAt < 2500;   // do not pop the keyboard for agent-driven focus
  if (ev.editable) {
    if (!recent) return;
    if (lastType === "touch" || lastType === "pen" || matchMedia("(pointer:coarse)").matches) { openKbd(ev); }
    else { $("btnKbd").classList.add("attn"); setTimeout(() => $("btnKbd").classList.remove("attn"), 3000); }
  } else if (kbdOpen && lastType !== "mouse") closeKbd();
}
$("btnKbd").onclick = () => { if (kbdOpen) closeKbd(); else openKbd(null); };
kbd.addEventListener("blur", () => { kbdOpen = false; setChip("btnKbd", "kbd", "Keyboard", false); });
let composing = false;
kbd.addEventListener("compositionstart", () => { composing = true; });
kbd.addEventListener("compositionend", (e) => { composing = false; lastHumanAt = Date.now(); if (e.data) send({ t: "text", text: e.data }); resetKbd(); });
kbd.addEventListener("beforeinput", (e) => {
  lastHumanAt = Date.now();
  if (composing || e.isComposing) return;
  if (e.inputType === "insertText" && e.data) { e.preventDefault(); send({ t: "text", text: e.data }); }
  else if (e.inputType === "insertFromPaste" || e.inputType === "insertReplacementText") { e.preventDefault(); if (e.data) send({ t: "text", text: e.data }); }
  else if (e.inputType === "insertLineBreak" || e.inputType === "insertParagraph") { e.preventDefault(); send({ t: "key", type: "press", key: "Enter" }); setTimeout(() => send({ t: "focus_query" }), 300); }
  else if (e.inputType === "deleteContentBackward") { e.preventDefault(); send({ t: "key", type: "press", key: "Backspace" }); }
  else if (e.inputType === "deleteContentForward") { e.preventDefault(); send({ t: "key", type: "press", key: "Delete" }); }
});
kbd.addEventListener("input", () => { if (!composing) { const v = kbd.value.replace(SENT, ""); if (v) send({ t: "text", text: v }); resetKbd(); } });   // fallback for keyboards that skip beforeinput
kbd.addEventListener("keydown", (e) => {
  lastHumanAt = Date.now();
  if (e.isComposing || e.key === "Process" || e.key === "Unidentified") return;
  const special = e.key.length > 1 || e.ctrlKey || e.metaKey || e.altKey;
  if (special) {
    e.preventDefault();
    const mods = ["Control", "Meta", "Alt", "Shift"];
    const key = mods.includes(e.key) ? e.key : [e.ctrlKey && "Control", e.metaKey && "Meta", e.altKey && "Alt", e.shiftKey && e.key.length > 1 && "Shift", e.key].filter(Boolean).join("+");
    send({ t: "key", type: "press", key });
    if (e.key === "Tab") setTimeout(() => send({ t: "focus_query" }), 200);
  }
});
boot();
