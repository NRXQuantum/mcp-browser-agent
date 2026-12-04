"""Installer/launcher hand-off regressions (POSIX shell scripts)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the installers are POSIX shell scripts")


def _write_exe(path: Path, body: str) -> Path:
    path.write_text(body)
    path.chmod(0o755)
    return path


def test_installer_forwards_addons_and_tunnel_to_termux_launcher(tmp_path):
    """`install.sh --addons ... --tunnel` must hand the flags to termux-run.sh (not drop them)."""
    src = tmp_path / "src"
    (src / "src" / "mcp_browser_agent").mkdir(parents=True)
    (src / "pyproject.toml").write_text("[project]\nname = 'fake'\n")
    (src / "scripts").mkdir()
    (src / "scripts" / "termux-install.sh").write_text("#!/usr/bin/env bash\nexit 0\n")

    dest = tmp_path / "dest"
    (dest / "scripts").mkdir(parents=True)
    args_file = tmp_path / "launcher.args"
    _write_exe(dest / "scripts" / "termux-run.sh",
               "#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > \"$FAKE_LAUNCHER_ARGS\"\n")

    prefix = tmp_path / "com.termux" / "usr"
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "PREFIX": str(prefix),
        "PATH": f"{prefix / 'bin'}:{os.environ.get('PATH', '')}",
        "MBA_INSTALL_DIR": str(dest),
        "FAKE_LAUNCHER_ARGS": str(args_file),
    }
    proc = subprocess.run(
        ["bash", str(ROOT / "install.sh"), "--source", str(src), "--run",
         "--addons", "external-access,cloudflare-tunnel", "--tunnel", "--tunnel-live"],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    args = args_file.read_text().splitlines()
    assert args.count("--addon") == 2
    assert "external-access" in args and "cloudflare-tunnel" in args
    assert "--tunnel" in args and "--tunnel-live" in args


def test_termux_launcher_prints_public_tunnel_urls(tmp_path):
    """The combined Termux launcher must surface public URLs from the agent log, not only localhost."""
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "termux-run.sh", scripts / "termux-run.sh")
    agent = repo / ".venv" / "bin" / "mcp-browser-agent"
    agent.parent.mkdir(parents=True)
    _write_exe(agent, """#!/usr/bin/env bash
echo '  Live view:  http://localhost:18765/#token=fake_token_123456789012345678901234567890' >&2
echo '  MCP endpoint: http://127.0.0.1:18766/mcp  (Authorization: Bearer <token>)' >&2
sleep 1
echo '  PUBLIC MCP URL:  https://fake-mcp-1234.trycloudflare.com/mcp   (send Authorization: Bearer <token>)' >&2
sleep 1
echo '  PUBLIC LIVE VIEW:  https://fake-live-1234.trycloudflare.com/  (sign-in required)' >&2
sleep 4
""")
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "MBA_HOME": str(tmp_path / "data"),
        "PLAYWRIGHT_NODEJS_PATH": "/bin/true",
    }
    proc = subprocess.run(
        ["bash", str(scripts / "termux-run.sh"), "--no-browser", "--cdp-url", "http://127.0.0.1:1",
         "--port", "18765", "--mcp-port", "18766"],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Public MCP URL: https://fake-mcp-1234.trycloudflare.com/mcp" in proc.stderr
    assert "Public Live View: https://fake-live-1234.trycloudflare.com/" in proc.stderr
    assert "http://localhost:18765/#token=" in proc.stderr
