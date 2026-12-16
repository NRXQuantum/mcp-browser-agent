# Add-ons

Add-ons are **separate, human-installed capability switches**. They are not agent tools and not user plugins:

| | Agent tools | User plugins | **Add-ons** |
|---|---|---|---|
| Who can change it | the agent (within policy) | the agent may request; **you** approve the exact SHA-256 | **only you** (CLI, authenticated live view, or config/env) |
| What it changes | what the agent can do in the page | adds code that runs in-process | what the **server** exposes (network surface / mode switch) |
| Reachable by prompt injection | no | no (quarantine) | **no** — there is no agent tool for add-ons |

There are three add-ons. Install only the ones you actually need.

## 1. `external-access` — token-free MCP endpoint

The streamable-HTTP MCP endpoint normally requires `Authorization: Bearer <token>`. Some hosted MCP clients
(Claude/Gemini/ChatGPT connectors) cannot send a custom header. This add-on removes the bearer requirement so the URL
alone is enough.

```bash
mcp-browser-agent addon install external-access
mcp-browser-agent serve --transport streamable-http --mcp-port 8766   # URL printed by the tunnel/console
```

What stays enforced even with this add-on:

* the endpoint still binds loopback only; use the tunnel add-on for public access;
* the Host allow-list (DNS-rebinding protection) and the no-`Origin` rule for non-browser clients;
* the global rate limit;
* the **live view always keeps its own sign-in** (token/password → HttpOnly session cookie);
* SAFE mode still asks **you** before sensitive actions.

> Anyone who learns a token-free public MCP URL can drive the browser. Share it with nobody, stop the tunnel when done,
> and do not combine this add-on with FULL CONTROL.

## 2. `full-control` — runtime mode switch

The server starts in SAFE mode unless you start it with `--trusted`. This add-on enables the
**SAFE → FULL CONTROL** switch in the authenticated live view/API. FULL CONTROL removes per-action approvals but keeps
the URL/SSRF guards, audit log, STOP switch, authentication and sandbox.

```bash
mcp-browser-agent addon install full-control
```

The switch still requires typing `ENABLE FULL CONTROL` in the live view. Uninstalling the add-on immediately drops the
server back to SAFE. The agent has no tool that can install, uninstall or toggle an add-on.

## 3. `cloudflare-tunnel` — one-click public HTTPS URL

Publishes a local endpoint through a free [Cloudflare quick tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/).
The command is always derived from the **current** configured port — there is no hardcoded port:

```text
cloudflared tunnel --url http://127.0.0.1:<port> --http-host-header localhost:<port> --no-autoupdate
```

`--http-host-header` is required: the servers only answer for `localhost:<port>` / `127.0.0.1:<port>` (DNS-rebinding
protection), while cloudflared would otherwise forward the public `*.trycloudflare.com` Host header.

### Expose the MCP endpoint (default)

```bash
mcp-browser-agent addon install cloudflare-tunnel
mcp-browser-agent serve --transport streamable-http --mcp-port 8766 --tunnel
# or standalone (the app server must already be running):
mcp-browser-agent tunnel
# Termux combined launcher:
mcp-browser-agent-termux --tunnel
```

The public MCP URL is `https://<random>.trycloudflare.com/mcp` (or `https://<random>.app.lhr.life/mcp` when the
automatic `localhost.run` SSH fallback is used). It uses the bearer token by default, or no token if
`external-access` is also installed. In `auto` mode a URL is printed only after its hostname resolves and the public
HTTPS edge answers; Cloudflare 429 / NXDOMAIN assignments are retried, then the SSH fallback is tried. With the default **two different ports** the **MCP tunnel does not serve the live
view** — the MCP app only exposes `/mcp` (so `/` returns 404 there by design). If `port` and `mcp_port` are the same,
one listener serves both and either tunnel URL works for `/` and `/mcp`; see “One port for both services” in the README.
Token-free access on a shared port is refused together with `--tunnel-live` unless you opt in with
`--allow-open-shared-mcp`.

### Expose the live view (explicit opt-in, separate tunnel)

The live view is a control channel. Publishing it is deliberately a second, explicit action:

```bash
mcp-browser-agent serve --tunnel --tunnel-live
# or, while the app runs:
mcp-browser-agent tunnel --live
# or in the live view: Add-ons → Publish live view
# Termux combined launcher:
mcp-browser-agent-termux --tunnel --tunnel-live
```

This starts a **second** quick tunnel whose port is `--port` (live-view port), with the same Host-header fix. It is not a
bypass: the public page still asks for the live-view token/password, sets an HttpOnly SameSite cookie, enforces
Host + Origin checks (the tunnel's own origin is accepted dynamically and removed when the tunnel stops), applies rate
limiting and never enables CORS. Prefer an SSH tunnel when you can; use `--tunnel-live` only when you need a browser on
another network.

### cloudflared

`cloudflared` is not vendored. If it is missing, the tunnel manager downloads the official unmodified binary from
Cloudflare's GitHub releases (Linux/macOS/Windows; Termux uses `pkg install cloudflared` when available) into
`<home>/bin/`. You can also set `cloudflared_path` in the config or `MBA_CLOUDFLARED` in the environment.

| Platform | How it is obtained |
|---|---|
| Linux x86_64/arm64/armv7 | official release binary |
| macOS x86_64/arm64 | official `.tgz` |
| Windows x86_64/x86 | official `.exe` |
| Termux (Android) | `pkg install cloudflared`, otherwise the Linux release |
| others | install manually and set `cloudflared_path` |

If startup fails (no network, unsupported CPU, binary removed), the add-on surfaces the error in the CLI and in the live
view instead of silently pretending to be online. The tunnel status is `stopped | installing | starting | running | error`.

## Declarative install (config / env)

```yaml
addons: [external-access, cloudflare-tunnel]
tunnel: true          # start the MCP tunnel with the server
tunnel_live: false    # also publish the live view (opt-in)
cloudflared_path: null
```

```bash
MBA_ADDONS=external-access,cloudflare-tunnel MBA_TUNNEL=1 mcp-browser-agent serve ...
```

Declared add-ons cannot be uninstalled from the live view; remove them from config/env instead.

## Lifecycle & audit

* `mcp-browser-agent addon list|install|uninstall NAME`
* live view `/api/addons` (authenticated + typed confirmation phrase)
* state is stored in `<home>/state.json`; config/env declarations always win
* audit events: `addon_installed`, `addon_removed`, `tunnel_start`, `tunnel_url`, `tunnel_stop`
* `tunnel_stop` events are written when you stop it or when the server shuts down

## Limitations

* A quick tunnel is ephemeral: the hostname changes on every start. For a stable hostname use a named Cloudflare tunnel
  (not automated here).
* Quick tunnels are reachable by anyone with the URL. Treat the URL as a secret, keep SAFE mode, and stop the tunnel.
* The live-view tunnel adds internet exposure to the control channel. Its authentication and Origin checks are tested,
  but exposing a live control channel is inherently riskier than loopback + SSH.
* The live-view tunnel connects to the plain-HTTP loopback live view. If you bound the live view to a non-loopback host
  (which forces TLS) or supplied `--tls-cert/--tls-key`, use an SSH tunnel instead; the manager refuses with a clear error.
* The automated tests do not contact Cloudflare. Real public endpoints were verified manually; CI uses a fake
  `cloudflared` that records argv and prints a URL.
