"""Self-update: check GitHub for new commits and run the official installer.

`mcp-browser-agent update` is a human-only command (the agent has no tool for it).
It compares the installed revision with the latest commit on the branch, asks
before changing anything, and then runs the *downloaded* installer so the
running script is never overwritten while it executes. `config.yaml`, the
browser profile, state and add-ons live outside the copied source and survive.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__

DEFAULT_REPO = "NRXQuantum/mcp-browser-agent"
DEFAULT_BRANCH = "main"
API_URL = "https://api.github.com/repos/{repo}/commits/{branch}"
TARBALL_URL = "https://codeload.github.com/{repo}/tar.gz/refs/heads/{branch}"

# Exit codes: 0 = up to date / updated / declined, 1 = error, 2 = update available
# (only used with --check or when there is no TTY to ask on).
RC_AVAILABLE = 2


class UpdateError(RuntimeError):
    pass


def install_root() -> Path:
    """The source tree that contains this installed package."""
    return Path(__file__).resolve().parents[2]


def _repo() -> str:
    return os.environ.get("MBA_REPO_SLUG", DEFAULT_REPO)


def _branch() -> str:
    return os.environ.get("MBA_BRANCH", DEFAULT_BRANCH)


def _headers() -> dict[str, str]:
    h = {"Accept": "application/vnd.github+json", "User-Agent": f"mcp-browser-agent/{__version__}"}
    token = os.environ.get("MBA_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def local_rev(root: Path | None = None) -> str | None:
    """Revision the installed tree came from: the installer's stamp, else git HEAD."""
    root = root or install_root()
    try:
        first = (root / ".mba-rev").read_text("utf-8").split()[0].strip()
        if len(first) >= 7 and all(c in "0123456789abcdef" for c in first):
            return first
    except (OSError, IndexError):
        pass
    if (root / ".git").exists():
        try:
            out = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                                 capture_output=True, text=True, timeout=10)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def remote_rev(repo: str | None = None, branch: str | None = None) -> str:
    url = API_URL.format(repo=repo or _repo(), branch=branch or _branch())
    req = urllib.request.Request(url, headers=_headers())
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise UpdateError("GitHub rate limit reached; try again later or set MBA_GITHUB_TOKEN.") from None
        if e.code == 404:
            raise UpdateError(f"repository or branch not found ({repo or _repo()}, {branch or _branch()}).") from None
        raise UpdateError(f"GitHub returned HTTP {e.code}.") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        raise UpdateError(f"cannot reach GitHub ({e}). Check the network and try again.") from None
    sha = str(data.get("sha") or "") if isinstance(data, dict) else ""
    if len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
        raise UpdateError("GitHub returned an unexpected response.")
    return sha


def _download_source(dest: Path) -> Path:
    """Download and extract the latest source tree into *dest*; return its root."""
    url = TARBALL_URL.format(repo=_repo(), branch=_branch())
    archive = dest / "source.tar.gz"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _headers()["User-Agent"]})
        with urllib.request.urlopen(req, timeout=120) as resp, open(archive, "wb") as fh:
            shutil.copyfileobj(resp, fh)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise UpdateError(f"download failed ({e}). Nothing was changed.") from None
    try:
        with tarfile.open(archive) as tf:
            for member in tf.getmembers():
                parts = Path(member.name).parts
                if member.name.startswith("/") or ".." in parts:
                    raise UpdateError("the downloaded archive contains an unsafe path.")
            try:
                tf.extractall(dest, filter="data")       # Python 3.12+ safety filter
            except TypeError:
                tf.extractall(dest)                      # Python 3.10/3.11
    except (tarfile.TarError, OSError) as e:
        raise UpdateError(f"the downloaded archive could not be extracted ({e}).") from None
    for child in dest.iterdir():
        if child.is_dir() and (child / "pyproject.toml").is_file():
            return child
    raise UpdateError("the downloaded archive contains no source tree.")


def run_installer(source: Path, root: Path) -> None:
    installer = source / "install.sh"
    if not installer.is_file():
        raise UpdateError("the downloaded source has no install.sh.")
    env = {**os.environ, "MBA_INSTALL_DIR": str(root)}
    proc = subprocess.run(
        ["bash", str(installer), "--source", str(source), "--dir", str(root), "--no-run"],
        cwd=str(source), env=env,
    )
    if proc.returncode != 0:
        raise UpdateError(f"the installer exited with status {proc.returncode}; the previous install is unchanged.")


def _write_rev(root: Path, rev: str) -> None:
    try:
        (root / ".mba-rev").write_text(rev + "\n", "utf-8")
    except OSError:
        pass


def _tty() -> bool:
    try:
        return sys.stdin.isatty()
    except Exception:
        return False


def _ask() -> bool:
    if not _tty():
        return False
    try:
        return input("Update now? [y/N]: ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def cmd_update(args) -> int:
    root = install_root()
    local = local_rev(root)
    repo, branch = _repo(), _branch()
    print(f"Installed: {__version__} in {root}")
    print(f"Local revision: {local[:10] if local else 'unknown'}")
    print(f"Checking {repo} ({branch}) ...", flush=True)
    try:
        remote = remote_rev(repo, branch)
    except UpdateError as e:
        print(f"Update check failed: {e}")
        return 1
    print(f"Latest revision: {remote[:10]}")

    if local and local == remote:
        print("No update available - already on the latest version.")
        return 0

    if local:
        print(f"Update available: {local[:10]} -> {remote[:10]}")
    else:
        print("Update available (the installed revision stamp is missing).")

    if getattr(args, "check", False):
        return RC_AVAILABLE
    if not getattr(args, "yes", False):
        if not _ask():
            if not _tty():
                print("Not updating without confirmation; re-run with --yes.")
                return RC_AVAILABLE
            print("Cancelled.")
            return 0

    try:
        with tempfile.TemporaryDirectory(prefix="mba-update-") as tmp:
            source = _download_source(Path(tmp))
            print(f"Installing {remote[:10]} ...", flush=True)
            run_installer(source, root)
        _write_rev(root, remote)
    except UpdateError as e:
        print(f"Update failed: {e}")
        return 1
    print("Updated. Stop the agent (Ctrl+C) and start it again to use the new version.")
    return 0
