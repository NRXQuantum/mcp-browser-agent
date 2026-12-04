# mcp-browser-agent

A **security-first MCP server** that lets an AI agent drive a real (sandboxed) Chromium browser — search, navigate, click, type, fill forms, download, test — while you **watch live from a separate authenticated URL, pause or STOP it, and take over the mouse and keyboard at any moment**.

* 116 tools: **23 core** (always on) + **93 opt-in** in 16 groups (cookies, storage, downloads, forms, network, emulation, dom, media, OCR, testing, productivity, …). [Tool reference](docs/TOOLS.md)
* **SAFE mode (default)**: asks you before sensitive actions. **FULL CONTROL mode**: explicit opt-in, no per-action prompts, scoped, still audited and stoppable.
* **Separate add-ons** (human-only, never reachable by the agent): token-free MCP access for connectors that cannot send headers, a runtime FULL CONTROL switch, and a one-click Cloudflare tunnel with a correct Host header for the configured port. [Add-ons](docs/ADDONS.md)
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
`--no-run`, `--addons external-access,cloudflare-tunnel`, `--tunnel`; on Windows
`-Dir`, `-NoBrowser`, `-NoRun`, `-Addons`, `-Tunnel`.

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
| Linux | **Code path tested via Termux/Android; CI matrix configured but not re-run in this audit** |
| macOS / Windows | Same code, not run by hand in this audit; covered by the CI matrix in `.github/workflows/ci.yml`. Windows: use PowerShell; `chmod` hardening of files is best-effort |
| Termux (Android) | **Verified on-device** (aarch64, Python 3.14, native Chromium) — full 105-test suite plus a real Cloudflare tunnel; see [docs/TERMUX.md](docs/TERMUX.md) and [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) |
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
Precedence: defaults < config file < `MBA_*` env < CLI flags. MCP-over-HTTP port: `--mcp-port`.

### Connect your agent
**stdio** (Claude Desktop, Cursor, Claude Code, …):
```json
{ "mcpServers": { "browser": { "command": "/path/to/.venv/bin/mcp-browser-agent", "args": ["serve", "--port", "8765"] } } }
```
The live-view URL is printed on the server's **stderr** (stdout is reserved for MCP) — run it once in a terminal, or use a fixed `MBA_TOKEN`/`MBA_PASSWORD` in the client's `env` and open `http://127.0.0.1:8765`.
**Streamable HTTP**: `MBA_TOKEN=… mcp-browser-agent serve --transport streamable-http --mcp-port 8766` → `http://127.0.0.1:8766/mcp` with header `Authorization: Bearer <token>`.

### Watch, pause, stop, take over
In the live view you see the page, the agent's **pointer, click ripples, typed keys** (secrets masked), tabs, the action feed, and the mode badge. Buttons: **Pause/Resume**, **■ STOP** (kill switch: cancels the running action, denies pending approvals, blocks all further calls until re-armed), **Take over** (your mouse, wheel, keyboard and paste go straight into the sandboxed browser while the agent waits; keystrokes are never logged) and **Release**. The side panel has approvals, tools (enable/disable), domains, plugins (hash approval) and the audit log.

### Remote access (VPS)
Keep `127.0.0.1` and tunnel: `ssh -L 8765:127.0.0.1:8765 user@server`, then open `http://localhost:8765/#token=…`. Binding to another interface forces TLS with a generated self-signed certificate (or pass `--tls-cert/--tls-key`); you must also add `--allowed-host name:port` for the Host header. Plain HTTP on a non-loopback host needs `--insecure-http-remote` (don't).

### Add-ons: token-free MCP and one-click public URL
Add-ons are separate capability switches only **you** can install — the agent has no tool that can touch them.
```bash
mcp-browser-agent addon list
mcp-browser-agent addon install external-access        # token-free MCP (for clients that cannot send headers)
mcp-browser-agent addon install cloudflare-tunnel      # public HTTPS quick tunnel
mcp-browser-agent serve --transport streamable-http --mcp-port 8766 --tunnel
```
The tunnel command is built from the **current** port and adds the Host header the server requires:
`cloudflared tunnel --url http://127.0.0.1:<mcp_port> --http-host-header localhost:<mcp_port> --no-autoupdate`.
If `cloudflared` is missing it is downloaded from Cloudflare's official releases (or `pkg install cloudflared` on Termux);
failures are shown instead of being hidden.

The MCP tunnel publishes **only** `/mcp`; the live view is not served there. To publish the authenticated live view too,
use the separate, explicit opt-in `--tunnel-live` (or `mcp-browser-agent tunnel --live`, or the live-view Add-ons panel).
It still enforces sign-in, Host/Origin checks and rate limiting, and its public Origin is accepted only while it runs.
See [docs/ADDONS.md](docs/ADDONS.md) and [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md).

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
Core: navigate, reload (hard), back/forward, stop, search (8 engines), snapshot, screenshot, click/double/right, type_text, press_key, scroll, hover, wait_for, get_text, tab list/new/switch/close, `check_verification`, `list_tools`, `request_tool_enable`, `get_status`. Opt-in groups: `interaction forms dom search_engines tabs_extra cookies storage downloads network emulation session media ocr productivity testing`.
```bash
mcp-browser-agent serve --enable-tools cookies,forms        # or config enabled_tools, or live view, or agent request (you approve)
mcp-browser-agent tools                                      # list with risk/scope
```
Every tool declares schema (from type hints), risk, permission scope and a security-review note, defaults to disabled (unless core), and writes an audit entry. **Add your own** by dropping a file into `<home>/plugins/` — it is quarantined until you approve its exact SHA-256, hot-reloaded when approved, and re-quarantined if edited. See [docs/PLUGINS.md](docs/PLUGINS.md) and [examples/plugins/hello_plugin.py](examples/plugins/hello_plugin.py).

## Security
Read [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md) (threat model, layers, limitations). Summary:
* **Risks**: the agent drives a real browser. Malicious pages may try prompt injection, drive-by downloads, redirects to internal services, or exploit browser bugs. No software can guarantee protection against browser zero-days.
* **Recommended**: keep SAFE mode; keep the live view on loopback (SSH tunnel for remote); run as a non-root user, ideally in a container/VM; keep Chromium updated; use ephemeral profiles; never log the browser into accounts you can't afford to lose; set `MBA_PASSWORD` on shared machines; review `audit.jsonl` (`mcp-browser-agent audit verify`).
* **Safe-usage rules**: stay present with the live view open on unknown or sensitive sites; don't use FULL CONTROL on banking/e-mail/social accounts or hostile sites; treat everything the agent reads from pages as untrusted; only approve plugins you've read; never share the token URL.
* **Built-in**: sandboxed isolated profile · deny-by-default domain/tool policy · URL/SSRF/redirect/WebSocket guard · human approval for sensitive actions · uploads only from a sandbox dir · executables/scripts blocked on download · untrusted-content fencing · hash-chained audit log with secret redaction · token/password auth, Host+Origin checks, CSP, rate limiting, lockout · loopback bind, forced TLS elsewhere · kill switch · no shell tool.
* **Not covered**: DNS-rebinding races, streamed-media redirects, pattern-based JS guard, best-effort harm detection — see the limitations list.

## Testing & results
`pip install -e ".[dev]" && playwright install chromium && pytest` — **105 passed** in this audit (Termux/aarch64, Python 3.14, system Chromium):
* 47 unit/security: URL guard (26 blocked-URL cases incl. `2130706433`, `0x7f.1`, IPv4-mapped IPv6, metadata, credentials-in-URL, DNS-to-private), domain matching, sanitiser, audit redaction & tamper detection, download/magic-byte classification, config precedence, plugin hash quarantine/tamper/unload, no-shell check.
* 21 browser end-to-end (real Chromium, local fixture site): SAFE approvals (domain, password, login submit, download), FULL CONTROL without prompts and scope enforcement, kill switch (incl. in-flight cancel), pause/takeover blocking, redirect → control-port blocked, executable & disguised-ELF downloads blocked, upload path escape blocked, cookie masking/export perms, JS guard, prompt-injection fencing, ~35 optional tools exercised.
* 10 live-view: unauthenticated/CSRF/bad-Host/bad-Origin rejection, cookie flags, CSP/no-CORS, rate limit, lockout, mode-switch phrase, approvals & plugin approval via API, WebSocket auth + frames/cursor/click events, takeover input, and a **real-browser UI test** (fragment login, watch, take over typing, STOP, Full Control modal). The dynamic Origin of the opt-in live tunnel is covered too.
* 15 add-ons/tunnel: add-on gating and typed phrases, token-free MCP over real HTTP, tunnel argv for every port, live-tunnel port + Origin registration, fake-cloudflared URL parsing, and authenticated live-view tunnel API.
* 6 browser hardening/verification: stealth flags, mouse down/up + drag, CAPTCHA hand-off (never solved), redirect stability.
* 2 touch/mobile: tap, drag, long press, touch-to-mouse and keyboard focus through the real WebSocket/UI path.
* 4 MCP protocol: real stdio client and bearer-authenticated streamable-HTTP client.
Not tested automatically: macOS, Windows, headed mode, real-world sites (no internet use in tests), and Cloudflare itself (tests use a fake `cloudflared`). This audit additionally verified a **real** public quick tunnel for both the token-free MCP endpoint and the opt-in authenticated live view; see [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md). `python scripts/make_screenshots.py` regenerates the screenshots.

## Publish to GitHub
```bash
cd mcp-browser-agent
git init -b main && git add -A && git commit -m "Release v0.2.0"   # (already done in this checkout)
git remote add origin git@github.com:NRXQuantum/mcp-browser-agent.git
git push -u origin main
git tag -a v0.2.0 -m "v0.2.0" && git push origin v0.2.0
gh release create v0.2.0 --title "v0.2.0" --notes-file RELEASE_NOTES.md
# optional: python -m build && twine upload dist/*   (replace NRXQuantum in README/pyproject URLs first)
```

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
Design ideas only (no code copied) from [microsoft/playwright-mcp](https://github.com/microsoft/playwright-mcp) (Apache-2.0) and [browser-use](https://github.com/browser-use/browser-use) (MIT). Full list: [NOTICE](NOTICE). This project: MIT, see [LICENSE](LICENSE).
