# mcp-browser-agent

A **security-first MCP server** that lets an AI agent drive a real (sandboxed) Chromium browser — search, navigate, click, type, fill forms, download, test — while you **watch live from a separate authenticated URL, pause or STOP it, and take over the mouse and keyboard at any moment**.

* 136 tools: **26 core** (always on) + **110 enabled by default** in 16 groups (automation, cookies, storage, downloads, forms, network, emulation, dom, media, OCR, testing, productivity, …); disable any tool or group in the live view. [Tool reference](docs/TOOLS.md)
* **SAFE mode (default)**: asks you before sensitive actions. **FULL CONTROL mode**: explicit opt-in, no per-action prompts, scoped, still audited and stoppable.
* **Automation helpers**: `act` runs up to 25 allow-listed steps in one call (each step still goes through the guard/approval/audit/rate-limit pipeline), `verify` returns PASS/FAIL checks, `macro_status`/`macro_export` turn successful steps into a Playwright script or pytest test (secrets become `REPLAY_SECRET_n` env vars), and `extract_table` returns HTML/ARIA tables as markdown, CSV or JSON. [Automation details](docs/AUTOMATION.md)
* **Agent ergonomics**: click by visible label/role (`click_el`) instead of guessing coordinates, wait for text/URL/DOM idle with `wait_until`, type real newlines and emoji with `type_multiline`, scope clicks to the correct visible dialog, and check a page with `find_elements`/`page_digest` instead of a screenshot. A stale ref is re-attached only when its element signature matches exactly; `session_guard`/`recover_page` handle a blank tab or login wall.
* **Separate add-ons** (human-only, never reachable by the agent): token-free MCP access for connectors that cannot send headers, a runtime FULL CONTROL switch, and a one-click Cloudflare tunnel with a correct Host header for the configured port. [Add-ons](docs/ADDONS.md)
* **Live view on desktop and mobile**: shared control (you can click/tap/type at any time; the agent waits while your finger or button is down), plus pause/stop and an explicit **Take over** for exclusive control. Touch gestures, long-press/hold, an automatic on-screen keyboard and a bottom-sheet control panel.
* **Human-verification hand-off**: detects CAPTCHA / "are you human?" pages, pauses the agent and shows a small badge; you solve it in the shared view. It never tries to solve or bypass them.
* **Screen recording**: `record_video` captures a fixed clip, or `start_recording`/`stop_recording` records while the agent keeps working — whole viewport, one element (`ref`) or a rectangle, with custom seconds/fps/quality/bitrate/resolution. It returns a labelled storyboard (and `video_frames` re-reads any saved moment), saved as MP4/WebM/GIF in the sandbox; no audio.
* **Files you share**: add images, video, audio, PDF, text or a checked `.zip` in the live view's **Files** tab — pick, paste (`Ctrl+V`) or drag them anywhere onto the live view. They land in the sandbox `uploads/` folder (25 MB per file, 200 MB total by default), so the agent can attach one with `upload_file` (file inputs or real drag-and-drop zones) or read it as text/OCR. The agent only ever sees that folder, and **only you can delete files** — "Delete" in the Files panel; there is no agent delete tool.
* **Local dev servers work**: loopback (`localhost`, `127.0.0.1`, `::1`) is allowed, except the agent's own control/live-view ports. Private LAN and cloud-metadata addresses stay blocked.
* **Tor mode (`--tor`)**: route Chromium through Tor SOCKS5 (default `127.0.0.1:9050`; `--tor-port 9150` for Tor Browser/Orbot), fail closed if Tor is unreachable, disable the loopback proxy bypass / QUIC / DNS prefetch / non-proxied WebRTC UDP, and resolve hostnames through Tor instead of local DNS. `get_status` and the audit log report Tor. For a device-wide Tor VPN (no proxy flags; `.onion` sites work), see `--tor-vpn` below. See [Use Tor](#use-tor---tor).
* **Browser selection**: Termux uses its system Chromium; on desktop the agent detects Brave/Chrome/Chromium (and asks when both Brave and Chrome/Chromium are installed).
* Python ≥ 3.10, MIT licensed. Built on the official MCP SDK + Playwright + Starlette (see [Credits](#credits--acknowledgements)).

![live view](docs/screenshots/live-view-safe.png)
![approval](docs/screenshots/approval-prompt.png)
| Take over | Tools / Full Control |
|---|---|
| ![takeover](docs/screenshots/takeover.png) | ![tools](docs/screenshots/full-control-tools.png) |

## One-command install

Copy one line into a terminal. It downloads the latest source, installs the
runtime (Python, and Termux's Chromium or Playwright's Chromium), sets up the
isolated browser, and **starts everything** — then prints the authenticated
live-view URL.

**Termux, Linux and macOS**
```bash
curl -fsSL https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.sh | bash
```

**Windows 10/11 (PowerShell)**
```powershell
irm https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.ps1 | iex
```

Install without starting the server:
```bash
curl -fsSL https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.sh | bash -s -- --no-run
```
```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.ps1))) -NoRun
```

The scripts are short and public — read them first if you prefer:
[`install.sh`](install.sh) · [`install.ps1`](install.ps1). They are
idempotent: re-running upgrades the environment and keeps an existing
`config.yaml`. On Termux they use the system Chromium and prebuilt Android
wheels; on desktops they install Playwright's Chromium.

Useful installer flags: `--dir PATH` (install location), `--no-browser`,
`--no-run`, `--addons external-access,cloudflare-tunnel`, `--tunnel`,
`--tunnel-live`; on Windows `-Dir`, `-NoBrowser`, `-NoRun`, `-Addons`, `-Tunnel`,
`-TunnelLive`. On Termux these flags are forwarded to the combined launcher.

Install and start with the public tunnel (add `external-access` only if your client cannot send the bearer header):
```bash
curl -fsSL https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.sh | bash -s -- \
  --addons cloudflare-tunnel --tunnel
```
```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.ps1))) `
  -Addons cloudflare-tunnel -Tunnel
```
Add `--tunnel-live` (`-TunnelLive`) to publish the authenticated live view through a second tunnel as well.

## Manual install
```bash
git clone https://github.com/NRXQuantum/mcp-browser-agent && cd mcp-browser-agent
python3 -m venv .venv && . .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .                                       # extras: .[media] .[ocr] .[dev]
python -m playwright install chromium                  # Linux fresh hosts: add --with-deps
```
**Termux/Android:** use the native installer instead of `playwright install`:
```bash
bash scripts/termux-install.sh
mcp-browser-agent-termux        # starts Chromium + agent; Ctrl+C stops both
```
See [docs/TERMUX.md](docs/TERMUX.md).

| OS | Status |
|---|---|
| Linux | **CI matrix** on `ubuntu-latest` (Python 3.10/3.12/3.13); the same code path was also exercised on Termux/Android |
| macOS / Windows | **CI matrix** on `macos-latest` and `windows-latest` (Python 3.10/3.12/3.13); not run by hand in this audit. Windows: use PowerShell; `chmod` hardening of files is best-effort |
| Termux (Android) | **Verified on-device** (aarch64, Python 3.14, native Chromium) — full test suite plus a real public tunnel; see [docs/TERMUX.md](docs/TERMUX.md) and [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) |
| VPS / cloud | Works; keep the live view on loopback and use an SSH tunnel (below), or deliberately publish the authenticated live view with the opt-in tunnel |

## Run
```bash
mcp-browser-agent serve                       # stdio MCP + live view on http://127.0.0.1:8765
```
The terminal prints, e.g. `Live view: http://localhost:8765/#token=…`. Open it: the token (in the URL *fragment*, never sent to a server or logged) is exchanged for an HttpOnly session cookie and scrubbed from the address bar. Visible browser window: `--headed`.

### Change the port (flag, env var, or config file)
```bash
mcp-browser-agent serve --port 9000
MBA_PORT=9000 mcp-browser-agent serve
echo "port: 9000" > config.yaml && mcp-browser-agent serve --config config.yaml   # see config.example.yaml
```
Precedence: defaults < config file < `MBA_*` env < CLI flags. MCP-over-HTTP port: `--mcp-port`. Give both ports the **same** value to serve the live view and MCP from one listener — see the next section.

### One port for both services (optional)
The MCP endpoint and the live view normally use two ports (`port: 8765`, `mcp_port: 8766`). Set both to the same value
(config, `--port X --mcp-port X`, or `MBA_PORT=X MBA_MCP_PORT=X`) and the server starts **one** uvicorn listener:
`/` is the live view and `/mcp` is streamable-HTTP MCP. No second bind is attempted.
```bash
mcp-browser-agent serve --transport streamable-http --port 8766 --mcp-port 8766
# -> live view http://127.0.0.1:8766/   +   MCP http://127.0.0.1:8766/mcp
```
```yaml
# config.yaml
transport: streamable-http
port: 8766
mcp_port: 8766
```
What stays true in shared mode: `/mcp` keeps its bearer-token check (unless `external-access`), Host allow-list,
`Origin` rejection, rate limit and audit entries. The live-view CSRF rule is skipped only for `/mcp` because MCP
clients are not browsers. `/mcp` also rejects direct non-loopback clients, so binding the live view to `0.0.0.0`
does not publish MCP on the LAN (a Cloudflare tunnel still works: cloudflared connects from `127.0.0.1`).

Safety interlock: if `external-access` is installed **and** `--tunnel-live` is enabled, the live-view tunnel would make
`/mcp` token-free on a public URL. The server refuses to start and asks you to use two different ports; pass
`--allow-open-shared-mcp` only if you accept that risk. The same check runs for a normal `serve` command and for the
Termux launcher, which no longer injects `--port/--mcp-port` defaults so `config.yaml` can select the shared setup.

Because shared mode reuses the live-view listener, `host`, TLS (`--tls-cert/--tls-key`), `allowed_hosts`,
`allowed_origins` and `rate_limit_per_min` apply to both surfaces; the live view still needs its token/password and
`/mcp` still needs its bearer token (unless `external-access`). If both the MCP tunnel and the live-view tunnel are
running, both public Origins are accepted for the live view while they run (each tunnel is an explicit human action).

### Use Tor (`--tor`)
Start Tor (or Orbot) **before** starting the agent. Then pick the matching form below — the only change to an
existing command is adding `--tor` (and `--tor-port N` only if Tor is not on the default port `9050`).

**A. Termux — use the combined launcher** (it starts Chromium with the Tor/leak flags AND the agent):
```bash
# default Tor SOCKS port 9050
mcp-browser-agent-termux --tor

# exact same flags as your usual launcher command, with --tor added
mcp-browser-agent-termux --tor --transport streamable-http --mcp-port 8766 --trusted

# Tor on another port (Tor Browser / Orbot often use 9150)
mcp-browser-agent-termux --tor --tor-port 9150
```

**B. Desktop / VPS / `mcp-browser-agent serve`** (when `serve` launches Chromium itself; do not pass `--cdp-url`):
```bash
# minimal: stdio MCP + live view on the default ports
mcp-browser-agent serve --tor

# streamable-HTTP MCP + live view, with the usual trusted options
mcp-browser-agent serve --tor --transport streamable-http --mcp-port 8766 --trusted

# Tor on another port
mcp-browser-agent serve --tor --tor-port 9150
```
Put `--tor` **after** the `serve` word: write `mcp-browser-agent serve --tor ...`, not
`mcp-browser-agent --tor serve ...`.

**C. Set it once in `config.yaml`** (then keep using your normal start command):
```yaml
# config.yaml
tor: true
tor_port: 9050        # change to 9150 for Tor Browser/Orbot
```
```bash
mcp-browser-agent serve --config config.yaml
mcp-browser-agent-termux          # the launcher also reads tor/tor_port from its repo config.yaml
```
Environment equivalent: `MBA_TOR=1` and `MBA_TOR_PORT=9150`. `--tor-port 9150` on the command line also implies
`--tor` (no need to type both).

**What it does / what you should see**
- **Fail closed:** startup checks SOCKS5 at `127.0.0.1:<tor_port>`. If nothing answers, it stops with a clear error
  instead of connecting directly.
- **Leak protections:** Chromium uses the Tor proxy with `<-loopback>` (localhost is proxied too), QUIC and DNS
  prefetch disabled, and WebRTC non-proxied UDP disabled.
- **DNS:** Tor mode skips local DNS resolution so host names are resolved by Tor. Literal private/metadata IPs and
  internal host names stay blocked; `.onion` names go to the proxy without local DNS.
- **Check it:** ask the agent for `get_status`; it reports `tor: true` and `tor_proxy: "socks5://127.0.0.1:9050"`
  (or your chosen port). Startup also writes a `tor` audit event.
- **Common mistakes:** do not set both `proxy:` and `tor` (choose one); do not pair `--tor` with an external
  `--cdp-url` on `serve` (use the Termux launcher, or let `serve` launch its own Chromium); check the port —
  `9050` is the default, `9150` is typical for Tor Browser/Orbot.
- **Scope:** only browser traffic is routed through Tor — `update`/tunnel helper requests and the live-view/MCP
  listeners are not. Tor hides your IP but not cookies/logins/profiles or browser fingerprint; use `--ephemeral`
  when you need a clean session. Sites may challenge Tor exits; the agent never bypasses CAPTCHA/human checks.

#### Device-wide Tor VPN (`--tor-vpn`)
If a separate app already routes the whole device through Tor (VPN mode, e.g. Orbot), use `--tor-vpn` **instead of**
`--tor`. Chromium is then started with no proxy flag, so `.onion` links open normally in the browser.
```bash
mcp-browser-agent-termux --tor-vpn
mcp-browser-agent serve --tor-vpn
```
Set `tor_vpn: true` in `config.yaml` or `MBA_TOR_VPN=1` to make it the default. Before every navigation the agent
checks that a `.onion` name actually resolves; if the VPN is off the navigation is refused instead of going out
directly. `--tor` and `--tor-vpn` cannot be combined, and `proxy:` is rejected in both modes. `get_status` reports
`tor_vpn: true`, `tor_vpn_ok: true`, `tor: true` and `tor_proxy: null`.

### Temporary combined test preset (public MCP + no bearer + trusted + Tor)
For a short integration test that exercises the tunnel, add-ons and Tor together, use this exact command:
```bash
# Termux launcher
mcp-browser-agent-termux --ephemeral --tor --transport streamable-http --mcp-port 8766 --trusted --addon external-access --tunnel

# Desktop / VPS (`serve` launches Chromium itself)
mcp-browser-agent serve --ephemeral --tor --transport streamable-http --mcp-port 8766 --trusted --addon external-access --tunnel
```
Add `--tor-port 9150` if Tor is on that port, and remove `--ephemeral` only if the test needs saved logins.

What this one command enables:
- `--transport streamable-http --mcp-port 8766 --tunnel`: starts an HTTP MCP endpoint and prints a temporary public
  `.../mcp` URL only after its hostname resolves and the public HTTPS edge answers (the live view stays local on
  `8765`; `--tunnel` publishes `/mcp` only). `auto` (the default) tries a Cloudflare quick tunnel first and falls back
  to `localhost.run` over SSH if Cloudflare is rate-limited or assigns a hostname that does not resolve.
- `--addon external-access`: that `/mcp` URL needs **no bearer token** (the live view still requires its own sign-in).
- `--trusted`: starts in **FULL CONTROL** (no per-action approval; URL/SSRF guards, audit and STOP still active).
- `--tor`: routes Chromium through Tor (fail-closed).
- `--ephemeral`: throw-away browser profile.

**Warning: anyone with the printed URL can drive the browser while this runs.** Use only a temporary test fixture or
dedicated test account, never your real logins; keep the two ports separate (`--port` and `--mcp-port` different) and
do not add `--tunnel-live`; stop the process (`Ctrl+C`) right after testing. Tor must be running; `cloudflared` is
optional because `localhost.run` (SSH) is the automatic fallback. A `*.lhr.life` fallback URL rotates periodically, so
reconnect with the freshly printed URL if it stops working. If you paste the command into another assistant, give it the exact command plus the repository README link so
no flags are paraphrased or dropped.

### Configuration file, environment and flags
The full annotated set of keys is in [config.example.yaml](config.example.yaml). A minimal v0.3.0 example:
```yaml
# config.yaml — run with: mcp-browser-agent serve --config config.yaml
host: 127.0.0.1              # keep loopback (a non-loopback bind forces TLS)
port: 8765                   # live view
transport: streamable-http
mcp_port: 8766
mode: safe                   # safe | trusted (trusted = FULL CONTROL)
human_verification: true
allow_localhost: true        # loopback dev servers (own control ports stay blocked)
tools_default_on: true       # all built-in tools; disable any in the live view
# browser_choice: auto       # auto | brave | chrome | chromium | edge (desktop)
addons: [external-access, cloudflare-tunnel]
tunnel: true                 # start the MCP quick tunnel with the server
tunnel_live: false           # also publish the live view (explicit opt-in)
# cloudflared_path: /usr/bin/cloudflared
```
Every setting can also be an `MBA_<KEY>` environment variable (`MBA_PORT`, `MBA_MCP_PORT`,
`MBA_HUMAN_VERIFICATION`, `MBA_ADDONS=external-access,cloudflare-tunnel`, `MBA_TUNNEL=1`, …).
List values are YAML lists or comma-separated environment values; booleans accept
`true/false/1/0/yes/on`. Put `token` and `password` in `MBA_TOKEN` / `MBA_PASSWORD`, not in the file.
`persist_token: true` (or installing `external-access`) keeps one live-view token in `<home>/token` (0600)
across restarts; otherwise a new token is generated each run. See
[docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) for browser compatibility keys (`stealth`, `human_mouse`, `user_agent`,
`locale`, `timezone`, `browser_channel`, `browser_choice`, `use_existing_context`).

### Connect your agent
**stdio** (Claude Desktop, Cursor, Claude Code, …):
```json
{ "mcpServers": { "browser": { "command": "/path/to/.venv/bin/mcp-browser-agent", "args": ["serve", "--port", "8765"] } } }
```
The live-view URL is printed on the server's **stderr** (stdout is reserved for MCP) — run it once in a terminal, or use a fixed `MBA_TOKEN`/`MBA_PASSWORD` in the client's `env` and open `http://127.0.0.1:8765`.
**Streamable HTTP**: `MBA_TOKEN=… mcp-browser-agent serve --transport streamable-http --mcp-port 8766` → `http://127.0.0.1:8766/mcp` with header `Authorization: Bearer <token>`.

### Live View: watch, pause, stop, take over
In the live view you see the page, the agent's **pointer, click ripples, typed keys** (secrets masked), tabs, the action feed, and the mode badge. Buttons: **Pause/Resume**, **■ STOP** (kill switch: cancels the running action, denies pending approvals, blocks all further calls until re-armed), **Take over** (exclusive control: your mouse, wheel, keyboard and paste go straight into the sandboxed browser while the agent waits; keystrokes are never logged) and **Release**. The side panel has approvals, tools (all built-in tools are on by default; disable any), domains, plugins (hash approval), add-ons, settings and the audit log.

**Shared control.** You do not need to press **Take over** to interact. Click, tap, drag or type at any time: the agent pauses new tool calls while your finger or mouse button is down, queues the gesture, runs it on release, then continues. Touch gestures are queued and executed on lift, so the page never receives a half-finished human action. **Take over** remains available when you want the agent fully blocked for a longer session.

**Phone / tablet.** A touch bar is always available: **Drag = scroll** (toggle one-finger drag between dragging and scrolling), **Right-click**, **Hold button** (tap to press, tap again to release), **Keyboard**, and **Release held button** (shown whenever a button is down). A tap is a click, a double-tap is a double-click, and a long press (~450 ms) presses and holds so you can drag. Tapping an editable field on a coarse-pointer device opens the on-screen keyboard automatically; the Keyboard chip toggles it manually. While verification is needed, a small badge appears (it never takes over the screen). Ending takeover or pressing STOP releases any held buttons. On narrow screens the side panel becomes a bottom sheet.

### Search and bot checks
`search` uses DuckDuckGo by default. Google is much more aggressive: from many mobile/carrier IPs it returns its `/sorry` "unusual traffic" page even for a real, headed Chrome, so no browser-compatibility patch can guarantee it. The agent **never solves or bypasses** that challenge. Instead, with `search_fallback` on (default), both `search` and a direct `navigate` to a challenged Google/Bing search URL retry the same query on `search_fallback_engine` (DuckDuckGo) and report that they did so. Use `--no-search-fallback` / `search_fallback: false` to turn that off, or `--search-fallback-engine brave` to choose another engine. DuckDuckGo, Brave and Bing work from the same network where Google blocks.

Compatibility mode (`stealth`, on by default) fixes the cheap tells — `navigator.webdriver`, the `HeadlessChrome` UA, missing plugins/languages, the SwiftShader WebGL renderer, an 800x600 screen smaller than the window, a missing `chrome.runtime`, `Notification.permission` stuck at `denied`, WebGL returning null under `failIfMajorPerformanceCaveat`, and leaked Playwright globals — and the **profile is persistent by default on every platform** (`<home>/profiles/default`) so cookies, consent and logins are not reset every launch (a brand-new browser each time is itself suspicious). Use `--ephemeral` for a throw-away cookie jar and `--reset-profile` to clear the saved one. Client hints (`navigator.userAgentData`) are deliberately **not** rewritten: a Chromium build reports `Chromium` in both JS and the HTTP `Sec-CH-UA` header, and the old "Google Chrome" override contradicted the real header. Top-level navigations are re-fetched once to validate every redirect hop; that re-fetch lacks `Sec-Fetch-Mode/Dest/Site`, which HUMAN/PerimeterX treats as a bot. If it returns a 4xx PX/Cloudflare page, the agent drops the cookies that response set, restores the pre-navigation cookie jar, and retries once as a **real** Chromium navigation before handing any remaining challenge to you. `human_mouse` (also on by default) draws agent pointer moves as curved, variable-speed paths with Fitts's-law step counts, small jitter, occasional overshoot/correction and micro-pauses, instead of teleporting in a straight line; sites that score pointer trajectories are a real bot signal. Use `--ephemeral` (`--fresh-profile` on the Termux launcher) for a throw-away profile and `--no-human-mouse` for the old straight-line moves. This is best-effort compatibility, not a CAPTCHA bypass; see [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) for what was actually measured.

On Termux the launcher now starts Chromium with SwiftShader WebGL enabled and **adopts its persistent profile context** (`--use-existing-context`), so a HUMAN/PerimeterX check you solve once is much less likely to come back on the next run. When attaching the agent to your own desktop browser with `--cdp-url`, that profile reuse is **opt-in** because the agent would also see whatever accounts are logged in there; without it, a fresh isolated context is used.

### Human verification (CAPTCHA / "are you human?")
On by default. The live view watches for visible reCAPTCHA, hCaptcha, Cloudflare Turnstile and Arkose frames plus common interstitials (Google `/sorry`, Cloudflare "Just a moment…", PerimeterX/HUMAN's "It needs a human touch" / "Press & Hold"). On detection it writes a `human_verification` audit event, shows a **small badge** (not a screen-wide banner), vibrates/flashes the title, and pauses the agent — shared control already lets you interact, so no forced takeover is needed. While a check is showing, a touch goes to the page immediately as a real press (no 450 ms long-press delay), so a press-and-hold widget receives the full hold. A hold timer tells you to keep holding (HUMAN usually needs **8–10 s**); the agent approaches the button with a short curved path and adds a little irregular drift while the button is down, instead of a frozen or perfectly regular pointer. If Android cancels a long press, the button is **not** released: tap **Release** (or wait for the 30 s safety release) and the hold stays under your control. Ordinary tool calls then wait for you and, after 30 s, return a clear "do not solve it" error; `check_verification(wait_seconds=…)` polls for up to 120 s. The project never solves, bypasses or outsources a challenge. When the challenge has been gone for two consecutive checks (about 2–4 s), the badge clears and the agent resumes. Disable with `--no-human-verification`, `human_verification: false`, or the live-view **Settings** toggle (the toggle persists in `state.json` and overrides the startup default).

### Remote access (VPS)
Keep `127.0.0.1` and tunnel: `ssh -L 8765:127.0.0.1:8765 user@server`, then open `http://localhost:8765/#token=…`. Binding to another interface forces TLS with a generated self-signed certificate (or pass `--tls-cert/--tls-key`); you must also add `--allowed-host name:port` for the Host header. Plain HTTP on a non-loopback host needs `--insecure-http-remote` (don't).

For a hosted platform or reverse proxy that terminates TLS (Render, Fly.io, nginx in another container), see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md): `allow_remote_mcp` lets the shared port accept the proxy's non-loopback peer and forwarded `Host`, while the bearer token and the browser-`Origin` rejection stay enforced.

### Add-ons: token-free MCP, runtime Full Control and one-click public URL
Add-ons are separate capability switches only **you** can install — the agent has no tool that can list, install or remove them. Install only the ones you need:

| Add-on | What it enables | Live-view confirmation phrase |
|---|---|---|
| `external-access` | Token-free MCP endpoint for clients that cannot send an `Authorization` header | `ENABLE TOKEN-FREE ACCESS` |
| `full-control` | Runtime **SAFE → FULL CONTROL** switch; removing it drops back to SAFE immediately | `INSTALL FULL CONTROL` |
| `cloudflare-tunnel` | One-click public HTTPS quick tunnel for the MCP endpoint, and separately for the live view | `ENABLE PUBLIC TUNNEL` |

```bash
mcp-browser-agent addon list
mcp-browser-agent addon install external-access
mcp-browser-agent addon install full-control
mcp-browser-agent addon install cloudflare-tunnel
```
`--addon NAME` (repeatable) enables an add-on for that run. `addons:` in the config file and `MBA_ADDONS=a,b` are declarative; declared add-ons cannot be removed from the live view. See [docs/ADDONS.md](docs/ADDONS.md) for lifecycle, storage and audit events.

On Termux, the combined launcher accepts the same serve flags:
```bash
mcp-browser-agent-termux --tunnel                    # public MCP URL
mcp-browser-agent-termux --tunnel --tunnel-live      # public MCP + authenticated live view
```
The launcher prints the **Public MCP URL** and **Public Live View** (when that tunnel is running) only after the public
hostname resolves and the HTTPS edge answers for it. A URL shown earlier could be dead (Cloudflare 429/NXDOMAIN).

#### External Access — token-free MCP
The streamable-HTTP MCP endpoint normally requires `Authorization: Bearer <token>`. With `external-access` installed the URL alone is enough, which is what hosted connectors need. The endpoint still binds loopback and keeps the Host allow-list, rejects browser requests that carry an `Origin` header, applies a global rate limit, and the live view keeps its own sign-in; SAFE approvals are unchanged.
```bash
mcp-browser-agent addon install external-access
mcp-browser-agent serve --transport streamable-http --mcp-port 8766
# -> http://127.0.0.1:8766/mcp (no token); add --tunnel for a public URL
```
**Treat the URL as a password.** Anyone who learns a token-free public MCP URL can drive the browser. Stop the tunnel when done, and do not combine token-free access with FULL CONTROL.

#### Full Control — runtime mode switch
The add-on enables the **SAFE → FULL CONTROL** switch in the authenticated live view/API. The switch still requires typing `ENABLE FULL CONTROL` and choosing a scope. Uninstalling `full-control` immediately returns the server to SAFE. Starting with `--trusted` is the separate CLI opt-in and does not require the add-on. FULL CONTROL removes per-action prompts but keeps the URL/SSRF guards, audit log, STOP switch, authentication and sandbox; there is no agent tool that can change modes.

#### Public tunnel — one-click HTTPS URL (Cloudflare or localhost.run)
The tunnel is always derived from the **current** configured port. Cloudflare quick tunnels add the local Host header
both servers require: `cloudflared tunnel --url http://127.0.0.1:<port> --http-host-header localhost:<port> --no-autoupdate`.
With `tunnel_provider: auto` (default) Cloudflare is tried first; if it returns 429, exits before printing a URL, or
keeps assigning an NXDOMAIN hostname, the manager retries and then falls back to an SSH reverse tunnel via
`localhost.run` (`ssh -R 80:127.0.0.1:<port> nokey@localhost.run`). Force one with
`--tunnel-provider cloudflared` or `--tunnel-provider localhost.run`.
```bash
mcp-browser-agent addon install cloudflare-tunnel
mcp-browser-agent serve --transport streamable-http --mcp-port 8766 --tunnel   # MCP only
mcp-browser-agent tunnel                                                       # standalone; app already running
mcp-browser-agent tunnel --live                                                # separate live-view tunnel
mcp-browser-agent tunnel --port 9124 --live --print-command                    # inspect the exact argv
```
The public MCP URL is `https://<random>.trycloudflare.com/mcp` (or `https://<random>.app.lhr.life/mcp` on the
fallback); it still uses the bearer token unless `external-access` is also installed. `--tunnel` implies `--transport streamable-http` and the `cloudflare-tunnel` add-on. With the default **two different ports** the MCP tunnel serves **only** `/mcp` (so `/` on that hostname is 404 by design). If you gave the live view and MCP the **same port** (see “One port for both services”), a single tunnel covers both: the MCP URL is `<tunnel>/mcp` and the live view is `<tunnel>/` (same for the live-view tunnel).

Publishing the authenticated live view is a separate, explicit opt-in (`--tunnel-live`, `tunnel --live`, or **Add-ons → Publish live view**). It starts a second tunnel to the live-view port. Sign-in, Host/Origin checks, rate limiting and CSP stay enforced; the tunnel's own Origin is accepted only while it runs. Prefer an SSH tunnel where possible. A TLS live-view bind is refused with a clear error; use SSH there.

If `cloudflared` is missing, the manager downloads the official unmodified binary into `<home>/bin` (Termux tries `pkg install cloudflared` first). Set `cloudflared_path` or `MBA_CLOUDFLARED` to use your own. Download and startup failures are shown in the CLI and the Add-ons panel. The URL is never exposed before public DNS + HTTPS verification succeeds; HTTP 530 and NXDOMAIN are treated as "not ready yet", not as success. Quick-tunnel and localhost.run hostnames are ephemeral (the SSH fallback rotates), and named tunnels/Cloudflare Access are not automated.

Add-on configuration:
```yaml
addons: [external-access, cloudflare-tunnel]
tunnel: true          # start the MCP tunnel with serve
tunnel_live: false    # also publish the live view (explicit opt-in)
cloudflared_path: null
tunnel_provider: auto   # auto | cloudflared | localhost.run
```
```bash
MBA_ADDONS=external-access,cloudflare-tunnel MBA_TUNNEL=1 mcp-browser-agent serve ...
```
See [docs/ADDONS.md](docs/ADDONS.md) and [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md).

## Updating
```bash
mcp-browser-agent update            # check, then ask before installing
mcp-browser-agent update --check    # report only (exit 2 = an update is available)
mcp-browser-agent update --yes      # install without asking
```
`update` compares the installed revision with the latest commit on `main`, not just the version number (which changes less often). If nothing is new it says so; an offline or rate-limited check fails cleanly and changes nothing. Installing re-runs the official installer from a freshly downloaded tarball, so `config.yaml`, the browser profile (cookies/clearance), `state.json` and add-ons survive; restart the agent afterwards.

On Termux the launcher can check and update before it starts:
```bash
mcp-browser-agent-termux --update
```
It asks first (a non-interactive run points you at `mcp-browser-agent update --yes`) and then re-execs the launcher, so a replaced script is never read from an old buffer. Set `MBA_REPO_SLUG` / `MBA_BRANCH` to track a fork and `MBA_GITHUB_TOKEN` to avoid the anonymous GitHub API limit.

## Permission modes
| | **SAFE** (default) | **FULL CONTROL** (`--trusted`, or live view → "Full Control…") |
|---|---|---|
| Ordinary navigate/click/type/scroll in approved domains | allowed | allowed, **no prompts** |
| Unknown domain | asks (once / always / deny) | allowed inside the scope you chose (`--trusted-scope "*.shop.com"`, default `*` = any *public* site) |
| high/critical tools (JS eval, uploads, cookie write/export, downloads, form submit…) | asks every time | runs |
| password / payment fields, login submits, sensitive-category sites | asks | runs |
| New optional tool | you must enable it | agent may request it and it is enabled; **plugins still need your hash approval** |
| Audit log, kill switch, authentication, SSRF/URL guards, executable-download blocking, sandbox profile | on | **still on** |
Enabling FULL CONTROL at runtime requires the `full-control` add-on plus typing `ENABLE FULL CONTROL` in the authenticated live view; a red banner is then shown permanently and a warning is printed/audited. Only you can switch modes — there is no agent tool for it, and page text cannot trigger it. Without the add-on, the server stays SAFE unless started with `--trusted`.

## Tools & plugins
Core: navigate, reload (hard), back/forward, stop, search (8 engines), snapshot, screenshot (region + scale), click/double/right, click_el (label/role), type_text, type_multiline, press_key, scroll, hover, wait_for, wait_until, get_text, tab list/new/switch/close, `check_verification`, `list_tools`, `request_tool_enable`, `get_status`. Built-in groups (all on by default; disable any): `automation interaction forms dom search_engines tabs_extra cookies storage downloads network emulation session media ocr productivity testing`.
```bash
mcp-browser-agent serve --enable-tools cookies,forms        # or config enabled_tools, or live view, or agent request (you approve)
mcp-browser-agent tools                                      # list with risk/scope
```
Every tool declares schema (from type hints), risk, permission scope and a security-review note, defaults to disabled (unless core), and writes an audit entry. **Add your own** by dropping a file into `<home>/plugins/` — it is quarantined until you approve its exact SHA-256, hot-reloaded when approved, and re-quarantined if edited. See [docs/PLUGINS.md](docs/PLUGINS.md) and [examples/plugins/hello_plugin.py](examples/plugins/hello_plugin.py).

## Security
Read [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md) (threat model, layers, limitations). Summary:
* **Risks**: the agent drives a real browser. Malicious pages may try prompt injection, drive-by downloads, redirects to internal services, or exploit browser bugs. No software can guarantee protection against browser zero-days.
* **Recommended**: keep SAFE mode; keep the live view on loopback (SSH tunnel for remote); run as a non-root user, ideally in a container/VM; keep Chromium updated; profiles persist cookies/logins by default on every platform, so treat that profile as a credential store — use `--ephemeral` for sensitive sessions and `--reset-profile` to clear it; never log the browser into accounts you can't afford to lose; set `MBA_PASSWORD` on shared machines; review `audit.jsonl` (`mcp-browser-agent audit verify`).
* **Safe-usage rules**: stay present with the live view open on unknown or sensitive sites; don't use FULL CONTROL on banking/e-mail/social accounts or hostile sites; treat everything the agent reads from pages as untrusted; only approve plugins you've read; never share the token URL.
* **Built-in**: sandboxed isolated profile · deny-by-default domain policy with every built-in tool on (disable any tool/group in the live view) · URL/SSRF/top-level-redirect/WebSocket guard · human approval for sensitive actions · uploads only from a sandbox dir · executables/scripts blocked on download · untrusted-content fencing · hash-chained audit log with secret redaction · token/password auth, Host+Origin checks, CSP, rate limiting, lockout · loopback bind, forced TLS elsewhere · kill switch · no shell tool.
* **Not covered**: DNS-rebinding races, sub-resource redirect hops (top-level navigations are re-validated), pattern-based JS guard, best-effort harm detection — see the limitations list.

## Testing & results
`pip install -e ".[dev]" && playwright install chromium && pytest` — **171 passed** in this audit (Termux/aarch64, Python 3.14, system Chromium):
* 47 unit/security: URL guard (26 blocked-URL cases incl. `2130706433`, `0x7f.1`, IPv4-mapped IPv6, metadata, credentials-in-URL, DNS-to-private, loopback opt-out), domain matching, sanitiser, audit redaction & tamper detection, download/magic-byte classification, upload sniffing (media/PDF/text/checked zip only, mismatched or active content rejected), sinkhole/tracker block grouping (top-level and LAN blocks stay visible), config precedence, CLI loopback flags, no-shell check.
* 25 browser end-to-end (real Chromium, local fixture site): SAFE approvals (domain, password, login submit, download), FULL CONTROL without prompts and scope enforcement, kill switch (incl. in-flight cancel), pause/takeover blocking, redirect → control-port blocked, executable & disguised-ELF downloads blocked, upload path escape blocked, human-file attach to a label/form/file input or a real CDP drag-and-drop zone, session save/restore masking & path containment, script guard, prompt-injection fencing, all built-in tools on and disable/re-enable flow, and screen recording (fixed clip + start/stop, element/region capture, custom fps/bitrate/scale, storyboard and `video_frames` range, validation).
* 12 live-view: unauthenticated/CSRF/bad-Host/bad-Origin rejection, cookie flags, CSP/no-CORS, rate limit, lockout, mode-switch phrase, approvals & plugin approval via API, human uploads (auth, type/size/quota limits, traversal flattening, image preview, human-only delete), WebSocket auth + frames/cursor/click events, shared input, human touch holding new agent actions until release, and a **real-browser UI test** (fragment login, watch, shared click/typing, STOP, Full Control modal). The dynamic Origin of the opt-in live tunnel is covered too.
* 16 add-ons/tunnel: add-on gating and typed phrases, token-free MCP over real HTTP, tunnel argv for every port, live-tunnel port + Origin registration, fake-cloudflared URL parsing, and authenticated live-view tunnel API.
* 12 browser hardening/verification: stealth flags and fingerprint patches (webdriver/UA/WebGL/screen/chrome.runtime/permissions/Playwright globals), mouse down/up + drag, a human press-and-hold that approaches and drifts like a hand (never frozen, never released early, agent input blocked), search fallback after a human check, CAPTCHA hand-off (never solved, no forced takeover), redirect stability.
* 4 plugins: hash quarantine, tamper/unload, default-on built-in tools with explicit opt-out, plugin opt-in.
* 2 touch/mobile: tap, drag, long press, touch-to-mouse and keyboard focus through the real WebSocket/UI path.
* 5 installer/launcher: Termux add-on/tunnel flag hand-off, public MCP/live-view URL display, stale `DevToolsActivePort` handling, a launcher wrapper that still runs when the source tree loses its executable bit, and `--update` re-exec.
* 9 self-update: revision comparison, `--check`/`--yes`, interactive decline, `.mba-rev` stamping, and clean failure on network/installer errors.
* 4 MCP protocol: real stdio client and bearer-authenticated streamable-HTTP client.
* 8 automation: `act` batching through the full pipeline (including URL-guard refusal), `verify` PASS/FAIL and recorded assertions, macro export with secret masking, failed steps not recorded, password values never used as locators, and `extract_table` markdown/CSV/JSON.
Not run by hand in this audit: macOS, Windows, headed mode and real-world sites (tests use local fixtures, not the internet); automated tests use a fake `cloudflared` rather than Cloudflare. This audit additionally verified a **real** public quick tunnel for both the token-free MCP endpoint and the opt-in authenticated live view; see [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md). `python scripts/make_screenshots.py` regenerates the screenshots.

## Credits / Acknowledgements
| Project | License | Copyright / source | Use |
|---|---|---|---|
| MCP Python SDK (`mcp`) | MIT | © Anthropic, PBC — github.com/modelcontextprotocol/python-sdk | MCP server/protocol |
| Playwright for Python | Apache-2.0 | © Microsoft Corporation — github.com/microsoft/playwright-python | browser automation, CDP screencast |
| Chromium | BSD-3-Clause (+ components) | © The Chromium Authors | browser (downloaded by Playwright) |
| Starlette / Uvicorn | BSD-3-Clause | © Encode OSS Ltd. | live-view web server |
| websockets | BSD-3-Clause | © Aymeric Augustin et al. | WebSocket support |
| PyYAML | MIT | © Kirill Simonov | config |
| cryptography | Apache-2.0 / BSD-3-Clause | © PyCA | self-signed TLS |
| Pillow, pytesseract (optional) | HPND, Apache-2.0 | © contributors | media/OCR extras |
| FFmpeg (optional, system binary) | LGPL/GPL (build-dependent) | © the FFmpeg developers | MP4/WebM screen-recording encoding |
Design ideas only (no code copied) from [microsoft/playwright-mcp](https://github.com/microsoft/playwright-mcp) (Apache-2.0), [browser-use](https://github.com/browser-use/browser-use) (MIT), [puppeteer-extra-plugin-stealth](https://github.com/berstend/puppeteer-extra/tree/master/packages/puppeteer-extra-plugin-stealth) (MIT) and [Xetera/ghost-cursor](https://github.com/Xetera/ghost-cursor) (MIT, © Xetera) for human-like pointer paths. `act`, `verify`, macro/codegen export and `extract_table` are independent re-implementations of ideas from [adityasasidhar/browsercontrol](https://github.com/adityasasidhar/browsercontrol) (MIT, © 2026 Aditya Sasidhar). Full list: [NOTICE](NOTICE). This project: MIT, see [LICENSE](LICENSE).
