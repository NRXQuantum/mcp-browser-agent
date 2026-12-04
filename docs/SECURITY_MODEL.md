# Security model & threat model

## Assets
The user's real browser profile, cookies, passwords, files, LAN/cloud-metadata endpoints, and the control channel (live view / MCP).

## Adversaries
1. **A malicious or compromised web page** (prompt injection, drive-by download, XSS against the live view, redirects to internal IPs, browser exploit attempts).
2. **A misbehaving or manipulated agent** (asks for things it should not, loops, tries to widen its own permissions).
3. **A network attacker / other local website** (CSRF, cross-site WebSocket hijack, DNS rebinding against the live view, token sniffing).

## Defence in depth (all deny-by-default)
| Layer | Control | Test |
|---|---|---|
| Isolation | Fresh incognito-style context per run; named profiles live under the app data dir, never the user's profile. `--cdp-url` always creates a *new* context. No extensions, sync, password store; permissions (camera, geolocation, notifications…) denied; service workers blocked | e2e |
| URL guard | Only http(s) for navigation; `file:` `chrome:` `devtools:` `view-source:` `javascript:` `data:` `ftp:` blocked; embedded credentials blocked; decimal/hex/octal IP spellings normalised; every resolved address must be globally routable; loopback only with `allow_localhost`; metadata & the server's own ports always blocked | `test_blocked_urls` (26 cases) |
| Request guard | *Every* request (sub-resources, iframes, WebSockets) is intercepted. Redirects are fetched with `max_redirects=0` and each `Location` is re-validated (Playwright does not re-route redirect hops). Failure ⇒ abort (fail closed). Browser is reset to `about:blank` if it ever sits on a forbidden scheme | `test_redirect_to_own_control_port_blocked` |
| Domain policy | SAFE: unknown top-level domain ⇒ human approval (allow once / always / deny). FULL CONTROL: only inside the scope chosen when enabling | e2e |
| Permission modes | SAFE asks for high/critical tools, password & payment fields, login-form submits, sensitive-category sites, downloads. FULL CONTROL asks nothing but keeps all hard guards, audit, kill switch, auth | e2e + web tests |
| Tools | Non-core tools off by default; each has scope, risk, security note. Plugins hash-approved by the human only. No shell/exec tool exists; uploads only from the sandbox uploads dir; cookie import/export only inside the sandbox | plugin + e2e tests |
| Untrusted content | Page-derived output is control-char-stripped, fenced with a random nonce, scanned for injection phrases and truncated. Page text can never change mode: the mode API is reachable only through the authenticated live view and requires a typed confirmation phrase plus the `full-control` add-on | `test_prompt_injection…` |
| Add-ons & tunnels | Capability switches only a human can install (CLI, authenticated live view with a typed phrase, config/env). No agent tool can list, install or toggle them. The MCP tunnel publishes only `/mcp`; the live-view tunnel is a separate opt-in that keeps sign-in, Host/Origin checks (its public Origin is accepted only while running) and rate limiting. Token-free MCP still enforces Host, rejects browser Origins and keeps the live view authenticated | `tests/test_addons.py` |
| Secrets | Password/payment values never returned by `snapshot`; typed text into such fields is masked in audit & live view (and masked *before* classification, found by a test); keys/tokens/cookies redacted in the audit log; user takeover keystrokes are never logged; `type_secret` reads `MBA_SECRET_*` env vars so the model never sees them | `test_safe_mode_password…` |
| Downloads | Sandbox dir, 0600, no exec bit, extension + double-extension + magic-byte blocking, size cap, redirects re-validated; browser-initiated downloads need approval in SAFE mode | e2e |
| Control channel | Binds 127.0.0.1; non-loopback ⇒ forced TLS (self-signed generated) unless `--insecure-http-remote`; random 256-bit token (URL fragment ⇒ HttpOnly SameSite=Strict cookie), optional password; Host allow-list (DNS rebinding); Origin check on every POST/WebSocket (CSRF/CSWSH); JSON-only; no CORS; strict CSP (no inline script), frame-ancestors none; per-IP rate limit and login lockout; MCP HTTP transport needs bearer token, loopback only | `tests/test_web.py`, `test_mcp_protocol.py` |
| Accountability | Hash-chained JSONL audit log (0600) of every call, approval, mode change, login, blocked request; `mcp-browser-agent audit verify` detects edits. Kill switch (STOP) cancels in-flight calls and denies pending approvals; Pause; Take over | unit + e2e |

## Known limitations (read these)
* **No safeguard is perfect.** A Chromium zero-day can still compromise the *browser process*. Mitigations: sandboxed ephemeral profile, keep Chromium updated (`playwright install chromium` regularly), run the server as a non-root user (as root we must pass `--no-sandbox`; an audit warning is logged), preferably in a container/VM, and don't browse hostile sites with FULL CONTROL.
* **DNS rebinding / TOCTOU**: we resolve and check a host, but Chromium/Playwright resolve again when connecting. A rebinding attacker could race this. Use a network-level egress policy for hard guarantees.
* **Streamed media** (`<video>`/`<audio>` requests) are not buffered, so redirects on those requests are not re-validated.
* **evaluate_js guard** is a pattern denylist (speed bump), not a sandbox; the tool is opt-in, `critical`, approval-gated.
* **Prompt-injection defences reduce, not eliminate, risk.** Keep a human watching.
* **Plugins are trusted code** once approved.
* **Add-ons widen the attack surface.** `external-access` makes the MCP URL a password; anyone with it can drive the browser (SAFE mode still asks you before sensitive actions). A public live-view tunnel exposes the control channel to the internet, protected only by the token/password and the web defences above. Prefer loopback + SSH; stop tunnels when done. Cloudflare quick-tunnel URLs are ephemeral and public.
* Tested on Linux CI and Android/Termux aarch64 in this audit; macOS/Windows were not run manually (see `docs/COMPATIBILITY.md`).
* "Refuse harmful actions" is best-effort (URL/scheme/internal-network blocks, executable blocking, injection flags, no exploit tooling); it cannot detect all malicious intent.
* Approvals are answered in the live view only (no terminal prompt), and unanswered requests are denied after `approval_timeout`.

## Safe configuration summary
Keep `mode: safe`; bind `127.0.0.1`; reach remote machines via `ssh -L 8765:127.0.0.1:8765 host`; leave `allow_localhost: false` unless you need dev servers; enable only the tool groups you need; prefer ephemeral profiles (the Termux launcher keeps a persistent profile for bot-check consistency — use `--fresh-profile` to reset it); set `MBA_PASSWORD` if others share the machine; review `audit.jsonl`.
