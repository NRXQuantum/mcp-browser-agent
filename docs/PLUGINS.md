# Plugin architecture
> Plugins add **agent tools**. They are different from **add-ons**, which are human-only capability switches
> (token-free MCP, FULL CONTROL switch, Cloudflare tunnel) and are never reachable by the agent. See
> [ADDONS.md](ADDONS.md).
* A tool is an `async def f(ctx, ...)` decorated with `@tool(group, scope, risk, security, ...)`. The JSON schema is derived
  from the type hints; the docstring becomes the description. `security` and `scope` are mandatory (decoration fails otherwise).
* **Built-in tools** live in `src/mcp_browser_agent/tools/*.py` (auto-discovered). `core=True` tools are always on; every
  other built-in tool is **on by default** and the human can disable any tool or group in the live view (or
  `tools_default_on: false` restores the old opt-in allow-list via `--enable-tools`/config). A disabled tool can be
  re-enabled by the human, or by the agent through `request_tool_enable` (approved in SAFE mode).
* **User plugins**: drop a `.py` file into `<home>/plugins/`. It is **quarantined** until a human approves its exact SHA-256
  (`mcp-browser-agent plugins approve FILE --sha256 H` or live view). The file is read once, hashed and executed from the same bytes
  (no TOCTOU). Any edit changes the hash and unloads its tools until re-approved. Plugins can never be `core` and the agent cannot approve them.
* **Hot reload**: the server rescans every 2 s and updates the MCP tool list (sends `tools/list_changed`).
* **Every call** passes `Runtime.call`: kill switch -> enabled? -> shared-input/pause/takeover wait -> rate limit -> SAFE-mode approval
  (risk high/critical or `confirm=True`) -> run (timeout, cancellable) -> audit entry. Use `ctx.confirm()` for dynamic prompts,
  `ctx.wrap()` for page-derived text, `ctx.mark_secret()` / `secret_args` to keep arguments out of logs.
* Trust boundary: approving a plugin = trusting its code (it runs in-process). Review before approving.
