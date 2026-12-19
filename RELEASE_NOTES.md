# v0.4.6

Fix `.onion` sites failing with `ERR_BLOCKED_BY_CLIENT` in both Tor modes.

- Chromium 158's HTTPS-First Balanced Mode upgrades `http://<name>.onion` to HTTPS. Onion
  services are plain HTTP over Tor, so the upgrade fails and Chromium reports
  `ERR_BLOCKED_BY_CLIENT`. Both `--tor` and `--tor-vpn` (including the Termux launcher's
  Chromium) now disable that feature, so `.onion` links load.

# v0.4.5

Tor VPN mode (`--tor-vpn`) for setups where a device-wide Tor VPN already routes the whole
phone through Tor (no browser proxy flag needed).

- `--tor-vpn` / `tor_vpn: true` / `MBA_TOR_VPN=1`: Chromium is started **without** any proxy
  flag, so `.onion` hostnames resolve through the VPN's Tor DNS and open normally.
- Fail closed: before every top-level navigation the agent looks up a `.onion` hostname
  through the system resolver; if it does not resolve, navigation is refused with a clear
  error and nothing goes out directly. Startup performs the same check.
- The URL guard skips local DNS in this mode, and the SOCKS/QUIC/WebRTC flags are not added
  (the VPN handles transport). `--tor` and `--tor-vpn` cannot be combined; `proxy:` is still
  rejected in both modes.
- `get_status` reports `tor: true`, `tor_proxy: null`, `tor_vpn: true` and `tor_vpn_ok`.
- The Termux launcher accepts `--tor-vpn` (and reads `tor_vpn: true` from `config.yaml`);
  it starts Chromium normally and the agent performs the Tor check.
- Docs: README "Use Tor", `docs/TERMUX.md` and `config.example.yaml`.

# v0.4.4

Reliable public MCP URLs, a Tor leak fix, and Android 10 Chromium stability.

- Public tunnels (`--tunnel`, live view, Add-ons panel) now expose a URL only after the hostname resolves via DoH
  and the public HTTPS edge answers for it. NXDOMAIN, HTTP 530, early exits and Cloudflare 429 are retried with a new
  quick tunnel; the final error keeps the last real cloudflared/SSH cause.
- New `tunnel_provider` (`auto` default; `cloudflared`; `localhost.run`) and `--tunnel-provider` (on `serve` and the
  standalone `tunnel` command). `auto` falls back to an SSH reverse tunnel via `localhost.run` when Cloudflare is
  rate-limited or assigns a non-resolving hostname. Cloudflared still forwards
  `--http-host-header localhost:<port>`; the fallback preserves the public Host, which is accepted only while that
  verified tunnel is running.
- The streamable-HTTP MCP endpoint now answers with plain JSON instead of an SSE stream. Cloudflare Quick Tunnels do
  not buffer SSE, and every MCP HTTP client accepts JSON responses.
- Fixed `421 Invalid Host header` from the MCP transport for SSH tunnels: our own BearerGuard/web Guard now enforce
  the Host allow-list (loopback, `--allowed-host`, and the current verified tunnel hostname), and FastMCP's static
  DNS-rebinding check is disabled so it cannot reject a legitimate verified tunnel.
- **Tor leak fixed:** top-level navigations in Tor/proxy mode no longer use `route.fetch()` (Playwright's request
  stack, which does not inherit a Chromium command-line proxy when attached over CDP). They stay as native Chromium
  navigations, so `--tor` traffic (including the Termux launcher + CDP path) really goes through SOCKS5.
- Fixed the Termux launcher placing `about:blank` before `--proxy-server`/`--user-agent`: Chromium ignores switches
  after the first positional URL, so Tor proxy flags and the UA override were silently ineffective.
- Android 10 seccomp fix: `scripts/pidfd_shim.c` answers `ENOSYS` for `pidfd_open` (arm64 syscall 434) so newer
  Chromium no longer dies with `SIGSYS`. The installer builds it into `$PREFIX/lib/mcp-browser-agent/`, the launcher
  preloads it only into Chromium, and `MBA_PIDFD_SHIM=0` disables it. The launcher also stops the agent with `SIGINT`
  first (graceful tunnel/browser shutdown) and prints the last Chromium log lines on an unexpected exit.
- Verified end-to-end on Termux/Android: combined preset (`--ephemeral --tor --trusted --addon external-access
  --tunnel`) over a real public URL, MCP `initialize`/`list_tools`/`get_status`, and `navigate` reporting
  `"IsTor": true`.

# v0.4.3

`--tor` routes the browser through Tor, with the existing `proxy:` setting untouched.

- `--tor` uses `socks5://127.0.0.1:9050`; `--tor-port 9150` picks another port (e.g. Tor Browser/Orbot).
  It is also available as `tor:` / `tor_port:` in config and `MBA_TOR` / `MBA_TOR_PORT`.
- Fail closed: if no SOCKS5 proxy answers at the port, startup stops with a clear error instead of
  connecting directly. `proxy:` and `tor` together are rejected; `--tor` with an external `--cdp-url`
  browser is refused unless the Termux launcher applied the Tor flags to that Chromium.
- Chromium runs with `<-loopback>` (localhost is proxied too), QUIC disabled, DNS prefetch disabled,
  and WebRTC restricted to no non-proxied UDP. In Tor mode the URL guard skips local DNS resolution so
  hostnames are resolved by Tor; literal private/metadata IPs and internal host names stay blocked.
- `get_status` reports `tor` and `tor_proxy`; startup writes a `tor` audit event. Only browser traffic
  is routed (not update/tunnel helper requests or the live-view/MCP listeners).
- The Termux launcher accepts `--tor`/`--tor-port`, reads `tor:`/`tor_port:` from its `config.yaml` and
  `MBA_TOR`/`MBA_TOR_PORT`, and passes the same proxy/leak flags to the Chromium it starts. README and
  TERMUX docs now give copy-paste command examples for the launcher, `serve` and config.yaml.

# v0.4.2

`navigate` now reports what the page actually shows, instead of returning an empty shell while a
client-rendered page is still loading.

- After DOMContentLoaded, `navigate` waits for visible text or an interactive element, then briefly
  for the document's `load` event. It stops as soon as content exists, so fast pages are unaffected.
- The result says `state: complete`, `state: partial` or `state: empty`, with the title, element
  count and a short text preview. A partial/empty result explicitly says not to send another
  `navigate`; use `wait_until(idle_ms=...)` or `snapshot` for the rest.
- `ready_timeout_ms` (default 10000, clamped 1000-60000) bounds that wait. It also caps the
  initial page request (plus a 2 s margin), so a server that accepts the connection but never
  responds returns in about 12 s instead of waiting the full `nav_timeout_ms`. A page that never
  renders returns `empty` with what is visible; `nav_timeout_ms` remains the hard limit for the
  other page operations.
- `snapshot` retries a completely blank document twice (300 ms then 600 ms) and labels the result
  `complete`/`partial`/`empty`, so the model does not re-navigate just to get the same blank page.
- The per-tab ref generation and the URL/redirect guards are unchanged; content is only returned
  after `verify_page` has re-checked the final URL. An audit `page_ready` event records the state,
  wait time, text length and element count.

# v0.4.1

`.zip` attachments can now be uploaded and attached (for example in Gmail), without loosening
the upload sandbox.

- The live view's Files tab and `upload_file` accept `.zip` in addition to images, video, audio,
  PDF and text.
- A zip is inspected before it is stored, never extracted: every entry must be a plain file or
  folder with a safe relative path. Entries with executables/scripts (`BLOCKED_EXT`), macros,
  HTML/SVG or nested archives, symlinks, absolute/drive/`..` paths or encryption are refused, as
  are archives over 2,000 entries / 200 MB uncompressed or with a decompression bomb ratio.
- Clean zips report `kind: "archive"` in the Files panel and `list_uploads`; blocked ones say why
  (HTTP 415 / a tool error), so the agent can explain and never silently attaches something else.
- Gmail/Google still block archives containing executable files on their side; that is their
  policy and the agent does not bypass it — the local check just makes the failure clear early.

# v0.4.0

Login/cookie persistence is now the default on **every** platform.

- A normal `serve` run uses the profile `<home>/profiles/default`; cookies, consent and logins
  survive restarts. Before this, the default was a throw-away Playwright profile that was deleted
  when the agent stopped.
- `--ephemeral` (env `MBA_EPHEMERAL=1`, config `ephemeral: true`) opts out for one run: no saved
  cookies are loaded and this run's cookies are discarded on exit. It wins over a configured
  `profile`.
- `--reset-profile` deletes the resolved profile (cookies/logins) before starting; use it when a
  saved session is stale or you want a clean login.
- `--profile NAME` still starts a separate persistent profile; names are sanitised, so they cannot
  escape `<home>/profiles`.
- `get_status` reports the active `profile` and whether the run is `ephemeral`.
- The startup banner prints the profile path, and every launch writes a `profile` audit event.
- The Termux launcher's `--fresh-profile` now also passes `--ephemeral`; `--ephemeral` and
  `--reset-profile` are accepted there too.
- Security posture change: that directory is a credential store the agent can read. Use
  `--ephemeral` for sensitive sessions, `--reset-profile` to clear it, and keep the device locked.

# v0.3.2

Token-efficient snapshots (ideas from adityasasidhar/browsercontrol, MIT; no code copied).

- `snapshot` gained `mode`: `auto` (default), `full`, `compact`, `diff`. `full` is the
  previous output, byte for byte.
- `compact` lists at most 40 elements as `[ref] tag/type | name` and keeps 800 characters of
  page text instead of 6,000, with an explicit truncation hint.
- `diff` keeps the page title and a one-line count, then lists only refs added or removed since
  the last snapshot of the same document; new elements are capped at 40 and removed ones at 10,
  with an "and N more" line.
- The diff baseline is per tab and resets on a navigation, URL change or new tab, so the first
  snapshot of a page is always a listing, never a guessed diff.
- On a real page the full snapshot was about 3,600 tokens, a compact one about 700, and a diff
  about 150–300. Pass `mode="full"` for the old output.

# v0.3.1

Reliability fixes for real-site actions, based on a real audit log. The
**171-test** suite passes in the audit environment (Android/Termux aarch64,
Python 3.14, system Chromium).

## Why actions were failing
- Text waits used `get_by_text(...)`, so labels that live in `aria-label`,
  `placeholder` or `title` (Facebook's composer, icon buttons) never matched.
- A selector/text could match a hidden pre-rendered duplicate first, so
  `scroll_into_view_if_needed` timed out even though a visible copy existed.
- A snapshot `ref` was used after navigation; refs are page-specific and the
  page number can be reused, so the action failed (or could target the wrong
  element).
- A navigation during `snapshot`/`wait_until` raised
  "Execution context was destroyed".
- Heavy pages (Fiverr, Facebook) hit the 30s `domcontentloaded` deadline even
  though the page had already opened.
- A transient mobile DNS failure was treated as a hard block; `0.0.0.0`
  DNS-sinkhole answers looked like an SSRF error.
- `record_video` failed on odd-width regions because x264 rejects odd frame
  dimensions.
- Missing upload filenames did not tell the agent which files are allowed.

## Fixes
- `wait_for`/`wait_until` now match visible `innerText` **and**
  `aria-label`/`placeholder`/`title`/`alt`/non-password `value`, in the main
  document and child frames.
- `click`/`type_text`/`type_multiline` choose the first **visible** selector
  match, and `click_locator` reports a clear hidden-element error instead of
  waiting out the scroll timeout.
- `click_el` falls back to `aria-label`/`placeholder`/`title` and non-exact
  names, and a failed match lists nearby visible labels (fenced as untrusted).
- Refs are tracked per tab; a ref from before a navigation is only revived
  when it has a unique strong identity (`id` or `href`), otherwise the tool
  asks for a fresh snapshot. A navigation in another tab no longer stales the
  current tab.
- `snapshot` retries once after an execution-context/navigation race;
  `wait_until` retries its idle check.
- `navigate`/`reload`/`go_back`/`go_forward` return partial success when the
  URL already changed and the page is still loading, instead of a false error.
- `screenshot` retries once after a compositor timeout.
- DNS resolution retries once after a transient resolver failure; sinkhole
  answers (`0.0.0.0`, `::`) get an explicit, still-blocked message.
- Video encoding always rounds frames to even dimensions.
- Upload/download file errors list the allowed filenames and the sandbox path.

Tests: 7 new reliability tests (text/attribute waits, visible-match click,
strong-identity stale refs, DNS retry/sinkhole, odd-size video, upload hint).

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
