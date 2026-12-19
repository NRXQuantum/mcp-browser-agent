#!/data/data/com.termux/files/usr/bin/bash
# mcp-browser-agent — combined Termux launcher.
#
# One command starts BOTH the headless Chromium and the agent, and ties their
# lifetimes together: stop the launcher (Ctrl+C), the agent, or Chromium and
# the other one is stopped too.
#
#   mcp-browser-agent-termux                 # live view + MCP over HTTP
#   mcp-browser-agent-termux --open          # also open the live view
#   mcp-browser-agent-termux --transport stdio
#   mcp-browser-agent-termux --no-browser --cdp-url http://127.0.0.1:9222
#
# Everything that is not a launcher option is passed to `mcp-browser-agent serve`.
set -uo pipefail

C_RESET='\033[0m'; C_BLUE='\033[1;34m'; C_GREEN='\033[1;32m'
C_YELLOW='\033[1;33m'; C_RED='\033[1;31m'
log()  { printf "${C_BLUE}[*]${C_RESET} %s\n" "$*" >&2; }
ok()   { printf "${C_GREEN}[ok]${C_RESET} %s\n" "$*" >&2; }
warn() { printf "${C_YELLOW}[!]${C_RESET} %s\n" "$*" >&2; }
die()  { printf "${C_RED}[x]${C_RESET} %s\n" "$*" >&2; exit 1; }

usage() {
  cat >&2 <<'EOF'
Combined Termux launcher for mcp-browser-agent

  mcp-browser-agent-termux [launcher options] [serve options]

Launcher options:
  --open            open the live view in the Android browser
  --no-open         never open it (default when stdout is not a terminal)
  --update          check for a new version and ask before installing it
  --no-browser      do not start Chromium (requires --cdp-url)
  --cdp-url URL     use an already-running Chromium (skips launching one)
  --fresh-profile   start Chromium with a clean throw-away profile
  --ephemeral       same as --fresh-profile (also disables the agent's persistent profile)
  --reset-profile   delete the saved Chromium profile, then start a clean persistent one
  -h, --help        show this help

Everything else is passed to `mcp-browser-agent serve`, e.g.:
  --port 8765  --mcp-port 8766  --transport streamable-http|stdio
  --port 8766  --mcp-port 8766    (same value = live view + /mcp on ONE port)
  --tunnel  --tunnel-live
  --trusted  --allowed-domain example.com  --enable-tools cookies,forms
  --tor  --tor-port 9150   Tor SOCKS5 (default 9050); applies Chromium proxy/leak flags too
  --tor-vpn                device-wide Tor VPN mode; no Chromium proxy flags (.onion works)

Ports also come from config.yaml; the launcher no longer overrides them,
so `port` and `mcp_port` can be set (or made equal) there.

Default transport is streamable-http (single terminal, no MCP client needed
on stdin). Use --transport stdio when an MCP client launches this command.
EOF
}

SELF=$(readlink -f "$0" 2>/dev/null || printf '%s' "$0")
SCRIPT_DIR=$(cd "$(dirname "$SELF")" && pwd)
REPO_DIR=$(cd "$SCRIPT_DIR/.." && pwd)
AGENT="$REPO_DIR/.venv/bin/mcp-browser-agent"
[ -x "$AGENT" ] || die "Agent not installed. Run: bash $REPO_DIR/scripts/termux-install.sh"

export PLAYWRIGHT_NODEJS_PATH="${PLAYWRIGHT_NODEJS_PATH:-$(command -v node 2>/dev/null || true)}"
[ -n "$PLAYWRIGHT_NODEJS_PATH" ] || die "node not found. Run: pkg install nodejs"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-0}"
export MBA_HOME="${MBA_HOME:-$HOME/.local/share/mcp-browser-agent}"
mkdir -p "$MBA_HOME" 2>/dev/null || true
AGENT_LOG="$MBA_HOME/agent.log"
CHROME_LOG="$MBA_HOME/chromium.log"
: > "$AGENT_LOG"

# ---------------------------------------------------------------- arguments
ARGS=()
OPEN_LIVE=auto
START_BROWSER=1
FRESH_PROFILE=0
RESET_PROFILE=0
UPDATE=0
TOR=0
TOR_VPN=0
TOR_PORT=9050
TOR_PORT_SET=0
EXTERNAL_CDP=""
while [ $# -gt 0 ]; do
  case "$1" in
    --open)        OPEN_LIVE=1; shift ;;
    --no-open)     OPEN_LIVE=0; shift ;;
    --update)      UPDATE=1; shift ;;
    --no-browser)  START_BROWSER=0; shift ;;
    --fresh-profile) FRESH_PROFILE=1; ARGS+=(--ephemeral); shift ;;
    --ephemeral)   FRESH_PROFILE=1; ARGS+=(--ephemeral); shift ;;
    --reset-profile) RESET_PROFILE=1; shift ;;
    --cdp-url)     [ $# -ge 2 ] || die "--cdp-url needs a URL"
                   EXTERNAL_CDP="$2"; START_BROWSER=0; ARGS+=("--cdp-url" "$2"); shift 2 ;;
    --cdp-url=*)   EXTERNAL_CDP="${1#*=}"; START_BROWSER=0; ARGS+=("$1"); shift ;;
    --browser-path)   [ $# -ge 2 ] || die "--browser-path needs a path"
                      START_BROWSER=0; ARGS+=("--browser-path" "$2"); shift 2 ;;
    --browser-path=*) START_BROWSER=0; ARGS+=("$1"); shift ;;
    --tor)          TOR=1; ARGS+=(--tor); shift ;;
    --tor-port)     [ $# -ge 2 ] || die "--tor-port needs a port"
                    TOR=1; TOR_PORT="$2"; TOR_PORT_SET=1; ARGS+=(--tor-port "$2"); shift 2 ;;
    --tor-port=*)   TOR=1; TOR_PORT="${1#*=}"; TOR_PORT_SET=1; ARGS+=("$1"); shift ;;
    --tor-vpn)      TOR_VPN=1; ARGS+=(--tor-vpn); shift ;;
    -h|--help)     usage; exit 0 ;;
    *)             ARGS+=("$1"); shift ;;
  esac
done

# ---------------------------------------------------------------- self-update
# Deliberately placed before the defaults and before Chromium starts: `update`
# may replace this very script and the package. Re-exec the (possibly new)
# launcher afterwards so bash never keeps reading an overwritten file.
if [ "$UPDATE" = 1 ]; then
  log "Checking for updates ..."
  "$AGENT" update
  RC=$?
  case "$RC" in
    0) ;;
    2) die "an update is available; install it with: mcp-browser-agent update --yes" ;;
    *) die "update failed (exit $RC); not starting" ;;
  esac
  RESTART=()
  [ "$FRESH_PROFILE" = 1 ] && RESTART+=(--ephemeral)
  [ "$RESET_PROFILE" = 1 ] && RESTART+=(--reset-profile)
  case "$OPEN_LIVE" in 1) RESTART+=(--open) ;; 0) RESTART+=(--no-open) ;; esac
  exec bash "$SELF" "${RESTART[@]+"${RESTART[@]}"}" "${ARGS[@]+"${ARGS[@]}"}"
fi

has_arg() {
  local needle="$1"; shift
  local a
  for a in "${ARGS[@]+"${ARGS[@]}"}"; do
    [ "$a" = "$needle" ] && return 0
    case "$a" in "$needle"=*) return 0 ;; esac
  done
  return 1
}

get_arg() {
  local needle="$1"; shift
  local i
  for ((i = 0; i < ${#ARGS[@]}; i++)); do
    [ "${ARGS[$i]}" = "$needle" ] && { printf '%s' "${ARGS[$((i + 1))]:-}"; return 0; }
    case "${ARGS[$i]}" in "$needle"=*) printf '%s' "${ARGS[$i]#*=}"; return 0 ;; esac
  done
  return 1
}

# Defaults (all overridable by the caller). Do NOT pass --port / --mcp-port here: the Python defaults are the same,
# and explicit flags would override config.yaml (including the "both ports identical = one shared listener" setup).
if ! has_arg --transport; then
  ARGS+=(--transport streamable-http)
fi
CONFIG_FILE=""
if ! has_arg --config && [ -f "$REPO_DIR/config.yaml" ]; then
  CONFIG_FILE="$REPO_DIR/config.yaml"
  ARGS+=(--config "$CONFIG_FILE")
fi
# The launcher starts Chromium itself, so it must apply Tor flags when config.yaml (or env) enables Tor.
ENV_TOR_DISABLED=0
if [ "$TOR" = 0 ]; then
  case "${MBA_TOR:-}" in
    1|true|TRUE|yes|YES|on|ON) TOR=1 ;;
    0|false|FALSE|no|NO|off|OFF) ENV_TOR_DISABLED=1 ;;
  esac
fi
if [ "$TOR" = 0 ] && [ "$ENV_TOR_DISABLED" = 0 ] && [ -n "$CONFIG_FILE" ] && grep -Eq '^[[:space:]]*tor[[:space:]]*:[[:space:]]*(true|True|TRUE|yes|Yes|YES|on|On|ON|1)[[:space:]]*(#.*)?$' "$CONFIG_FILE"; then
  TOR=1
fi
if [ "$TOR_VPN" = 0 ]; then
  case "${MBA_TOR_VPN:-}" in
    1|true|TRUE|yes|YES|on|ON) TOR_VPN=1 ;;
  esac
fi
if [ "$TOR_VPN" = 0 ] && [ -n "$CONFIG_FILE" ] && grep -Eq '^[[:space:]]*tor_vpn[[:space:]]*:[[:space:]]*(true|True|TRUE|yes|Yes|YES|on|On|ON|1)[[:space:]]*(#.*)?$' "$CONFIG_FILE"; then
  TOR_VPN=1
fi
if [ "$TOR" = 1 ] && [ "$TOR_VPN" = 1 ]; then
  die "--tor and --tor-vpn cannot be combined (use one)"
fi
if [ "$TOR" = 1 ] && [ "$TOR_PORT_SET" = 0 ]; then
  if [ -n "${MBA_TOR_PORT:-}" ]; then
    TOR_PORT="$MBA_TOR_PORT"
  elif [ -n "$CONFIG_FILE" ]; then
    p=$(awk -F: '/^[[:space:]]*tor_port[[:space:]]*:/ {gsub(/[^0-9]/, "", $2); print $2; exit}' "$CONFIG_FILE")
    [ -n "$p" ] && TOR_PORT="$p"
  fi
fi

# Match the browser's locale/timezone to the Android device when not overridden.
# A UTC/en-US browser on a Dhaka mobile connection is an easy inconsistency to flag.
if command -v getprop >/dev/null 2>&1; then
  if ! has_arg --timezone; then
    ANDROID_TZ=$(getprop persist.sys.timezone 2>/dev/null | tr -d '\r')
    [ -n "$ANDROID_TZ" ] && ARGS+=(--timezone "$ANDROID_TZ")
  fi
  if ! has_arg --locale; then
    ANDROID_LOCALE=$(getprop persist.sys.locale 2>/dev/null | tr -d '\r')
    [ -n "$ANDROID_LOCALE" ] && ARGS+=(--locale "$ANDROID_LOCALE")
  fi
fi

if [ "$START_BROWSER" = 0 ] && [ -z "$EXTERNAL_CDP" ] && ! has_arg --browser-path; then
  die "--no-browser requires --cdp-url URL (or pass --browser-path)"
fi
# With an external Chromium the launcher has no profile of its own to delete; let the agent reset its own.
[ "$START_BROWSER" = 0 ] && [ "$RESET_PROFILE" = 1 ] && ARGS+=(--reset-profile)

# ---------------------------------------------------------------- lifecycle
AGENT_PID=""; CHROME_PID=""; URL_PID=""; PROFILE=""; CLEAN_PROFILE=0
cleanup() {
  trap - EXIT INT TERM
  [ -n "$URL_PID" ] && kill "$URL_PID" 2>/dev/null
  if [ -n "$AGENT_PID" ] && kill -0 "$AGENT_PID" 2>/dev/null; then
    # SIGINT lets asyncio run the agent's shutdown path (stop tunnel/browser,
    # write server_stopped) instead of dying abruptly on SIGTERM.
    kill -INT "$AGENT_PID" 2>/dev/null || kill -TERM "$AGENT_PID" 2>/dev/null
    for _ in $(seq 1 40); do kill -0 "$AGENT_PID" 2>/dev/null || break; sleep 0.25; done
    kill -KILL "$AGENT_PID" 2>/dev/null
  fi
  [ -n "$AGENT_PID" ] && wait "$AGENT_PID" 2>/dev/null
  if [ -n "$CHROME_PID" ] && kill -0 "$CHROME_PID" 2>/dev/null; then
    kill -TERM "$CHROME_PID" 2>/dev/null
    for _ in $(seq 1 20); do kill -0 "$CHROME_PID" 2>/dev/null || break; sleep 0.25; done
    kill -KILL "$CHROME_PID" 2>/dev/null
  fi
  [ -n "$CHROME_PID" ] && wait "$CHROME_PID" 2>/dev/null
  [ "$CLEAN_PROFILE" = 1 ] && [ -n "$PROFILE" ] && rm -rf "$PROFILE" 2>/dev/null
  command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock 2>/dev/null
}
trap cleanup EXIT INT TERM
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock 2>/dev/null

# ---------------------------------------------------------------- Chromium
if [ "$START_BROWSER" = 1 ]; then
  CHROME_BIN="${MBA_CHROMIUM_BIN:-}"
  if [ -z "$CHROME_BIN" ]; then
    CHROME_BIN=$(command -v chromium-browser 2>/dev/null || command -v chromium 2>/dev/null || true)
  fi
  [ -n "$CHROME_BIN" ] || die "Chromium not found. Run: pkg install x11-repo && pkg update && pkg install chromium"

  if [ -n "${MBA_CHROME_PROFILE:-}" ]; then
    PROFILE="$MBA_CHROME_PROFILE"
  elif [ "$FRESH_PROFILE" = 1 ]; then
    PROFILE="$MBA_HOME/chromium-profile-$$"
    CLEAN_PROFILE=1
  else
    PROFILE="$MBA_HOME/chromium-profile"
  fi
  # --reset-profile: throw away the saved cookies/logins, then start persistent again.
  if [ "$RESET_PROFILE" = 1 ] && [ -d "$PROFILE" ]; then
    if command -v pgrep >/dev/null 2>&1 && pgrep -f -- "user-data-dir=$PROFILE" >/dev/null 2>&1; then
      die "profile is in use by another Chromium: $PROFILE (stop it first)"
    fi
    log "Resetting profile: $PROFILE"
    rm -rf "$PROFILE" || die "cannot remove profile: $PROFILE"
  fi
  # A persistent profile keeps cookies/consent/reCAPTCHA clearance across runs (a fresh
  # profile every launch is itself a bot signal). Only clear stale locks when no Chromium
  # is actually using the profile.
  if [ "$FRESH_PROFILE" = 0 ] && [ -d "$PROFILE" ]; then
    if command -v pgrep >/dev/null 2>&1 && pgrep -f -- "user-data-dir=$PROFILE" >/dev/null 2>&1; then
      die "profile is already in use by another Chromium: $PROFILE (use --fresh-profile)"
    fi
    rm -f "$PROFILE/SingletonLock" "$PROFILE/SingletonSocket" "$PROFILE/SingletonCookie" 2>/dev/null
  fi
  # Never trust a DevToolsActivePort left behind by an earlier run. Chromium writes it
  # once it is listening; if an old file is still there, a naive wait loop returns
  # instantly with the *old* port and the agent gets ECONNREFUSED while Chromium is
  # still starting on a different one. Delete it first and probe the endpoint below.
  rm -f "$PROFILE/DevToolsActivePort" 2>/dev/null
  mkdir -p "$PROFILE" || die "cannot create Chrome profile: $PROFILE"
  log "Profile: $PROFILE$([ "$CLEAN_PROFILE" = 1 ] && printf ' (fresh)')"

  CHROME_FLAGS=(
    --headless
    # Keep WebGL alive: PX/HUMAN and other bot checks use it, and a missing WebGL context is a
    # strong automation signal. Do NOT pass --disable-gpu/--disable-software-rasterizer here.
    --enable-unsafe-swiftshader
    --force-color-profile=srgb
    --disable-dev-shm-usage
    --no-first-run
    --no-default-browser-check
    --remote-debugging-port=0
    --remote-debugging-address=127.0.0.1
    --window-size=1280,800
    --disable-blink-features=AutomationControlled
    --user-data-dir="$PROFILE"
  )
  # The process UA must not say HeadlessChrome. Derive it from the actual binary and let the
  # agent adopt this context (--use-existing-context) so cookies/clearance persist in PROFILE.
  CHROME_VER=$("$CHROME_BIN" --version 2>/dev/null | awk '{print $2}' | cut -d. -f1)
  if [ -n "$CHROME_VER" ]; then
    CHROME_FLAGS+=(--user-agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${CHROME_VER}.0.0.0 Safari/537.36")
  fi
  # Android's bionic/seccomp layer makes the Chromium sandbox unreliable on
  # many devices. The agent still runs inside the Android app sandbox.
  if [ "${MBA_CHROMIUM_NO_SANDBOX:-1}" != "0" ]; then
    CHROME_FLAGS=(--no-sandbox "${CHROME_FLAGS[@]}")
  fi
  if [ "$TOR" = 1 ]; then
    case "$TOR_PORT" in ''|*[!0-9]*) die "--tor-port needs a numeric port" ;; esac
    log "Tor: routing Chromium through socks5://127.0.0.1:$TOR_PORT (fail-closed)"
    CHROME_FLAGS+=(
      --proxy-server="socks5://127.0.0.1:$TOR_PORT"
      --proxy-bypass-list='<-loopback>'
      --disable-quic
      --dns-prefetch-disable
      --force-webrtc-ip-handling-policy=disable_non_proxied_udp
    )
    export MBA_TOR_CDP=1
  fi
  if [ "$TOR_VPN" = 1 ]; then
    # Device-wide VPN (e.g. Orbot VPN mode): no Chromium proxy flags, so .onion names resolve
    # through the VPN's Tor DNS. The agent probes the VPN before every navigation (fail-closed).
    log "Tor VPN: device-wide mode (no Chromium proxy flags); the agent verifies Tor before each navigation"
  fi
  if [ "$TOR" = 1 ] || [ "$TOR_VPN" = 1 ]; then
    # Chromium 158's HTTPS-First Balanced Mode upgrades http://<name>.onion to HTTPS.
    # Onion services are plain-HTTP (Tor encrypts the hop), so the upgrade fails and Chromium
    # reports ERR_BLOCKED_BY_CLIENT. Keep .onion navigations on HTTP in both Tor modes.
    CHROME_FLAGS+=(--disable-features=HttpsFirstBalancedMode)
  fi
  # Keep the initial URL LAST: Chromium stops treating later words as switches after
  # a positional URL, which previously made --proxy-server/--user-agent ineffective.
  CHROME_FLAGS+=(about:blank)

  # A file is not enough: it can exist a moment before the HTTP endpoint answers,
  # and connect_over_cdp() first fetches /json/version. Require a real response.
  cdp_ready() {
    local port="$1" out=""
    [ -n "$port" ] || return 1
    if command -v curl >/dev/null 2>&1; then
      out=$(curl -fsS --max-time 2 "http://127.0.0.1:$port/json/version" 2>/dev/null) || return 1
    else
      out=$("$REPO_DIR/.venv/bin/python" - "$port" 2>/dev/null <<'PY'
import json, sys, urllib.request
try:
    with urllib.request.urlopen("http://127.0.0.1:%s/json/version" % sys.argv[1], timeout=2) as r:
        print(json.dumps(json.load(r)))
except Exception:
    raise SystemExit(1)
PY
      ) || return 1
    fi
    case "$out" in *webSocketDebuggerUrl*) return 0 ;; esac
    return 1
  }

  # Android 10's seccomp policy traps pidfd_open (arm64 syscall 434) with
  # SIGSYS, killing Chromium when it starts helper processes. Load our small
  # shim only into Chromium's environment so pidfd_open returns ENOSYS and
  # Chromium falls back to its older process tracking. The .so must live in
  # an Android-accessible path (not a proot /tmp or /storage path).
  SHIM="${MBA_PIDFD_SHIM:-}"
  [ "$SHIM" = "0" ] && SHIM=""
  if [ -n "$SHIM" ] && [ ! -f "$SHIM" ]; then
    warn "MBA_PIDFD_SHIM not found: $SHIM"
    SHIM=""
  fi
  AUTO_SHIM=0
  if [ -z "$SHIM" ] && [ "${MBA_PIDFD_SHIM:-}" != "0" ]; then
    case "${PREFIX:-}" in *com.termux*) AUTO_SHIM=1 ;; esac
    [ "$(uname -o 2>/dev/null)" = "Android" ] && AUTO_SHIM=1
  fi
  if [ "$AUTO_SHIM" = 1 ]; then
    for candidate in "${PREFIX:-/data/data/com.termux/files/usr}/lib/mcp-browser-agent/libpidfdshim.so" "$MBA_HOME/libpidfdshim.so"; do
      if [ -f "$candidate" ]; then SHIM="$candidate"; break; fi
    done
  fi
  if [ "$AUTO_SHIM" = 1 ] && [ -z "$SHIM" ] && [ -f "$REPO_DIR/scripts/pidfd_shim.c" ]; then
    SHIM_CC=$(command -v cc 2>/dev/null || command -v clang 2>/dev/null || true)
    if [ -n "$SHIM_CC" ]; then
      mkdir -p "$MBA_HOME" 2>/dev/null || true
      if "$SHIM_CC" -shared -fPIC -O2 -o "$MBA_HOME/libpidfdshim.so.tmp" "$REPO_DIR/scripts/pidfd_shim.c" 2>/dev/null \
         && mv -f "$MBA_HOME/libpidfdshim.so.tmp" "$MBA_HOME/libpidfdshim.so"; then
        SHIM="$MBA_HOME/libpidfdshim.so"
        log "Built Chromium syscall shim: $SHIM"
      else
        rm -f "$MBA_HOME/libpidfdshim.so.tmp" 2>/dev/null || true
      fi
    fi
  fi
  [ -n "$SHIM" ] && log "Chromium syscall shim: $SHIM"

  log "Starting Chromium ..."
  if [ -n "$SHIM" ]; then
    LD_PRELOAD="$SHIM${LD_PRELOAD:+:$LD_PRELOAD}" "$CHROME_BIN" "${CHROME_FLAGS[@]}" >"$CHROME_LOG" 2>&1 &
  else
    "$CHROME_BIN" "${CHROME_FLAGS[@]}" >"$CHROME_LOG" 2>&1 &
  fi
  CHROME_PID=$!
  CDP_PORT=""
  for _ in $(seq 1 120); do
    if ! kill -0 "$CHROME_PID" 2>/dev/null; then
      tail -n 30 "$CHROME_LOG" >&2 2>/dev/null || true
      die "Chromium exited during startup (see $CHROME_LOG)"
    fi
    if [ -f "$PROFILE/DevToolsActivePort" ]; then
      CDP_PORT=$(head -n 1 "$PROFILE/DevToolsActivePort" 2>/dev/null | tr -d '\r')
      if cdp_ready "$CDP_PORT"; then
        break
      fi
      CDP_PORT=""
    fi
    sleep 0.5
  done
  if [ -z "$CDP_PORT" ]; then
    tail -n 30 "$CHROME_LOG" >&2 2>/dev/null || true
    die "Chromium did not accept DevTools connections (see $CHROME_LOG)"
  fi
  export MBA_CDP_URL="http://127.0.0.1:$CDP_PORT"
  # This Chromium is started with our own dedicated persistent profile (not the user's daily
  # browser), so adopt its default context instead of an empty one; that is what makes a solved
  # HUMAN/Cloudflare check and normal cookies survive to the next run.
  if ! has_arg --use-existing-context; then
    ARGS+=(--use-existing-context)
  fi
  ok "Chromium ready (CDP on 127.0.0.1:$CDP_PORT)"
else
  [ -n "$EXTERNAL_CDP" ] && export MBA_CDP_URL="$EXTERNAL_CDP"
  log "Using existing Chromium at ${MBA_CDP_URL:-<playwright-managed>}"
fi

# ---------------------------------------------------------------- agent
log "Starting the agent ..."
# <&0 is explicit: an asynchronous command would otherwise get /dev/null as
# stdin, which would break the MCP stdio transport.
"$AGENT" "${ARGS[@]}" <&0 2> >(tee -a "$AGENT_LOG" >&2) &
AGENT_PID=$!

if [ "$OPEN_LIVE" = auto ]; then
  if [ -t 1 ] && command -v termux-open-url >/dev/null 2>&1; then OPEN_LIVE=1; else OPEN_LIVE=0; fi
fi
(
  LIVE_URL=""; PUBLIC_MCP=""; PUBLIC_LIVE=""
  LOCAL_PRINTED=0; MCP_PRINTED=0; LIVE_PRINTED=0
  for _ in $(seq 1 180); do
    if [ "$LOCAL_PRINTED" = 0 ]; then
      LIVE_URL=$(grep -o 'http[^ ]*#token=[A-Za-z0-9_-]*' "$AGENT_LOG" 2>/dev/null | tail -n 1)
      if [ -n "$LIVE_URL" ]; then
        log "Live view: $LIVE_URL"
        MCP_URL=$(grep -o 'http://127\.0\.0\.1:[0-9][0-9]*/mcp' "$AGENT_LOG" 2>/dev/null | tail -n 1)
        [ -n "$MCP_URL" ] || MCP_URL="http://127.0.0.1:$(get_arg --mcp-port 2>/dev/null || echo 8766)/mcp"
        log "MCP endpoint: $MCP_URL  (Bearer token is in the live-view URL)"
        if [ "$OPEN_LIVE" = 1 ]; then
          termux-open-url "$LIVE_URL" >/dev/null 2>&1 || true
        fi
        LOCAL_PRINTED=1
      fi
    fi
    if [ "$MCP_PRINTED" = 0 ]; then
      PUBLIC_MCP=$(grep 'PUBLIC MCP URL:' "$AGENT_LOG" 2>/dev/null | grep -o 'https://[^ ]*' | tail -n 1)
      if [ -n "$PUBLIC_MCP" ]; then
        ok "Public MCP URL: $PUBLIC_MCP"
        MCP_PRINTED=1
      fi
    fi
    if [ "$LIVE_PRINTED" = 0 ]; then
      PUBLIC_LIVE=$(grep 'PUBLIC LIVE VIEW:' "$AGENT_LOG" 2>/dev/null | grep -o 'https://[^ ]*' | tail -n 1)
      if [ -n "$PUBLIC_LIVE" ]; then
        ok "Public Live View: $PUBLIC_LIVE"
        LIVE_PRINTED=1
      fi
    fi
    kill -0 "$AGENT_PID" 2>/dev/null || break
    sleep 1
  done
) &
URL_PID=$!

if [ -n "$CHROME_PID" ]; then
  # wait -n reaps the first child that exits (a plain kill -0 loop would
  # spin forever on the zombie). Then the trap stops the survivor.
  wait -n "$AGENT_PID" "$CHROME_PID" 2>/dev/null
  if kill -0 "$AGENT_PID" 2>/dev/null; then
    log "Chromium stopped unexpectedly; stopping the agent."
    if [ -f "$CHROME_LOG" ]; then
      warn "Last Chromium log lines ($CHROME_LOG):"
      tail -n 8 "$CHROME_LOG" >&2 2>/dev/null || true
    fi
  else
    log "Agent stopped; stopping Chromium."
  fi
else
  wait "$AGENT_PID" 2>/dev/null
fi
exit 0
