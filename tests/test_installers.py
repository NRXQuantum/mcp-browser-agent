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


def test_termux_launcher_wrapper_survives_a_missing_exec_bit(tmp_path):
    """The $PREFIX/bin command must be a wrapper, not a symlink: a source tree with mode 0644 still runs."""
    prefix, dest = tmp_path / "prefix", tmp_path / "dest"
    (prefix / "bin").mkdir(parents=True)
    (dest / "scripts").mkdir(parents=True)
    for name in ("bash", "sh"):
        (prefix / "bin" / name).symlink_to(shutil.which(name))
    runner = dest / "scripts" / "termux-run.sh"
    runner.write_text('#!/bin/sh\necho RUNNER_OK "$@"\n')
    runner.chmod(0o644)                                    # worst case: not executable
    (dest / "scripts" / "termux-install.sh").write_text("")
    src = (ROOT / "scripts" / "termux-install.sh").read_text()
    start = src.index('mkdir -p "$PREFIX/bin"')
    end = src.index('ok "Launcher:', start)
    block = tmp_path / "launcher-block.sh"
    block.write_text("ok() { :; }\n" + src[start:end])
    subprocess.run(["bash", str(block)], check=True, capture_output=True,
                   env={**os.environ, "PREFIX": str(prefix), "DEST": str(dest)})
    wrapper = prefix / "bin" / "mcp-browser-agent-termux"
    assert wrapper.is_file() and not wrapper.is_symlink() and os.access(wrapper, os.X_OK)
    out = subprocess.run([str(wrapper), "hello world"], check=True, capture_output=True, text=True)
    assert out.stdout.strip() == "RUNNER_OK hello world"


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


def test_termux_launcher_ignores_stale_devtools_port(tmp_path):
    """A leftover DevToolsActivePort from a killed run must not be reused.

    Chromium writes that file only after it listens, but a previous run that was
    killed leaves the old port behind. The launcher used to see the stale file on
    its first loop iteration, report "ready" with the dead port and the agent then
    failed with ECONNREFUSED while Chromium was still starting on another port.
    """
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "termux-run.sh", scripts / "termux-run.sh")

    home = tmp_path / "data"
    profile = home / "chromium-profile"
    profile.mkdir(parents=True)
    (profile / "DevToolsActivePort").write_text("1\n/devtools/browser/stale", "utf-8")

    # Fake Chromium: start slowly, then serve /json/version on a fresh random port.
    # Port 1 above is never listening, so trusting the stale file cannot succeed.
    chrome = _write_exe(tmp_path / "fake-chromium", f"""#!{sys.executable}
import http.server, json, os, sys, time

if "--version" in sys.argv[1:]:
    print("Chromium 123.0.0.0")
    raise SystemExit(0)

profile = ""
for arg in sys.argv[1:]:
    if arg.startswith("--user-data-dir="):
        profile = arg.split("=", 1)[1]
time.sleep(1.5)  # a naive launcher returns instantly with the stale port

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({{"webSocketDebuggerUrl": "ws://127.0.0.1:%d/devtools/browser/fake" % Server.server_port}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

Server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
with open(os.path.join(profile, "DevToolsActivePort"), "w", encoding="utf-8") as fh:
    fh.write("%d\\n/devtools/browser/fake" % Server.server_port)
with open(os.environ["FAKE_CHROME_PORT"], "w", encoding="utf-8") as fh:
    fh.write(str(Server.server_port))
Server.serve_forever()
""")

    agent = repo / ".venv" / "bin" / "mcp-browser-agent"
    agent.parent.mkdir(parents=True)
    _write_exe(agent, """#!/usr/bin/env bash
printf '%s' "$MBA_CDP_URL" > "$FAKE_AGENT_URL"
""")
    os.symlink(sys.executable, repo / ".venv" / "bin" / "python")

    port_file = tmp_path / "chrome.port"
    agent_url = tmp_path / "agent.url"
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "MBA_HOME": str(home),
        "MBA_CHROMIUM_BIN": str(chrome),
        "PLAYWRIGHT_NODEJS_PATH": "/bin/true",
        "FAKE_CHROME_PORT": str(port_file),
        "FAKE_AGENT_URL": str(agent_url),
    }
    proc = subprocess.run(
        ["bash", str(scripts / "termux-run.sh"), "--no-open"],
        env=env, capture_output=True, text=True, timeout=60, cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Chromium ready" in proc.stderr, proc.stderr
    port = port_file.read_text("utf-8").strip() if port_file.exists() else "1"
    assert port != "1", f"the stale port was never replaced:\n{proc.stderr}"
    assert agent_url.read_text("utf-8") == f"http://127.0.0.1:{port}"


def test_termux_launcher_update_then_starts_without_the_flag(tmp_path):
    """`--update` checks first, then re-execs the (possibly replaced) launcher once."""
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "termux-run.sh", scripts / "termux-run.sh")
    agent = repo / ".venv" / "bin" / "mcp-browser-agent"
    agent.parent.mkdir(parents=True)
    calls = tmp_path / "calls"
    _write_exe(agent, """#!/usr/bin/env bash
if [ "$1" = update ]; then
  echo update >> "$FAKE_CALLS"
  exit 0
fi
printf 'serve' >> "$FAKE_CALLS"
for a in "$@"; do printf ' %s' "$a" >> "$FAKE_CALLS"; done
printf '\\n' >> "$FAKE_CALLS"
exit 0
""")
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "MBA_HOME": str(tmp_path / "data"),
        "PLAYWRIGHT_NODEJS_PATH": "/bin/true",
        "FAKE_CALLS": str(calls),
    }
    proc = subprocess.run(
        ["bash", str(scripts / "termux-run.sh"), "--update", "--no-browser",
         "--cdp-url", "http://127.0.0.1:1", "--no-open"],
        env=env, capture_output=True, text=True, timeout=30, cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    lines = calls.read_text().splitlines()
    assert lines[0] == "update"
    assert lines[1].startswith("serve"), lines
    assert "--update" not in lines[1]
    assert "--cdp-url http://127.0.0.1:1" in lines[1]


def test_termux_launcher_applies_tor_flags_to_chromium(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "termux-run.sh", scripts / "termux-run.sh")
    agent = repo / ".venv" / "bin" / "mcp-browser-agent"
    agent.parent.mkdir(parents=True)
    _write_exe(agent, "#!/usr/bin/env bash\nexit 0\n")
    chrome_args = tmp_path / "chrome.args"
    chrome = _write_exe(tmp_path / "fake-chromium", f"""#!{sys.executable}
import sys
if "--version" in sys.argv[1:]:
    print("Chromium 123.0.0.0")
    raise SystemExit(0)
with open({str(chrome_args)!r}, "w", encoding="utf-8") as fh:
    fh.write("\\n".join(sys.argv[1:]))
raise SystemExit(1)
""")
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "MBA_HOME": str(tmp_path / "data"),
        "MBA_CHROMIUM_BIN": str(chrome),
        "PLAYWRIGHT_NODEJS_PATH": "/bin/true",
    }
    proc = subprocess.run(
        ["bash", str(scripts / "termux-run.sh"), "--tor", "--tor-port", "9150", "--no-open"],
        env=env, capture_output=True, text=True, timeout=30, cwd=tmp_path,
    )
    assert proc.returncode != 0                        # fake Chromium exited after recording its args
    args = chrome_args.read_text("utf-8")
    assert "--proxy-server=socks5://127.0.0.1:9150" in args
    assert "--proxy-bypass-list=<-loopback>" in args
    assert "--disable-quic" in args
    assert "--dns-prefetch-disable" in args
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in args
    assert "--disable-features=HttpsFirstBalancedMode" in args
    # Chromium stops parsing switches after the first positional URL: about:blank must be last,
    # otherwise --proxy-server/--user-agent are silently ignored (a Tor leak).
    lines = args.splitlines()
    assert lines[-1] == "about:blank"
    assert lines.index("--proxy-server=socks5://127.0.0.1:9150") < len(lines) - 1



def test_termux_launcher_tor_vpn_uses_no_proxy_flags(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "termux-run.sh", scripts / "termux-run.sh")
    agent_args = tmp_path / "agent.args"
    agent = repo / ".venv" / "bin" / "mcp-browser-agent"
    agent.parent.mkdir(parents=True)
    _write_exe(agent, """#!/usr/bin/env bash
printf '%s\n' "$@" > "$FAKE_AGENT_ARGS"
exit 0
""")
    chrome_args = tmp_path / "chrome.args"
    chrome = _write_exe(tmp_path / "fake-chromium", f"""#!{sys.executable}
import sys
if "--version" in sys.argv[1:]:
    print("Chromium 123.0.0.0")
    raise SystemExit(0)
with open({str(chrome_args)!r}, "w", encoding="utf-8") as fh:
    fh.write("\\n".join(sys.argv[1:]))
raise SystemExit(1)
""")
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "MBA_HOME": str(tmp_path / "data"),
        "MBA_CHROMIUM_BIN": str(chrome),
        "PLAYWRIGHT_NODEJS_PATH": "/bin/true",
        "FAKE_AGENT_ARGS": str(agent_args),
    }
    for var in ("MBA_TOR", "MBA_TOR_VPN"):
        env.pop(var, None)
    proc = subprocess.run(
        ["bash", str(scripts / "termux-run.sh"), "--tor-vpn", "--no-open"],
        env=env, capture_output=True, text=True, timeout=30, cwd=tmp_path,
    )
    assert proc.returncode != 0, proc.stderr           # fake Chromium exited after recording its args
    assert chrome_args.exists(), proc.stderr
    args = chrome_args.read_text("utf-8")
    assert "--proxy-server" not in args
    assert "--proxy-bypass-list" not in args
    assert "--disable-features=HttpsFirstBalancedMode" in args
    assert args.splitlines()[-1] == "about:blank"
    assert "Tor VPN" in proc.stderr
    # Without starting Chromium, the launcher must hand --tor-vpn straight to the agent.
    proc2 = subprocess.run(
        ["bash", str(scripts / "termux-run.sh"), "--tor-vpn", "--no-open", "--no-browser",
         "--cdp-url", "http://127.0.0.1:1"],
        env=env, capture_output=True, text=True, timeout=30, cwd=tmp_path,
    )
    assert proc2.returncode == 0, proc2.stderr
    assert "--tor-vpn" in agent_args.read_text("utf-8").splitlines()


def test_termux_launcher_reads_tor_from_config(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "termux-run.sh", scripts / "termux-run.sh")
    (repo / "config.yaml").write_text("tor: true\ntor_port: 9150\n", encoding="utf-8")
    agent = repo / ".venv" / "bin" / "mcp-browser-agent"
    agent.parent.mkdir(parents=True)
    _write_exe(agent, "#!/usr/bin/env bash\nexit 0\n")
    chrome_args = tmp_path / "chrome.args"
    chrome = _write_exe(tmp_path / "fake-chromium", f"""#!{sys.executable}
import sys
if "--version" in sys.argv[1:]:
    print("Chromium 123.0.0.0")
    raise SystemExit(0)
with open({str(chrome_args)!r}, "w", encoding="utf-8") as fh:
    fh.write("\\n".join(sys.argv[1:]))
raise SystemExit(1)
""")
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "MBA_HOME": str(tmp_path / "data"),
        "MBA_CHROMIUM_BIN": str(chrome),
        "PLAYWRIGHT_NODEJS_PATH": "/bin/true",
    }
    env.pop("MBA_TOR", None)
    env.pop("MBA_TOR_PORT", None)
    proc = subprocess.run(
        ["bash", str(scripts / "termux-run.sh"), "--no-open"],
        env=env, capture_output=True, text=True, timeout=30, cwd=tmp_path,
    )
    assert proc.returncode != 0
    args = chrome_args.read_text("utf-8")
    assert "--proxy-server=socks5://127.0.0.1:9150" in args
    assert "--proxy-bypass-list=<-loopback>" in args


def test_pidfd_shim_source_compiles_with_cc(tmp_path):
    """The Android pidfd_open shim source stays compilable for the supported host ABIs."""
    import platform
    import shutil
    cc = shutil.which("cc") or shutil.which("clang")
    if not cc:
        pytest.skip("no C compiler available")
    if platform.machine().lower() not in ("x86_64", "amd64", "aarch64", "arm64"):
        pytest.skip("test compiler check only covers x86_64/aarch64 hosts")
    src = ROOT / "scripts" / "pidfd_shim.c"
    out = tmp_path / "libpidfdshim.so"
    proc = subprocess.run([cc, "-shared", "-fPIC", "-O2", "-o", str(out), str(src)],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert out.read_bytes()[:4] == b"\x7fELF"


def test_termux_launcher_preloads_pidfd_shim_into_chromium(tmp_path):
    """The launcher must pass the Android shim in Chromium's LD_PRELOAD, not the agent's environment."""
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "termux-run.sh", scripts / "termux-run.sh")
    agent = repo / ".venv" / "bin" / "mcp-browser-agent"
    agent.parent.mkdir(parents=True)
    _write_exe(agent, "#!/usr/bin/env bash\nexit 0\n")
    import shutil as _shutil
    cc = _shutil.which("cc") or _shutil.which("clang")
    if not cc:
        pytest.skip("no C compiler available")
    shim = tmp_path / "libpidfdshim.so"
    build = subprocess.run([cc, "-shared", "-fPIC", "-O2", "-o", str(shim),
                            str(ROOT / "scripts" / "pidfd_shim.c")], capture_output=True, text=True, timeout=60)
    assert build.returncode == 0, build.stderr
    env_file = tmp_path / "chrome.env"
    chrome = _write_exe(tmp_path / "fake-chromium", f"""#!{sys.executable}
import os, sys
if "--version" in sys.argv[1:]:
    print("Chromium 123.0.0.0")
    raise SystemExit(0)
with open({str(env_file)!r}, "w", encoding="utf-8") as fh:
    fh.write(os.environ.get("LD_PRELOAD", ""))
raise SystemExit(1)
""")
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "MBA_HOME": str(tmp_path / "data"),
        "MBA_CHROMIUM_BIN": str(chrome),
        "MBA_PIDFD_SHIM": str(shim),
        "PLAYWRIGHT_NODEJS_PATH": "/bin/true",
    }
    proc = subprocess.run(
        ["bash", str(scripts / "termux-run.sh"), "--no-open"],
        env=env, capture_output=True, text=True, timeout=30, cwd=tmp_path,
    )
    assert proc.returncode != 0, proc.stderr
    assert env_file.exists(), proc.stderr
    preload = env_file.read_text("utf-8").split(":")
    assert str(shim) in preload
    assert "Chromium syscall shim" in proc.stderr
