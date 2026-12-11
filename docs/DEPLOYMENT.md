# Deploying behind a reverse proxy (Render, Fly.io, nginx, Caddy)

The default layout has two loopback listeners and no reverse proxy. A hosted platform
(Render, Fly.io, Railway, a VPS with nginx/Caddy) terminates TLS itself and then
connects to your app from **its own address** with the **public Host header**. Two
guards reject that by design, which shows up as `401 Unauthorized` (or `403 bad host`
for the live view):

| Guard | Why it rejects a proxy | Opt-in that lifts it |
|---|---|---|
| `/mcp` accepts loopback peers only on a shared port (LAN safety) | the proxy is not `127.0.0.1` | `allow_remote_mcp` / `--allow-remote-mcp` |
| `/mcp` Host allow-list (DNS-rebinding defence) | `app.example.com` is not `localhost:8766` | same flag; the proxy's `Host` is accepted |
| Live-view Host allow-list | same as above | `allowed_hosts` (e.g. `app.onrender.com`) |
| Live-view Origin check (CSRF) | the browser sends `https://app.example.com` | `allowed_origins` |

`allow_remote_mcp` **does not** disable authentication: the bearer token is still
required, and requests carrying an `Origin` header are still rejected, so a web page
cannot drive the endpoint (DNS-rebinding / drive-by attacks). It is a human-only
configuration switch, never something the agent can turn on.

> `allow_remote_mcp` requires the **shared port** (`port == mcp_port`): a single
> listener serves the live view and `/mcp`, which is what a proxy can expose. On the
> default two-port layout `/mcp` binds `127.0.0.1` and is unreachable from outside.

## Checklist

1. One port: `port` == `mcp_port`, `transport: streamable-http`.
2. The app speaks **plain HTTP** to the proxy: `insecure_http_remote: true`
   (`--insecure-http-remote`). TLS is terminated at the proxy, not in the app.
3. A fixed bearer token: `MBA_TOKEN=<long random>` (or `persist_token` for the live-view
   token; the MCP token comes from `MBA_TOKEN`).
4. `allow_remote_mcp: true` (`--allow-remote-mcp`).
5. Live view: `allowed_hosts: [app.example.com]` and
   `allowed_origins: [https://app.example.com]`.
6. Do **not** install `external-access` on a public deployment: it removes the bearer
   token, and startup then refuses `allow_remote_mcp` unless you also set
   `allow_open_shared_mcp` (which accepts an openly driveable browser).

## Render (Docker)

Render gives you `$PORT`, `$RENDER_EXTERNAL_HOSTNAME`, and optionally a persistent disk.
The official Playwright image already contains Chromium and its system libraries.

```dockerfile
FROM mcr.microsoft.com/playwright/python:v1.49.1-noble

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

ENV MBA_HOME=/data

# Render sends plain HTTP to $PORT; TLS ends at the proxy. The shared port serves
# both the live view and /mcp. Both forwarded Host/Origin are the public hostname.
CMD ["sh", "-c", "MBA_ALLOWED_ORIGINS=\"https://${RENDER_EXTERNAL_HOSTNAME}\" \
mcp-browser-agent serve \
  --host 0.0.0.0 --port ${PORT:-10000} --mcp-port ${PORT:-10000} \
  --transport streamable-http --insecure-http-remote --allow-remote-mcp --persist-token \
  --allowed-host ${RENDER_EXTERNAL_HOSTNAME}"]
```

- Service type: **Web Service** (Docker), health check path `/healthz` (no auth).
- Environment: `MBA_TOKEN` = a long random secret; `MBA_HOME=/data` is set in the image.
- Add a disk mounted at `/data` if you want the browser profile, uploads and audit log to
  survive deploys. Without it they are recreated on every deploy (the sandbox is
  isolated either way; the agent has no access to the host).
- Free instances sleep when idle; the browser session ends, but the bearer token and the
  MCP URL stay the same.

MCP client (e.g. OpenCode):

```jsonc
"agent-browser": {
  "type": "remote",
  "url": "https://app.example.com/mcp",
  "oauth": false,
  "headers": { "Authorization": "Bearer {env:MBA_TOKEN}" }
}
```

Live view: `https://app.example.com/#token=<token>` — the token is printed on startup
(also in `<MBA_HOME>/agent.log`); it is sent in the URL fragment, never to the server.

## nginx / Caddy on the same host

If the proxy runs on the same machine, its connections arrive from `127.0.0.1` and
`allow_remote_mcp` is not needed — only the forwarded Host matters:

```nginx
location /mcp {
    proxy_pass http://127.0.0.1:8765;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_buffering off;          # streamable HTTP: no response buffering
    proxy_read_timeout 1h;        # long-lived MCP stream
}
```

Then `allowed_hosts: [example.com]` is enough. Use `allow_remote_mcp` when the proxy
runs in another container/host and therefore is not loopback.

## Security notes

- Keep the bearer token secret; rotate `MBA_TOKEN` if it leaks. Prefer SAFE mode; FULL
  CONTROL is a separate human-installed add-on.
- `allow_remote_mcp` keeps the `Origin` rejection, so only non-browser clients with the
  token can call `/mcp`. Never add an `Origin` to the allow-list for `/mcp`.
- The Host check is relaxed only for this explicit opt-in; DNS-rebinding requests from a
  browser are still rejected by the `Origin` rule.
- The live view keeps its authentication, Host/Origin checks and rate limit. Do not
  disable them to "make it load".

Covered by `tests/test_shared_port.py::test_remote_mcp_guard_for_reverse_proxy` and the
interlock assertions in `test_shared_port_detection_and_open_access_interlock`.
