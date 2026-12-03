# Contributing
1. `python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]" && playwright install chromium`
2. `pytest` must pass. Security-relevant changes need a test in `tests/test_e2e_browser.py` or `tests/test_web.py`.
3. New tool: add a function with `@tool(group=..., scope=..., risk=..., security="review note")` in `src/mcp_browser_agent/tools/`
   (see `docs/PLUGINS.md`). Rules: non-core by default, honest risk level, never accept arbitrary file paths or shell
   commands, wrap page-derived output with `ctx.wrap(...)`, run `mcp-browser-agent docs` to regenerate `docs/TOOLS.md`.
4. Never weaken a default (deny-by-default, loopback bind, SAFE mode). Report vulnerabilities per SECURITY.md, not in issues.
