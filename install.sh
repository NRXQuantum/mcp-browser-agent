#!/usr/bin/env bash
# mcp-browser-agent — one-command installer for Termux, Linux and macOS.
#
#   curl -fsSL https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.sh | bash
#
# Optional flags (pass after `bash -s --`):
#   --dir PATH        install directory (default: ~/mcp-browser-agent)
#   --no-browser      skip Chromium (agent can use --cdp-url)
#   --addons LIST     comma list of add-ons to enable: external-access,full-control,cloudflare-tunnel
#   --tunnel          start with the one-click Cloudflare tunnel (public MCP URL)
#   --tunnel-live     also publish the authenticated live view (separate opt-in tunnel)
#   --no-run          install only; do not start the agent at the end
#   --run             always start the agent at the end
#   --repo SLUG       GitHub repository (default: NRXQuantum/mcp-browser-agent)
#   --branch NAME     git branch (default: main)
#   --source PATH     install from a local checkout instead of downloading
#   -h, --help        show this help
#
# On Termux this hands off to scripts/termux-install.sh (system Chromium,
# prebuilt Python wheels, no Playwright browser download). On Linux/macOS it
# creates a venv and installs Playwright's Chromium.
set -uo pipefail

REPO="${MBA_REPO_SLUG:-NRXQuantum/mcp-browser-agent}"
BRANCH="${MBA_BRANCH:-main}"
DEST="${MBA_INSTALL_DIR:-$HOME/mcp-browser-agent}"
RUN_MODE=auto
WITH_BROWSER=1
ADDONS=""
TUNNEL=0
TUNNEL_LIVE=0
SRC_ARG=""
TMP_DIR=""

C_RESET='\033[0m'; C_BLUE='\033[1;34m'; C_GREEN='\033[1;32m'
C_YELLOW='\033[1;33m'; C_RED='\033[1;31m'
log()  { printf "${C_BLUE}[*]${C_RESET} %s\n" "$*" >&2; }
ok()   { printf "${C_GREEN}[ok]${C_RESET} %s\n" "$*" >&2; }
warn() { printf "${C_YELLOW}[!]${C_RESET} %s\n" "$*" >&2; }
die()  { printf "${C_RED}[x]${C_RESET} %s\n" "$*" >&2; exit 1; }

usage() {
  cat >&2 <<'EOF'
mcp-browser-agent — one-command installer (Termux / Linux / macOS)

  curl -fsSL https://raw.githubusercontent.com/NRXQuantum/mcp-browser-agent/main/install.sh | bash
  ... | bash -s -- --no-run          # install without starting the agent
  ... | bash -s -- --dir ~/mba       # custom install directory

Options:
  --dir PATH        install directory (default: ~/mcp-browser-agent)
  --no-browser      skip Chromium (agent can use --cdp-url)
  --addons LIST     comma list of add-ons to enable: external-access,full-control,cloudflare-tunnel
  --tunnel          start with the one-click Cloudflare tunnel (public MCP URL)
  --tunnel-live     also publish the authenticated live view (separate opt-in tunnel)
  --no-run          install only
  --run             always start after install
  --repo SLUG       GitHub repository (default: NRXQuantum/mcp-browser-agent)
  --branch NAME     git branch (default: main)
  --source PATH     install from a local checkout
  -h, --help        show this help

The terminal must be able to answer package-manager prompts. Everything is
public/open source; read this script before piping it into a shell.
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dir)          [ $# -ge 2 ] || die "--dir needs a path"; DEST="$2"; shift 2 ;;
    --dir=*)        DEST="${1#*=}"; shift ;;
    --repo)         [ $# -ge 2 ] || die "--repo needs a slug"; REPO="$2"; shift 2 ;;
    --repo=*)       REPO="${1#*=}"; shift ;;
    --branch)       [ $# -ge 2 ] || die "--branch needs a name"; BRANCH="$2"; shift 2 ;;
    --branch=*)     BRANCH="${1#*=}"; shift ;;
    --source)       [ $# -ge 2 ] || die "--source needs a path"; SRC_ARG="$2"; shift 2 ;;
    --source=*)     SRC_ARG="${1#*=}"; shift ;;
    --no-browser)   WITH_BROWSER=0; shift ;;
    --addons)       [ $# -ge 2 ] || die "--addons needs a comma list"; ADDONS="$2"; shift 2 ;;
    --addons=*)     ADDONS="${1#*=}"; shift ;;
    --tunnel)       TUNNEL=1; shift ;;
    --tunnel-live)  TUNNEL_LIVE=1; shift ;;
    --run)          RUN_MODE=1; shift ;;
    --no-run)       RUN_MODE=0; shift ;;
    -y|--yes)       shift ;;
    -h|--help)      usage; exit 0 ;;
    *)              die "unknown option: $1 (try --help)" ;;
  esac
done

cleanup() { [ -n "$TMP_DIR" ] && rm -rf "$TMP_DIR" 2>/dev/null; }
trap cleanup EXIT INT TERM

is_termux() {
  if [ -n "${PREFIX:-}" ]; then
    case "$PREFIX" in *com.termux*) return 0 ;; esac
  fi
  # Fallbacks for shells that do not inherit PREFIX (e.g. `su`, some SSH
  # sessions). Safe on normal Linux: this path only exists on Android.
  [ -x /data/data/com.termux/files/usr/bin/pkg ] && return 0
  [ "$(uname -o 2>/dev/null)" = "Android" ] && return 0
  return 1
}

# Normalise an unusual Termux shell before using pkg/python/node.
if is_termux; then
  if [ -z "${PREFIX:-}" ] || [ ! -d "$PREFIX/bin" ]; then
    PREFIX=/data/data/com.termux/files/usr
    export PREFIX
  fi
  PATH="$PREFIX/bin:$PATH"; export PATH
fi

# Start after install only when a human is watching (not in CI / cron).
if [ "$RUN_MODE" = auto ]; then
  if [ -t 1 ]; then RUN_MODE=1; else RUN_MODE=0; fi
fi

download() {  # download URL OUTFILE
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --max-time 300 "$1" -o "$2"
  elif command -v wget >/dev/null 2>&1; then
    wget -qO "$2" "$1"
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$1" "$2"
  else
    return 1
  fi
}

# Record which revision this install came from. `mcp-browser-agent update` uses it
# to tell an old copy from the latest one. Prefer the source checkout's git HEAD;
# for a downloaded tarball ask GitHub for the branch head. Never guess when the
# "source" is the install directory itself (a plain re-install of dependencies).
REV=""
resolve_rev() {
  local rev="" tmp="" sreal="" dreal=""
  if command -v git >/dev/null 2>&1; then
    rev=$(git -C "$SRC" rev-parse HEAD 2>/dev/null || true)
  fi
  if [ -z "$rev" ]; then
    sreal=$(cd "$SRC" 2>/dev/null && pwd -P)
    dreal=$(cd "$DEST" 2>/dev/null && pwd -P)
    [ "$sreal" = "$dreal" ] && return 0
    local base="${TMPDIR:-}"
    if [ -z "$base" ]; then [ -n "${PREFIX:-}" ] && base="$PREFIX/tmp" || base="/tmp"; fi
    tmp=$(mktemp "$base/mba-rev.XXXXXX" 2>/dev/null || true)
    if [ -n "$tmp" ] && download "https://api.github.com/repos/$REPO/commits/$BRANCH" "$tmp" 2>/dev/null; then
      rev=$(sed -n 's/^[[:space:]]*"sha":[[:space:]]*"\([0-9a-f]\{40\}\)".*/\1/p' "$tmp" | head -n 1)
    fi
    [ -n "$tmp" ] && rm -f "$tmp"
  fi
  REV="$rev"
}
write_rev() { [ -n "$REV" ] && printf '%s\n' "$REV" > "$DEST/.mba-rev" 2>/dev/null || true; }

# ---------------------------------------------------------------- source tree
SELF="${BASH_SOURCE[0]:-}"
if [ -n "$SRC_ARG" ]; then
  SRC=$(cd "$SRC_ARG" 2>/dev/null && pwd) || die "source directory not found: $SRC_ARG"
elif [ -n "$SELF" ] && [ -f "$(dirname "$SELF")/pyproject.toml" ]; then
  SRC=$(cd "$(dirname "$SELF")" && pwd)
else
  if is_termux; then
    command -v curl >/dev/null 2>&1 || pkg install -y curl || die "could not install curl"
    command -v tar  >/dev/null 2>&1 || pkg install -y tar  || die "could not install tar"
  fi
  command -v tar >/dev/null 2>&1 || die "tar is required"

  if is_termux; then BASE_TMP="${TMPDIR:-$PREFIX/tmp}"; else BASE_TMP="${TMPDIR:-/tmp}"; fi
  mkdir -p "$BASE_TMP" || die "cannot create a temporary directory"
  TMP_DIR=$(mktemp -d "$BASE_TMP/mba-install.XXXXXX") || die "mktemp failed"
  log "Downloading $REPO ($BRANCH) ..."
  download "https://codeload.github.com/$REPO/tar.gz/refs/heads/$BRANCH" "$TMP_DIR/src.tar.gz" \
    || die "download failed (check the network or pass --source PATH)"
  tar -xzf "$TMP_DIR/src.tar.gz" -C "$TMP_DIR" || die "could not extract the archive"
  SRC=""
  for d in "$TMP_DIR"/*/; do
    [ -f "$d/pyproject.toml" ] && { SRC="${d%/}"; break; }
  done
  [ -n "$SRC" ] || die "the downloaded archive contains no pyproject.toml"
fi
[ -f "$SRC/pyproject.toml" ] && [ -d "$SRC/src/mcp_browser_agent" ] \
  || die "not a mcp-browser-agent source tree: $SRC"
ok "Source: $SRC"

# ================================================================ Termux
if is_termux; then
  log "Termux/Android detected — using the native Termux installer"
  TARGS=(--source "$SRC" --dir "$DEST")
  [ "$WITH_BROWSER" = 1 ] || TARGS+=(--no-browser)
  bash "$SRC/scripts/termux-install.sh" "${TARGS[@]}" || die "Termux installation failed"
  resolve_rev
  write_rev
  [ -n "$TMP_DIR" ] && rm -rf "$TMP_DIR"; TMP_DIR=""

  if [ "$RUN_MODE" = 1 ]; then
    log "Starting Chromium + agent (Ctrl+C stops both) ..."
    TARGS=()
    [ -n "$ADDONS" ] && for a in $(printf '%s' "$ADDONS" | tr ',' ' '); do TARGS+=(--addon "$a"); done
    [ "$TUNNEL" = 1 ] && TARGS+=(--tunnel)
    [ "$TUNNEL_LIVE" = 1 ] && TARGS+=(--tunnel-live)
    exec bash "$DEST/scripts/termux-run.sh" "${TARGS[@]}"
  fi
  printf '\n%b\n' "${C_GREEN}Installed.${C_RESET} Start it with:" >&2
  printf '  %b\n\n' "${C_BLUE}mcp-browser-agent-termux${C_RESET}" >&2
  exit 0
fi

# ================================================================ Linux / macOS
OS=$(uname -s 2>/dev/null || echo unknown)
case "$OS" in Linux|Darwin) ;; *) die "unsupported OS: $OS (use install.ps1 on Windows)" ;; esac

SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  if command -v sudo >/dev/null 2>&1; then SUDO="sudo"; fi
fi

install_system_deps() {
  log "Installing system packages ..."
  if [ "$OS" = Darwin ]; then
    if command -v brew >/dev/null 2>&1; then
      brew install python
    else
      die "Homebrew is required to install Python automatically: https://brew.sh"
    fi
  elif [ -f /etc/debian_version ] || command -v apt-get >/dev/null 2>&1; then
    $SUDO apt-get update -y && $SUDO apt-get install -y python3 python3-venv python3-pip curl tar
  elif command -v dnf >/dev/null 2>&1; then
    $SUDO dnf install -y python3 python3-pip curl tar
  elif command -v yum >/dev/null 2>&1; then
    $SUDO yum install -y python3 python3-pip curl tar
  elif command -v pacman >/dev/null 2>&1; then
    $SUDO pacman -Sy --noconfirm python python-pip curl tar
  elif command -v zypper >/dev/null 2>&1; then
    $SUDO zypper --non-interactive install python3 python3-pip curl tar
  elif command -v apk >/dev/null 2>&1; then
    $SUDO apk add --no-cache python3 py3-pip py3-virtualenv curl tar
  else
    return 1
  fi
}

python_ok() { "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; }
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3 python; do
  command -v "$c" >/dev/null 2>&1 && python_ok "$c" && { PY="$c"; break; }
done
if [ -z "$PY" ]; then
  install_system_deps || warn "could not detect a supported package manager"
  for c in python3.13 python3.12 python3.11 python3.10 python3 python; do
    command -v "$c" >/dev/null 2>&1 && python_ok "$c" && { PY="$c"; break; }
  done
fi
[ -n "$PY" ] || die "Python 3.10+ is required; install it and re-run (macOS: brew install python)"
ok "Python: $("$PY" -c 'import sys; print(sys.version.split()[0])')"

mkdir -p "$DEST" || die "cannot create $DEST"
SRC_REAL=$(cd "$SRC" && pwd -P)
DEST_REAL=$(cd "$DEST" && pwd -P)
if [ "$SRC_REAL" != "$DEST_REAL" ]; then
  log "Copying source to $DEST ..."
  ( cd "$SRC" && tar --exclude=.venv --exclude=__pycache__ --exclude=.git \
      --exclude='*.pyc' --exclude=.pytest_cache --exclude=config.yaml -cf - . ) \
    | ( cd "$DEST" && tar -xf - ) || die "could not copy the source tree"
fi
cd "$DEST" || die "cannot enter $DEST"
resolve_rev
rm -rf "$TMP_DIR"; TMP_DIR=""

if [ ! -x .venv/bin/python ]; then
  log "Creating virtualenv ..."
  if ! "$PY" -m venv .venv; then
    install_system_deps || true
    "$PY" -m venv .venv || die "venv creation failed (install python3-venv / python3-pip)"
  fi
fi
# shellcheck disable=SC1091
. .venv/bin/activate || die "could not activate the virtualenv"
python -m pip install --disable-pip-version-check --quiet --upgrade pip >/dev/null 2>&1 || true
log "Installing mcp-browser-agent and its dependencies ..."
python -m pip install --disable-pip-version-check --quiet "hatchling>=1" editables >/dev/null 2>&1 || true
if ! python -m pip install --disable-pip-version-check --no-build-isolation -e .; then
  warn "editable install failed without build isolation; retrying with build isolation ..."
  python -m pip install --disable-pip-version-check -e . || die "pip install -e . failed"
fi

if [ "$WITH_BROWSER" = 1 ]; then
  log "Installing Chromium for Playwright ..."
  if [ "$(id -u)" -eq 0 ] || { [ -n "$SUDO" ] && $SUDO -n true >/dev/null 2>&1; }; then
    python -m playwright install --with-deps chromium || python -m playwright install chromium \
      || die "Playwright Chromium install failed"
  else
    python -m playwright install chromium || die "Playwright Chromium install failed"
    warn "If Chromium fails to start, run: $SUDO $DEST/.venv/bin/playwright install-deps chromium"
  fi
fi

[ -f config.yaml ] || cp config.example.yaml config.yaml 2>/dev/null || true

# Convenience command on PATH (best effort).
BINDIR="$HOME/.local/bin"
mkdir -p "$BINDIR" 2>/dev/null && ln -sf "$DEST/.venv/bin/mcp-browser-agent" "$BINDIR/mcp-browser-agent" 2>/dev/null || true

ok "Installed to $DEST"
write_rev
printf '\nStart it with:\n  %b\n\nOptional (separate add-ons):\n  --addon external-access   token-free MCP\n  --tunnel                  one-click public Cloudflare URL\n  --tunnel-live             also publish the authenticated live view\n  --addon full-control      allow SAFE -> FULL CONTROL from the Live View\n\n' "${C_BLUE}$DEST/.venv/bin/mcp-browser-agent serve --transport streamable-http --mcp-port 8766${C_RESET}" >&2
case ":$PATH:" in
  *":$BINDIR:"*) ;;
  *) warn "Add $BINDIR to PATH to run 'mcp-browser-agent' from anywhere" ;;
esac

if [ "$RUN_MODE" = 1 ]; then
  log "Starting the agent (live view + MCP); Ctrl+C stops it ..."
  EXTRA=""
  [ -n "$ADDONS" ] && for a in $(printf '%s' "$ADDONS" | tr ',' ' '); do EXTRA="$EXTRA --addon $a"; done
  [ "$TUNNEL" = 1 ] && EXTRA="$EXTRA --tunnel"
  [ "$TUNNEL_LIVE" = 1 ] && EXTRA="$EXTRA --tunnel-live"
  # shellcheck disable=SC2086
  exec "$DEST/.venv/bin/mcp-browser-agent" serve --transport streamable-http --mcp-port 8766 --config "$DEST/config.yaml" $EXTRA
fi
