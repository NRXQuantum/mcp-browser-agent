# Termux / Android (supported)

This page covers the **native Termux** setup. One installer prepares
Python, Chromium and every Python dependency; one launcher starts the
headless Chromium **and** the agent together and ties their lifetimes.

Verified on Android 7.1.2 / armv7 (1 GB RAM + swap) and on Android 10+
arm64. Supported ABIs:
`aarch64` (arm64-v8a), `armv7l`/`arm` (armeabi-v7a), `x86_64`, `i686`.
You need roughly **1.5 GB of free storage** (1 GB minimum); Chromium is
the large part. Android 10+ with arm64 and 2 GB+ RAM is the comfortable target.

## One-command install

Inside Termux, paste one line:

```bash
curl -fsSL https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.sh | bash
```

It downloads the latest source, installs Python/Chromium/prebuilt wheels,
sets up the environment and starts Chromium + the agent. Re-running it is
safe. Add `--no-run` to install only:

```bash
curl -fsSL https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.sh | bash -s -- --no-run
```

To start with the public MCP tunnel (and optionally the authenticated live
view) in that same command:

```bash
curl -fsSL https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.sh | \
  bash -s -- --addons cloudflare-tunnel --tunnel
# also publish the live view through a second opt-in tunnel:
curl -fsSL https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.sh | \
  bash -s -- --addons cloudflare-tunnel --tunnel --tunnel-live
```

On Termux the installer forwards these flags to `mcp-browser-agent-termux`;
the launcher prints the **Public MCP URL** and, when running, the **Public Live
View** URL only after the hostname resolves and the public HTTPS edge answers.
The default `auto` provider retries Cloudflare rate limits/bad hostnames and
falls back to `localhost.run` over SSH (`pkg install openssh`).

If you already have a copy of this repository, use the local installer
instead (no download):

```bash
cd /path/to/mcp-browser-agent
bash scripts/termux-install.sh
```

A standalone copy of `termux-install.sh` can also be pointed at a source:

```bash
bash termux-install.sh --source /storage/emulated/0/AI3/mcp-browser-agent
```

What it does:

1. `pkg update`, adds `x11-repo` (Chromium) and `tur-repo` (prebuilt
   Python wheels).
2. Installs `python`, `nodejs`, `git`, `curl`, `clang`, `make`,
   `chromium`, `python-cryptography`, `python-greenlet`,
   `python-rpds-py` when the mirror provides them. Packages use
   `--no-install-recommends`; Playwright for Python comes from pip (the
   Termux `playwright` package would pull Firefox + FFmpeg).
3. Copies the source to `~/mcp-browser-agent` (unless `--dir` is given),
   creates a venv **with system site packages** so the prebuilt Termux
   wheels are reused (no multi-hour Rust builds on the phone).
4. Installs `pydantic-core` from a prebuilt Android wheel
   (`Eutalix/android-pydantic-core`, covers arm64-v8a / armeabi-v7a /
   x86 / x86_64) and pins the matching `pydantic`. If no wheel matches,
   it falls back to a Rust source build.
5. Adds the Playwright environment to `~/.bashrc`, creates
   `$PREFIX/bin/mcp-browser-agent-termux` (a small wrapper, so it still runs
   even if the source file loses its executable bit), and keeps an existing
   `config.yaml` untouched.
6. Verifies every import and prints the next command.

Options: `--source PATH`, `--dir PATH`, `--no-browser`, `--yes`.
Re-running the installer is safe and upgrades the environment.

> **Why not `python -m playwright install chromium`?** Playwright publishes
> no Android browser build. This project uses the Termux `chromium`
> package instead; Playwright speaks CDP to it, so the whole Playwright API
> still works (snapshots, clicks, screencast, downloads, …).

## One command = browser + agent

```bash
mcp-browser-agent-termux
```

That single command:

1. starts a headless Chromium with remote debugging on a random loopback
   port (a persistent profile under `$MBA_HOME/chromium-profile`; add
   `--fresh-profile` for a throw-away profile). A `DevToolsActivePort` left by
   an earlier run is discarded, and the launcher only continues once Chromium's
   `/json/version` endpoint answers, so a killed run cannot hand the agent a
   dead port. SwiftShader **WebGL is enabled** and the agent adopts that
   profile's context (`--use-existing-context`), so cookies and
   HUMAN/Cloudflare clearance survive restarts;
2. starts `mcp-browser-agent serve` against it over CDP;
3. prints the authenticated live-view URL (and opens it in the Android
   browser when run from an interactive terminal), plus the public MCP URL
   and/or public live-view URL when a tunnel is running;
4. **stops both together** — Ctrl+C, closing the terminal, the agent
   exiting, or Chromium dying all tear down the other side.

Default transport is **streamable-http**; the live view uses `127.0.0.1:8765`
and the MCP endpoint `127.0.0.1:8766` unless `config.yaml`/flags say otherwise
(bearer token = the token in the live-view URL), because there is no MCP client
on stdin in a plain terminal. Setting **both ports to the same value** in
`config.yaml` (or `--port N --mcp-port N`) makes one listener serve the live
view at `/` and MCP at `/mcp`. Use `--transport stdio` when an MCP client
launches the command.

Handy options (everything else is passed to `serve`):

```bash
mcp-browser-agent-termux --open                 # open live view
mcp-browser-agent-termux --no-open              # never open it
mcp-browser-agent-termux --update               # check/update first, then start
mcp-browser-agent-termux --tunnel               # public MCP quick tunnel
mcp-browser-agent-termux --tunnel --tunnel-live # public MCP + authenticated live view
mcp-browser-agent-termux --fresh-profile        # clean throw-away Chromium profile (alias for --ephemeral)
mcp-browser-agent-termux --ephemeral            # same: load no saved cookies, discard this run's
mcp-browser-agent-termux --reset-profile        # delete the saved profile, then start clean
mcp-browser-agent-termux --trusted              # FULL CONTROL (opt-in)
mcp-browser-agent-termux --port 8765 --mcp-port 8766
mcp-browser-agent-termux --port 8766 --mcp-port 8766   # one shared listener (live view + /mcp)
mcp-browser-agent-termux --no-browser --cdp-url http://127.0.0.1:9222
mcp-browser-agent-termux --no-browser --cdp-url http://127.0.0.1:9222 --use-existing-context  # reuse its profile/cookies
mcp-browser-agent-termux --transport stdio
mcp-browser-agent-termux --no-localhost         # block loopback dev servers again
mcp-browser-agent-termux --tor                  # route Chromium through Tor SOCKS5 127.0.0.1:9050
mcp-browser-agent-termux --tor --tor-port 9150  # Tor Browser's SOCKS port
```

**Tor (`--tor`).** Start Tor/Orbot first. Then use one of these exact forms:
```bash
mcp-browser-agent-termux --tor                              # Termux launcher, Tor on default port 9050
mcp-browser-agent-termux --tor --tor-port 9150               # Tor Browser / Orbot port
mcp-browser-agent-termux --tor --transport streamable-http --mcp-port 8766 --trusted
mcp-browser-agent serve --tor                              # when serve launches its own Chromium
mcp-browser-agent serve --tor --tor-port 9150
```
`--tor-port N` also implies `--tor`. In `config.yaml`, set `tor: true` and optionally
`tor_port: 9150`; the launcher reads those keys too (CLI flags override them).
The agent refuses to start if no SOCKS5 proxy answers at `127.0.0.1:<port>` (fail closed — it
never falls back to a direct connection). Chromium is launched with the Tor proxy,
`<-loopback>` (so even localhost requests go through the proxy), QUIC disabled, DNS prefetch
disabled and WebRTC limited to non-proxied-UDP-off. In Tor mode the URL guard does not call the
local resolver, so visited host names are resolved by Tor rather than your ISP's DNS.
`get_status` reports `tor: true` and `tor_proxy`. The general `proxy:` setting still works for
non-Tor proxies; setting both `proxy` and `tor` is rejected. `--tor` cannot configure an already
running external `--cdp-url` browser with `serve` (the Termux launcher starts its own Chromium and
passes the flags). Tor is slower, so heavy pages may report `partial`/`empty`; raise
`ready_timeout_ms`/`nav_timeout_ms` if needed. Only browser traffic is routed; `update`/tunnel
helper requests and the live-view/MCP listeners are not.

**Device-wide Tor VPN (`--tor-vpn`).** If a Tor VPN app already sends the whole phone through
Tor (VPN mode; e.g. Orbot), start the agent with `--tor-vpn` instead of `--tor`:
```bash
mcp-browser-agent-termux --tor-vpn
```
The launcher starts Chromium normally (no proxy flags), so `.onion` links open in the browser.
Before each navigation the agent verifies that a `.onion` hostname resolves; if the VPN is off it
refuses with an error instead of connecting directly. `tor_vpn: true` in `config.yaml` and
`MBA_TOR_VPN=1` work as well. Do not combine `--tor` and `--tor-vpn`.

Termux always drives its system Chromium. Every built-in tool is enabled by
default; disable any tool or group in the live view. `--enable-tools` remains
available for the old opt-in allow-list (`tools_default_on: false`).

Environment knobs for the launcher:

| Variable | Default | Meaning |
|---|---|---|
| `MBA_CHROMIUM_BIN` | auto-detect | Chromium executable |
| `MBA_CHROME_PROFILE` | `$MBA_HOME/chromium-profile` | persistent Chrome profile directory |
| `MBA_CHROMIUM_NO_SANDBOX` | `1` | set `0` to keep Chromium's sandbox |
| `MBA_HOME` | `~/.local/share/mcp-browser-agent` | data/audit/downloads |

The launcher also copies the Android timezone (`persist.sys.timezone`)
and locale (`persist.sys.locale`) into `--timezone`/`--locale` unless you
pass those flags yourself. Keeping the browser's clock/language aligned
with the phone avoids an easy fingerprint mismatch.

**Search engines.** Google often answers automated searches from a
mobile/carrier IP with its `/sorry` "unusual traffic" page, even when the
browser fingerprint is clean. The agent never solves that challenge; the
live view shows a small badge, the agent pauses, and you can solve it in the
shared view. With `search_fallback` on (default) it retries the same query on
DuckDuckGo and tells you. DuckDuckGo, Brave and Bing work normally from the
same network.
Use `--no-search-fallback` to disable the retry, or
`--search-fallback-engine brave` to pick a different fallback.

If you prefer the agent to launch Chromium itself (Playwright-managed),
the core also auto-detects the Termux `chromium-browser`/`chromium`
binary when neither `cdp_url` nor `browser_path` is set, adds
`--disable-dev-shm-usage`, and passes `--no-sandbox` by default
(`MBA_CHROMIUM_NO_SANDBOX=0` keeps the sandbox):

```bash
export PLAYWRIGHT_NODEJS_PATH="$PREFIX/bin/node"
mcp-browser-agent serve --browser-path "$(command -v chromium-browser)"
```

## Remote MCP / live view

Keep the loopback bind and use the built-in tunnel add-on, which derives the
port and Host header automatically:

```bash
mcp-browser-agent-termux --tunnel
# prints e.g.  Public MCP URL: https://<random>.trycloudflare.com/mcp
# or the fallback: https://<random>.app.lhr.life/mcp (rotates periodically)
```

Send `Authorization: Bearer <token>` on `/mcp`. The token is the one in the
printed live-view URL. To publish the authenticated live view through a second,
explicitly opt-in tunnel:

```bash
mcp-browser-agent-termux --tunnel --tunnel-live
# prints both  Public MCP URL: ...  and  Public Live View: ...
```

The public live view still requires the live-view token/password sign-in and
accepts only its own Origin while the tunnel runs. If both ports are the same,
that URL also serves `/mcp`; token-free MCP (`external-access`) plus
`--tunnel-live` is refused unless you pass `--allow-open-shared-mcp`. Never
expose the live-view port publicly without TLS (binding to a non-loopback host
forces a self-signed certificate; add `--allowed-host` for the proxy hostname).

## Autostart with Termux:Boot (optional)

```bash
mkdir -p ~/.termux/boot
cat > ~/.termux/boot/start-mcp-browser-agent <<'EOF'
#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
exec mcp-browser-agent-termux --no-open
EOF
chmod +x ~/.termux/boot/start-mcp-browser-agent
```

## Troubleshooting

* **Chromium exits immediately / "No usable sandbox"** — the launcher
  already passes `--no-sandbox` on Android. If you disabled it with
  `MBA_CHROMIUM_NO_SANDBOX=0`, re-enable it. Check
  `~/.local/share/mcp-browser-agent/chromium.log`.
* **No public tunnel URL** — make sure the tunnel add-on is installed
  (`mcp-browser-agent addon install cloudflare-tunnel`) and start with
  `--tunnel` (or `--tunnel --tunnel-live`). The launcher forwards the
  installer's `--addons`/`--tunnel` flags; if cloudflared is missing it is
  installed automatically. The URL appears only after public DNS/HTTPS
  verification. Cloudflare 429/NXDOMAIN is retried, then `localhost.run` is
  tried (install `openssh`); force one with `--tunnel-provider`. Startup errors
  are printed with the last cloudflared/SSH cause.
* **Chromium dies with `SIGSYS` / syscall 434 on Android 10** — the installer
  builds `scripts/pidfd_shim.c` into
  `$PREFIX/lib/mcp-browser-agent/libpidfdshim.so`; the launcher preloads it only
  into Chromium (override with `MBA_PIDFD_SHIM`, disable with
  `MBA_PIDFD_SHIM=0`). If the build failed, install `clang` and re-run the
  installer.
* **Google shows "unusual traffic" / a reCAPTCHA** — this is Google's
  decision about the IP/behaviour, not a missing `navigator.webdriver`
  patch. Solve it yourself in the live view (the agent hands over control)
  or let `search_fallback` use DuckDuckGo/Brave/Bing. The agent never
  solves or bypasses a CAPTCHA. A persistent profile (the default) helps
  because cookies/consent survive restarts.
* **Fiverr / HUMAN ("It needs a human touch", "Press & Hold") keeps retrying** —
  this is PerimeterX/HUMAN's challenge, not an ordinary login loop. The old
  launcher passed `--disable-gpu --disable-software-rasterizer`, which left
  WebGL **null**; HUMAN uses WebGL, so the challenge could fail to render or
  reject every hold. The launcher now enables SwiftShader WebGL and keeps
  the persistent profile context. The agent also found a second cause: its
  safe top-level re-fetch (used to validate redirect hops) sends no
  `Sec-Fetch-Mode/Dest/Site` and its 403 response sets PX's `_pxhd` cookie.
  On a 4xx PX/Cloudflare page the agent now drops the cookies that response
  set and retries once as a real navigation; Fiverr then loaded normally in
  the probe. Other headless tells are also patched: the reported screen is a
  normal 1920x1080 instead of 800x600, `chrome.runtime` exists,
  `Notification.permission` starts at `default`, WebGL survives
  `failIfMajorPerformanceCaveat`, and leaked Playwright globals are removed.
  Press and hold the button until it fills; the touch is sent immediately
  while a check is showing and the live view shows a hold timer. HUMAN
  usually needs **8-10 seconds** — do not let go early. The agent adds a
  short approach path and a little irregular drift so the hold is not a
  frozen/robotic pointer. If Android interrupts the long press, the button
  stays down: tap **Release** (or wait for the 30 s safety release) instead
  of pressing again. If HUMAN still loops, it has
  classified the browser/network as automation or a bad IP:
  the reliable fix is a human-attended browser (the same persistent profile,
  or `--cdp-url` + `--use-existing-context`), not more stealth patches.
  HUMAN also counts repeated solves; if you have retried many times, try
  `--fresh-profile` once to start from a clean cookie jar. The project never
  solves or bypasses the challenge.
* **Activity shows `blocked ... address 0.0.0.0` or `tracker/ad requests`** — a DNS/VPN
  ad-blocker on the device is answering those ad/analytics hosts with `0.0.0.0`/`::`.
  The SSRF guard refuses non-public addresses, so the requests are blocked (harmless).
  Subresources are now grouped into one "N tracker/ad requests" line instead of flooding
  the feed; the audit log still records every request. `navigate` now waits for visible
  content after DOMContentLoaded (`ready_timeout_ms`, default 10000) and reports
  `state: complete`, `partial` or `empty`; it also caps the initial request at that
  budget plus 2 s, so a server that never answers returns in about 12 s rather than
  hanging. Raise `nav_timeout_ms` for a genuinely slow page (5000-180000, default
  30000), or `ready_timeout_ms` if the first paint is late.
* **`connect_over_cdp ... ECONNREFUSED 127.0.0.1:<port>` right after
  "Chromium ready"** — an older launcher reused the `DevToolsActivePort`
  left by a killed run. The current launcher deletes that file and waits for
  Chromium's `/json/version` endpoint before starting the agent. Update the
  install (`bash ~/mcp-browser-agent/scripts/termux-install.sh` or re-run the
  installer); if a stale profile still misbehaves, start once with
  `--fresh-profile`.
* **Recording is slow or `record_video` says ffmpeg is missing** — screen
  capture on a phone runs at roughly 6-9 fps. For MP4/WebM install the
  encoder once with `pkg install ffmpeg`; without it the tools fall back to
  GIF (`pip install Pillow`) or a JPEG frame folder. Keep clips short
  (5-15 s), lower `fps` (3-5) and use `scale_width=640` when encoding feels
  slow. Recording has no audio and is capped at 120 s / 300 frames.
* **Playwright cannot find `node`** — `pkg install nodejs`, then re-run
  the installer; `PLAYWRIGHT_NODEJS_PATH` is set in `~/.bashrc`.
* **`pydantic_core` import error after `pkg upgrade python`** — the
  prebuilt wheel tracks one Python minor version. Re-run
  `bash scripts/termux-install.sh`; it fetches the wheel for the new
  Python and pins the matching pydantic. The installer never compiles
  pydantic-core unless no wheel exists, and it refuses the ~1.2 GB Rust
  build when storage is short.
* **Out of memory on old phones** — Chromium is heavy. Close other apps,
  add swap/zram (a 512 MB swap file was enough for a 1 GB armv7 phone),
  use a 64-bit device, or run the agent on a PC/VPS and point it at a
  remote Chromium with `--no-browser --cdp-url`.
* **armv7 has no Chromium in the main repo** — the installer adds
  `x11-repo` first; `chromium` is published there for armv7.
* **`/storage` source is not executable** — that is expected. The
  installer copies the tree to `~/mcp-browser-agent`; the venv always
  lives in Termux home.

## Uninstall

```bash
rm -f "$PREFIX/bin/mcp-browser-agent-termux"
rm -rf ~/mcp-browser-agent          # or your --dir
rm -rf ~/.local/share/mcp-browser-agent
```

`pkg uninstall chromium python-rpds-py` is optional; other apps may use
those packages.
