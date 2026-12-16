#!/data/data/com.termux/files/usr/bin/bash
# mcp-browser-agent — one-shot installer for Termux / Android.
#
# Usage (run *inside Termux*, from a copy of this repository):
#   bash scripts/termux-install.sh
#   bash scripts/termux-install.sh --source /path/to/mcp-browser-agent
#   bash scripts/termux-install.sh --dir "$HOME/mcp-browser-agent" --no-browser
#
# The installer is idempotent: re-running it upgrades the Python environment
# without overwriting an existing config.yaml.
set -uo pipefail

C_RESET='\033[0m'; C_BLUE='\033[1;34m'; C_GREEN='\033[1;32m'
C_YELLOW='\033[1;33m'; C_RED='\033[1;31m'
log()  { printf "${C_BLUE}[*]${C_RESET} %s\n" "$*" >&2; }
ok()   { printf "${C_GREEN}[ok]${C_RESET} %s\n" "$*" >&2; }
warn() { printf "${C_YELLOW}[!]${C_RESET} %s\n" "$*" >&2; }
die()  { printf "${C_RED}[x]${C_RESET} %s\n" "$*" >&2; exit 1; }

# `grep -q` + `pipefail` is a trap: grep exits early, apt-cache gets SIGPIPE,
# and the whole pipeline reports failure. Read all input instead.
has_pkg() {
  apt-cache policy "$1" 2>/dev/null | grep 'Candidate: [0-9]' >/dev/null 2>&1
}

usage() {
  cat >&2 <<'EOF'
Termux installer for mcp-browser-agent

  bash scripts/termux-install.sh [options]

Options:
  --source PATH     source tree to install (default: this repository)
  --dir PATH        install directory (default: ~/mcp-browser-agent)
  --no-browser      do not install Chromium (agent will use --cdp-url)
  -y, --yes         assume yes for package prompts (default)
  -h, --help        show this help

Supported Android ABIs: arm64-v8a (aarch64), armeabi-v7a (armv7l),
x86_64, x86. Requires Android 7+ and about 1 GB of free storage.
EOF
}

# ---------------------------------------------------------------- arguments
SRC_ARG=""
DEST="${MBA_INSTALL_DIR:-$HOME/mcp-browser-agent}"
WITH_BROWSER=1
while [ $# -gt 0 ]; do
  case "$1" in
    --source)     [ $# -ge 2 ] || die "--source needs a path"; SRC_ARG="$2"; shift 2 ;;
    --source=*)   SRC_ARG="${1#*=}"; shift ;;
    --dir)        [ $# -ge 2 ] || die "--dir needs a path"; DEST="$2"; shift 2 ;;
    --dir=*)      DEST="${1#*=}"; shift ;;
    --no-browser) WITH_BROWSER=0; shift ;;
    -y|--yes)     shift ;;
    -h|--help)    usage; exit 0 ;;
    *)            die "unknown option: $1 (try --help)" ;;
  esac
done

# ---------------------------------------------------------------- sanity
if [ -z "${PREFIX:-}" ] && [ -d /data/data/com.termux/files/usr ]; then
  PREFIX=/data/data/com.termux/files/usr
  export PREFIX
fi
PATH="$PREFIX/bin:$PATH"; export PATH
if [ -z "${PREFIX:-}" ]; then
  die "This script must run inside Termux (not a normal Linux shell)."
fi
case "$PREFIX" in
  *com.termux*) ;;
  *) die "This script must run inside Termux (PREFIX=$PREFIX)." ;;
esac
command -v pkg >/dev/null 2>&1 || die "'pkg' was not found; is this a standard Termux install?"
command -v python >/dev/null 2>&1 || pkg install -y python || die "could not install python"
export TMPDIR="${TMPDIR:-$PREFIX/tmp}"; mkdir -p "$TMPDIR"

ARCH=$(uname -m)
case "$ARCH" in
  aarch64|armv7l|armv8l|arm|x86_64|i686|i386) ;;
  *) die "unsupported architecture: $ARCH" ;;
esac
log "Termux detected: $ARCH, Android $(getprop ro.build.version.release 2>/dev/null || echo '?')"

# ---------------------------------------------------------------- source tree
is_repo() { [ -f "$1/pyproject.toml" ] && [ -d "$1/src/mcp_browser_agent" ]; }
SELF=$(readlink -f "$0" 2>/dev/null || printf '%s' "$0")
HERE=$(cd "$(dirname "$SELF")" && pwd)
REPO=$(cd "$HERE/.." && pwd)
SRC=""
if [ -n "$SRC_ARG" ]; then
  SRC=$(readlink -f "$SRC_ARG" 2>/dev/null || printf '%s' "$SRC_ARG")
elif is_repo "$REPO"; then
  SRC="$REPO"
elif is_repo "/storage/emulated/0/AI3/mcp-browser-agent"; then
  SRC="/storage/emulated/0/AI3/mcp-browser-agent"
else
  die "source tree not found; pass --source /path/to/mcp-browser-agent"
fi
is_repo "$SRC" || die "not a mcp-browser-agent source tree: $SRC"
ok "Source: $SRC"

# ---------------------------------------------------------------- packages
log "Refreshing package lists ..."
pkg update -y || warn "pkg update reported an error; continuing with the current lists"

# Chromium lives in the x11 repository.
if [ "$WITH_BROWSER" = 1 ] && ! has_pkg chromium; then
  log "Adding Termux x11-repo (for Chromium) ..."
  pkg install -y x11-repo || warn "could not add x11-repo"
  pkg update -y || true
fi

# TUR provides prebuilt Python wheels (playwright, greenlet, rpds-py, ...)
# which avoids compiling Rust/C extensions on the phone.
if ! has_pkg python-rpds-py; then
  log "Adding Termux User Repository (prebuilt Python wheels) ..."
  pkg install -y tur-repo || warn "could not add tur-repo"
  pkg update -y || true
fi

# Build the package list from what this mirror actually offers.
PKGS=""
add_pkg() { PKGS="$PKGS $1"; }
for p in python python-pip nodejs git curl tar clang make pkg-config openssl libffi; do
  if has_pkg "$p"; then add_pkg "$p"; fi
done
for p in python-cryptography python-greenlet python-rpds-py python-pydantic; do
  if has_pkg "$p"; then add_pkg "$p"; fi
done
if [ "$WITH_BROWSER" = 1 ]; then
  if has_pkg chromium; then
    add_pkg chromium
  else
    warn "Chromium is not available for $ARCH in this mirror."
    warn "The agent can still use an external browser via --cdp-url."
  fi
fi

# shellcheck disable=SC2086
log "Installing packages:$PKGS"
[ -n "${PKGS// /}" ] || die "no installable packages were found (check 'pkg update')"
# --no-install-recommends matters on phones: the Node 'playwright' package
# recommends Firefox/FFmpeg, which can add >300 MB. We install Playwright for
# Python from pip instead (it needs only node, not the Node playwright package).
# shellcheck disable=SC2086
apt-get install -y --no-install-recommends $PKGS || die "package installation failed"

command -v node >/dev/null 2>&1 || die "node was not installed (needed by the Playwright driver)"
ok "Python: $(python -c 'import sys; print(sys.version.split()[0])'), Node: $(node --version)"

# ---------------------------------------------------------------- source copy
mkdir -p "$DEST" || die "cannot create $DEST"
SRC_REAL=$(readlink -f "$SRC" 2>/dev/null || printf '%s' "$SRC")
DEST_REAL=$(readlink -f "$DEST" 2>/dev/null || printf '%s' "$DEST")
if [ "$SRC_REAL" != "$DEST_REAL" ]; then
  log "Copying source to $DEST ..."
  EXCLUDES="--exclude=.venv --exclude=__pycache__ --exclude=.git --exclude=*.pyc --exclude=config.yaml"
  # config.yaml is never copied: an existing one is kept, otherwise it is
  # created from config.example.yaml below.
  # shellcheck disable=SC2086
  ( cd "$SRC" && tar $EXCLUDES -cf - . ) | ( cd "$DEST" && tar -xf - ) \
    || die "could not copy the source tree"
fi
cd "$DEST" || die "cannot enter $DEST"
chmod +x scripts/termux-install.sh scripts/termux-run.sh 2>/dev/null || true

# ---------------------------------------------------------------- venv
if [ ! -x .venv/bin/python ]; then
  log "Creating virtualenv (system site packages enabled) ..."
  python -m venv --system-site-packages .venv || die "venv creation failed"
fi
# shellcheck disable=SC1091
. .venv/bin/activate || die "could not activate the virtualenv"
python -m pip --version >/dev/null 2>&1 || die "pip is missing in the venv; try: pkg install python-pip"

# Termux patches pip: 'pip install --upgrade pip' is intentionally forbidden.
# We keep the packaged pip and only make sure the build backend is available.
python -m pip install --disable-pip-version-check --quiet "hatchling>=1" editables 2>/dev/null \
  || warn "could not pre-install hatchling; pip build isolation will fetch it"

# ---------------------------------------------------------------- pydantic-core
# pydantic-core is a Rust extension. TUR sometimes ships python-pydantic; if it
# does not, use the prebuilt Android wheels from the Eutalix project (which
# covers arm64-v8a, armeabi-v7a, x86 and x86_64 for the Python version Termux
# currently serves). If neither works, fall back to building with Rust.
pydantic_core_installed() {
  # Check metadata, not import: the import needs typing_extensions, which the
  # project install adds later. A re-run must not redownload the wheel.
  python - <<'PY' >/dev/null 2>&1
import importlib.metadata
importlib.metadata.version("pydantic-core")
PY
}

install_pydantic_core_android() {
  local py_tag abi url ver whl
  py_tag=$(python -c 'import sys; print(f"cp{sys.version_info.major}{sys.version_info.minor}")') || return 1
  case "$ARCH" in
    aarch64)       abi="arm64_v8a" ;;
    armv7l|armv8l|arm) abi="armeabi_v7a" ;;
    x86_64)        abi="x86_64" ;;
    i686|i386)     abi="x86" ;;
    *)             return 1 ;;
  esac
  log "Looking up a prebuilt pydantic-core wheel ($py_tag / $abi) ..."
  local json
  json=$(curl -fsSL --max-time 40 https://api.github.com/repos/Eutalix/android-pydantic-core/releases/latest 2>/dev/null) || return 1
  local pair
  pair=$(printf '%s' "$json" | python -c '
import json, sys
py, abi = sys.argv[1], sys.argv[2]
data = json.load(sys.stdin)
for a in data.get("assets", []):
    name = a["name"]
    if py in name and name.endswith("_" + abi + ".whl"):
        ver = name.split("pydantic_core-", 1)[1].split("-cp", 1)[0]
        print(a["browser_download_url"])
        print(ver)
        break
' "$py_tag" "$abi" 2>/dev/null) || return 1
  url=$(printf '%s\n' "$pair" | sed -n '1p')
  ver=$(printf '%s\n' "$pair" | sed -n '2p')
  [ -n "$url" ] && [ -n "$ver" ] || return 1
  # pip validates the filename, so keep the asset's exact name.
  whl="$TMPDIR/$(basename "$url")"
  log "Downloading pydantic-core $ver ..."
  curl -fL --max-time 120 -o "$whl" "$url" 2>/dev/null || return 1
  # Install its only runtime dependency too, so the import check is meaningful.
  python -m pip install --disable-pip-version-check "$whl" || return 1
  rm -f "$whl"
  : "${PYDANTIC_CORE_VER:=$ver}"
  return 0
}

find_pydantic_for_core() {
  # Print the newest pydantic version whose metadata pins pydantic-core==$1.
  python - "$1" <<'PY' 2>/dev/null
import json, sys, urllib.request
core = sys.argv[1]
def get(url):
    with urllib.request.urlopen(url, timeout=20) as r:
        return json.load(r)
data = get("https://pypi.org/pypi/pydantic/json")
versions = [v for v in data.get("releases", {}) if v.startswith("2.")]
def key(v):
    return tuple(int(x) for x in v.split(".") if x.isdigit())
for v in sorted(versions, key=key, reverse=True)[:30]:
    try:
        meta = get(f"https://pypi.org/pypi/pydantic/{v}/json")
    except Exception:
        continue
    reqs = meta.get("info", {}).get("requires_dist") or []
    if any(r.replace(" ", "").startswith(f"pydantic-core=={core}") for r in reqs):
        print(v)
        break
PY
}

core_version() {
  python -c 'import importlib.metadata as m; print(m.version("pydantic-core"))' 2>/dev/null || true
}

if ! pydantic_core_installed && has_pkg python-pydantic; then
  log "Installing python-pydantic from the Termux repository ..."
  pkg install -y python-pydantic || true
fi
if ! pydantic_core_installed; then
  PYDANTIC_CORE_VER=""
  if install_pydantic_core_android; then
    ok "pydantic-core $PYDANTIC_CORE_VER installed from the Android wheel"
  else
    warn "No prebuilt pydantic-core wheel matched this device/Python."
    warn "A source build needs Rust (~560 MB installed) and several minutes."
    FREE_KB=$(df -Pk "$PREFIX" 2>/dev/null | awk 'NR==2{print $4}')
    if [ "${FREE_KB:-0}" -lt 1200000 ]; then
      die "not enough free space for the Rust fallback (need ~1.2 GB, have $(( ${FREE_KB:-0} / 1024 )) MB). Free space and re-run."
    fi
    apt-get clean >/dev/null 2>&1 || true
    apt-get install -y --no-install-recommends rust || true
    python -m pip install --disable-pip-version-check pydantic-core || die "pydantic-core build failed"
  fi
fi
# Pin pydantic to the installed core. This matters even when the core was
# already present (system package or a previous run): `pip install -e .` would
# otherwise pick the newest pydantic, which pins a newer core and tries to
# compile Rust. The version pins are exact, so resolve the matching pydantic.
PYDANTIC_CORE_VER="${PYDANTIC_CORE_VER:-$(core_version)}"
if [ -n "$PYDANTIC_CORE_VER" ]; then
  PYD_VER=$(find_pydantic_for_core "$PYDANTIC_CORE_VER" || true)
  if [ -n "$PYD_VER" ]; then
    log "Installing pydantic $PYD_VER (matches pydantic-core $PYDANTIC_CORE_VER) ..."
    python -m pip install --disable-pip-version-check "pydantic==$PYD_VER" || die "pydantic install failed"
  else
    warn "Could not resolve a matching pydantic version automatically; installing latest."
    python -m pip install --disable-pip-version-check pydantic || die "pydantic install failed"
  fi
fi

# ---------------------------------------------------------------- project + deps
log "Installing mcp-browser-agent and its dependencies ..."
# Reuse the pre-installed hatchling: build isolation otherwise re-downloads it
# on every run, which fails on a flaky phone connection even when the package
# is already installed. Fall back to the normal path if that is not enough.
if ! python -m pip install --disable-pip-version-check --no-build-isolation -e .; then
  warn "editable install failed without build isolation; retrying with build isolation ..."
  python -m pip install --disable-pip-version-check -e . || die "pip install -e . failed"
fi

log "Verifying imports ..."
python - <<'PY' || die "the installed package failed to import"
import mcp_browser_agent, playwright, mcp, yaml, uvicorn, starlette, websockets
import cryptography, pydantic, pydantic_core
print("  mcp-browser-agent", getattr(mcp_browser_agent, "__version__", "?"))
print("  playwright", getattr(playwright, "__version__", "?"), "| pydantic", pydantic.VERSION)
PY
ok "Python environment is ready"

# Reclaim the package cache on small devices.
apt-get clean >/dev/null 2>&1 || true
python -m pip cache purge >/dev/null 2>&1 || true

# ---------------------------------------------------------------- Android Chromium syscall shim
# Android 10's seccomp filter kills Chromium with SIGSYS when newer Chromium
# calls pidfd_open (syscall 434). Build a tiny LD_PRELOAD shim in an Android-
# accessible path; the Termux launcher adds it only to Chromium's environment.
PIDFD_SHIM="$PREFIX/lib/mcp-browser-agent/libpidfdshim.so"
SHIM_SRC="$DEST/scripts/pidfd_shim.c"
if [ -f "$SHIM_SRC" ]; then
  SHIM_CC=$(command -v cc 2>/dev/null || command -v clang 2>/dev/null || true)
  mkdir -p "$(dirname "$PIDFD_SHIM")" 2>/dev/null || true
  if [ -n "$SHIM_CC" ] && "$SHIM_CC" -shared -fPIC -O2 -o "$PIDFD_SHIM.tmp" "$SHIM_SRC" 2>/dev/null; then
    mv -f "$PIDFD_SHIM.tmp" "$PIDFD_SHIM" && chmod 755 "$PIDFD_SHIM"
    ok "Chromium syscall shim: $PIDFD_SHIM"
  else
    rm -f "$PIDFD_SHIM.tmp" 2>/dev/null || true
    warn "Could not build the Chromium pidfd shim (Android 10 may crash Chromium with SIGSYS)."
  fi
fi

# ---------------------------------------------------------------- env + launcher
ENVFILE="$HOME/.bashrc"
BEGIN="# >>> mcp-browser-agent (termux) >>>"
END="# <<< mcp-browser-agent (termux) <<<"
if ! grep -qF "$BEGIN" "$ENVFILE" 2>/dev/null; then
  {
    printf '\n%s\n' "$BEGIN"
    printf 'export PLAYWRIGHT_NODEJS_PATH="${PLAYWRIGHT_NODEJS_PATH:-%s/bin/node}"\n' "$PREFIX"
    printf 'export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-0}"\n'
    printf 'export MBA_HOME="${MBA_HOME:-$HOME/.local/share/mcp-browser-agent}"\n'
    printf '%s\n' "$END"
  } >> "$ENVFILE"
  ok "Added Playwright/Termux environment to ~/.bashrc"
fi
mkdir -p "$PREFIX/bin"
# A small wrapper (not a symlink) so the command still works if the source tree
# loses the executable bit (e.g. copied by a tool that drops file modes).
rm -f "$PREFIX/bin/mcp-browser-agent-termux"
cat > "$PREFIX/bin/mcp-browser-agent-termux" <<EOF
#!$PREFIX/bin/sh
# Generated by mcp-browser-agent's Termux installer.
exec "$PREFIX/bin/bash" "$DEST/scripts/termux-run.sh" "\$@"
EOF
chmod 755 "$PREFIX/bin/mcp-browser-agent-termux"
chmod +x "$DEST/scripts/termux-run.sh" "$DEST/scripts/termux-install.sh"
ok "Launcher: mcp-browser-agent-termux -> $DEST/scripts/termux-run.sh"

# ---------------------------------------------------------------- config
if [ ! -f "$DEST/config.yaml" ]; then
  cp "$DEST/config.example.yaml" "$DEST/config.yaml" 2>/dev/null || true
  ok "Created config.yaml from config.example.yaml"
else
  ok "Keeping existing config.yaml"
fi

# ---------------------------------------------------------------- final checks
if [ "$WITH_BROWSER" = 1 ]; then
  CB=$(command -v chromium-browser 2>/dev/null || command -v chromium 2>/dev/null || true)
  if [ -n "$CB" ]; then
    ok "Chromium: $("$CB" --version 2>/dev/null | head -n1)"
  else
    warn "Chromium was not installed. Use --no-browser and --cdp-url, or install it later:"
    warn "  pkg install x11-repo && pkg update && pkg install chromium"
  fi
fi

# ---------------------------------------------------------------- revision stamp
# `mcp-browser-agent update` compares this with the latest main commit.
if command -v git >/dev/null 2>&1; then
  REV=$(git -C "$SRC" rev-parse HEAD 2>/dev/null || true)
  [ -n "$REV" ] && printf '%s\n' "$REV" > "$DEST/.mba-rev" 2>/dev/null || true
fi

printf '\n%b\n\n' "${C_GREEN}Installation complete.${C_RESET}" >&2
printf 'Start everything with one command (Chromium + agent together):\n  %b\n' "${C_BLUE}mcp-browser-agent-termux${C_RESET}" >&2
cat >&2 <<EOF

Useful options:
  mcp-browser-agent-termux --open          open the live view in the Android browser
  mcp-browser-agent-termux --no-open       do not open it automatically
  mcp-browser-agent-termux --no-browser --cdp-url http://127.0.0.1:9222
  mcp-browser-agent-termux --transport stdio   for an MCP stdio client

The launcher prints the live-view URL and the MCP endpoint. Ctrl+C (or closing
either process) stops both the agent and Chromium.

Docs: $DEST/docs/TERMUX.md
EOF
