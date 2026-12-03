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
