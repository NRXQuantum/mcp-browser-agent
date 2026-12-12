# v0.3.0

Adds hybrid automation helpers while keeping every existing security control. The
**163-test** suite passes in the audit environment (Android/Termux aarch64, Python
3.14, system Chromium).

## New tools (group `automation`, 6 tools)
- `act` — run up to 25 allow-listed steps in one call. Every step is dispatched
  through `Runtime.call`, so it keeps its own URL guard, SAFE approval, audit entry,
  rate-limit slot, pause/take-over handling and kill-switch check. Nested `act`, JS
  evaluation, downloads, uploads, cookies and policy changes are rejected.
- `verify` — PASS/FAIL checks for visible text, URL, title or selector count; a failed
  check does not raise. Passing checks become `expect()` lines in exported tests.
- `macro_status` / `macro_export` / `macro_clear` — record only successful calls, turn
  snapshot refs into stable locators at record time, mask secrets (they become
  `REPLAY_SECRET_n` env vars), redact navigation URLs, and export a Playwright script
  or pytest test. `save_as` writes a new 0600 file under `<data_dir>/macros/`.
- `extract_table` — extract the Nth HTML or ARIA table as markdown, CSV or JSON;
  output is fenced as untrusted page content.

## Implementation
- `src/mcp_browser_agent/recorder.py` — new recorder + code generator.
- `src/mcp_browser_agent/tools/automation.py` — new tools.
- `src/mcp_browser_agent/runtime.py` — three small hooks; only successful calls are
  recorded.
- `tests/test_automation.py` — 8 tests, including URL-guard refusal inside `act`,
  failed-step exclusion, secret/URL redaction, password values never used as locators,
  and table formats.
- Docs: `docs/AUTOMATION.md`, regenerated `docs/TOOLS.md` (136 tools, 16 groups),
  README/NOTICE credits.

Credits: ideas adapted from
[adityasasidhar/browsercontrol](https://github.com/adityasasidhar/browsercontrol)
(MIT, © 2026 Aditya Sasidhar). No code was copied; the implementation was written for
this project's security model.

# v0.2.0

Adds separate, human-only add-ons while keeping the security model and all
previous functionality. **127 tests pass** in the audit environment
(Android/Termux aarch64, Python 3.14, system Chromium).

## Add-ons (never reachable by the agent)
- `external-access` — token-free MCP endpoint for clients that cannot send an
  `Authorization` header. Host allow-list, no-browser-Origin rule, rate limiting
  and the authenticated live view remain enforced.
- `full-control` — enables the SAFE → FULL CONTROL switch in the live view/API
  (still requires the typed phrase). Removing it drops back to SAFE at once.
- `cloudflare-tunnel` — one-click public HTTPS quick tunnel. The command is
  derived from the configured port and includes the required
  `--http-host-header localhost:<port>`. The MCP endpoint is published by
  default; the authenticated live view is a separate explicit opt-in
  (`--tunnel-live` / `tunnel --live`) and keeps its sign-in, Host/Origin checks
  and rate limiting.

Install/list from the CLI (`mcp-browser-agent addon ...`), the authenticated live
view (typed confirmation phrase), or declaratively (`addons:` / `MBA_ADDONS`).
State is stored in `state.json`; all installs, tunnel starts and stops are audited.

## Browser hardening, mobile and verification
- Mobile live view: touch/click, drag, long press, mouse down/up, touch-to-mouse
  and automatic keyboard focus over the real WebSocket path.
- Stealth compatibility flags, redirect-hop stability, explicit mouse
  hold/release and `release_all_inputs`. The fingerprint patches also align
  `Function.prototype.toString` and the SwiftShader WebGL renderer with a normal
  Chrome. Client hints are left untouched so JS `navigator.userAgentData` matches
  the real HTTP `Sec-CH-UA` header (forcing "Google Chrome" there was a tell).
- Search resilience: `search` and challenged search-URL navigation retry the
  same query on `search_fallback_engine` (DuckDuckGo by default) instead of
  getting stuck on Google's `/sorry` page.
- The Termux launcher keeps a persistent Chromium profile and adopts the
  Android locale/timezone; `--fresh-profile` restores an ephemeral profile.
- The Termux launcher no longer trusts a `DevToolsActivePort` left by a killed
  run. It deletes that file and waits until Chromium's `/json/version` answers
  before starting the agent, so a stale port can no longer cause an immediate
  `connect_over_cdp ... ECONNREFUSED` at startup.
- Self-update: `mcp-browser-agent update` (`--check`, `--yes`) compares the
  installed commit with the latest `main`, asks before changing anything, and
  re-runs the installer from a freshly downloaded tarball so the executing
  script is never overwritten. `config.yaml`, the browser profile, state and
  add-ons survive. `mcp-browser-agent-termux --update` does this before starting
  and re-execs the launcher afterwards. The installer records the source
  revision in `.mba-rev` for the comparison.
- CAPTCHA/human-verification detection hands off to the human; it never solves
  or bypasses a challenge.
- The safe top-level re-fetch used for redirect validation is a HUMAN/PerimeterX
  tell (no `Sec-Fetch-Mode/Dest/Site`). If it gets a 4xx PX/Cloudflare page, the
  agent drops the cookies that response set and retries once as a real Chromium
  navigation; Fiverr's "It needs a human touch" hard block is gone in the probe.
- New tools documented in `docs/TOOLS.md`.

## Docs, installers and compatibility
- `docs/ADDONS.md`, `docs/COMPATIBILITY.md`; README/TOOLS/PLUGINS updated to
  describe what is actually implemented and tested.
- Installer flags `--addons` and `--tunnel` (`-Addons`, `-Tunnel` on Windows);
  `--tunnel-live` / `-TunnelLive` also publishes the authenticated live view.
  On Termux these flags are forwarded to the combined launcher, which prints
  the public MCP and live-view URLs when the tunnels come up.
- Real public quick-tunnel verification for the token-free MCP endpoint and the
  opt-in authenticated live view (see `docs/COMPATIBILITY.md`).

# v0.1.0

First release. Security-first MCP browser server: 111 tools (22 core, 89 opt-in),
SAFE vs FULL CONTROL modes, authenticated live view with pause / stop / take
over, hash-approved hot-reload plugins, hash-chained audit log,
SSRF/redirect/scheme guards, sandboxed downloads.

## Install

One command on Termux, Linux and macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.ps1 | iex
```

The installers are idempotent, keep an existing `config.yaml`, and start the
agent at the end. Add `--no-run` / `-NoRun` to install only.

## Platform status

- Linux: tested (Python 3.12, Chromium via Playwright 1.65, MCP SDK 1.30).
- Termux/Android: verified on armv7 (Android 7.1.2, 1 GB RAM + swap) and
  arm64; native Chromium, prebuilt Android wheels, combined Chromium + agent
  launcher.
- macOS/Windows: same code, covered by the CI matrix and the one-command
  installers; not manually run by the author.

See README "Security" and `docs/SECURITY_MODEL.md` for limitations.
