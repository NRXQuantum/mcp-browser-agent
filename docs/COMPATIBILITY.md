# Platform compatibility

This file separates **verified** from **expected** support. Claims here reflect what was actually exercised, not what
the code might plausibly do.

## Verified by the audit run (2026-12-04)

Environment: Android/Termux (aarch64), Python 3.14.10, Chromium 158.0.8127.107 (system binary), Playwright 1.65.3,
Node 22, cloudflared installed on the device.

| Area | Result |
|---|---|
| Full pytest suite | **171 passed**, 0 failed |
| Real browser E2E (local fixture site) | PASS — approvals, FULL CONTROL, kill switch, takeover, downloads, uploads, redirects, prompt-injection fencing |
| Live-view Web UI in a real browser | PASS (frames over the authenticated WebSocket; a reconnect on a static page is seeded with a real screenshot, so it cannot get stuck on a white box) |
| Agent ergonomics (label/role click, `wait_until`, multiline typing, stale-ref healing, compact queries/digest, dialog scoping, blank/login guard, upload verification) | PASS (`tests/test_ux_tools.py`; a stale ref is re-attached only on a unique signature, never guessed) |
| Touch / click / drag / long-press / mouse down-up / focus keyboard | PASS (`tests/test_touch.py`) |
| Token-free MCP over HTTP | PASS |
| Cloudflare quick tunnel, **MCP** | PASS over the real public URL: token-free MCP `initialize` returned 200; browser-like `Origin` was rejected |
| Cloudflare quick tunnel, **live view (opt-in)** | PASS over the real public URL: login page 200, unauthenticated state 401, login with the tunnel's public Origin 200, authenticated state 200, forged Origin 403 |
| Tunnel command follows the configured port | PASS (MCP `--mcp-port`, live view `--port`; covered for several ports) |
| Shared live-view + MCP port | PASS (`port == mcp_port`: one listener, live view `/`, MCP `/mcp`, bearer/Host/Origin checks, token-free + live-tunnel interlock; `tests/test_shared_port.py`) |
| Reverse-proxy MCP (`allow_remote_mcp`) | PASS locally: a forwarded public `Host` with the bearer token gets 200, missing/wrong token 401, browser `Origin` 401; the MCP SDK's own rebinding check is handed to the guard. Not exercised on a hosted platform (no Render account in this audit) |
| Termux installer → launcher add-on/tunnel hand-off | PASS (`--addons`/`--tunnel`/`--tunnel-live` reach `termux-run.sh`) |
| Public tunnel URLs in the Termux launcher | PASS (public MCP and live-view URLs parsed from the agent log) |

Termux note: this host uses the native system Chromium. Playwright's bundled browser was not downloaded; the audit
pointed Playwright at the installed Chromium and ran the same suite, so the Python/browser code paths are real.

## Bot checks, CAPTCHAs and search engines

The compatibility patches were measured with a real headless Chromium 158 on this host:

| Check | Result |
|---|---|
| `bot.sannysoft.com` WebDriver / Chrome object / plugins / languages | PASS |
| `bot.sannysoft.com` WebGL vendor/renderer (headless SwiftShader hidden) | PASS |
| Client hints match the HTTP header | PASS — JS `navigator.userAgentData.brands` and `Sec-CH-UA` both say `Chromium`; the old "Google Chrome" rewrite made them disagree (measured with a local echo server) |
| Google search from this carrier IP | **Still `/sorry` "unusual traffic"** even with the patches; the IP/behaviour is the trigger, not a JS tell |
| DuckDuckGo / Brave / Bing search from the same IP | PASS (real results) |
| `search` and `navigate` fallback after a challenged search URL | PASS (unit/browser tests) |
| Agent pointer path (curved Bézier + Fitts's law, jitter, overshoot) | PASS (`test_human_mouse_path_is_curved_and_lands_exactly`); a straight, constant-speed line is itself a bot signal |
| Top-level safe re-fetch (used to validate redirect hops) | **Blocked by Fiverr/HUMAN and Facebook** — `route.fetch` sends no `Sec-Fetch-Mode/Dest/Site`; measured 403 (Fiverr) / **HTTP 400 + "Sorry, something went wrong"** (Facebook login, link clicks, JS navigations) from the re-fetch vs 200 on a real navigation, same browser/profile/IP, seconds apart |
| Automatic natural retry on a blocked safe re-fetch | PASS — drops the cookies the synthetic response set (PX `_pxhd`), restores the pre-navigation jar, retries once as a real navigation. Fiverr returned 200 + the full homepage; Facebook login returned 200 + the real login form (a hard reload of the error page proved the same). Covers PX/Cloudflare pages and a bare HTTP 400, for `goto` as well as link clicks/JS navigations. Tests: `test_natural_retry_when_safe_fetch_looks_automated`, `test_natural_retry_when_safe_fetch_gets_http_400`, `test_top_level_400_on_link_click_is_retried_natively` |
| Form POST / login submit | PASS — a non-idempotent top-level navigation is sent natively once, never replayed through `route.fetch`; replaying it without `Sec-Fetch-Mode` made Facebook drop the `cryptedUid` hand-off and the 2FA page showed "Sorry, something went wrong" (`test_form_post_navigation_is_not_replayed`) |
| Fiverr / HUMAN ("It needs a human touch") challenge page | **Detected** (`test_px_human_touch_page_is_detected`); after the natural retry a remaining challenge is handed to the human, never solved |
| Termux launcher WebGL (old `--disable-gpu --disable-software-rasterizer`) | **Broken** — WebGL1/2 returned `null` over CDP; fixed by enabling SwiftShader. HUMAN/PerimeterX uses WebGL, so this mattered |
| Persistent profile over CDP | PASS — the agent now adopts the launcher's default context (`--use-existing-context`) instead of an empty one, so cookies/clearance survive restarts |

Google's interstitial is a human-verification challenge, not a fingerprint bug: the project **does not solve or bypass
it**. `search_fallback` (default on) retries the same query on DuckDuckGo when a search URL lands on a challenge, and the
live view hands a non-search challenge to the human. A persistent profile (the Termux launcher's default) keeps
cookies/consent across runs; `--ephemeral` (or the launcher's `--fresh-profile`) returns to a throw-away profile.

## Credits and references

The Facebook fix was validated with our own local probes; these public sources independently corroborate that the
"Sorry, something went wrong" page is a rejection of non-browser request stacks, not a Facebook outage:

* Apify, *Social Media Scraping: How to Scrape 7 Platforms (2026)* — a plain HTTP request to a Facebook Page
  returned the 400 error page while a real browser loaded the page: <https://use-apify.com/blog/social-media-scraping-guide>
* Allscreenshots, *Kitesurf vs Playwright + Chromium: a 25-site screenshot benchmark* (2026) — the Puppeteer-based
  Kitesurf stack captured the same Facebook 400 error page, pointing at the request stack rather than a profile:
  <https://allscreenshots.com/blog/kitesurf-vs-playwright-chromium-benchmark>
* ntkhang03, *Login Facebook mbasic* gist (2024) — prior art for retrying a login when the response contains
  "Sorry, something went wrong."; we implement recovery at the browser route level and copied no code:
  <https://gist.github.com/ntkhang03/005663cbbd0306555174f63d64c537db>

The PerimeterX/Fiverr `Sec-Fetch-*` measurement, the POST replay finding (Facebook's `Missing cryptedUid`) and the
route-level retry are this project's own probes (`tests/test_browser_features.py`).

## Platform matrix

| Platform | Status | Notes |
|---|---|---|
| Linux x86_64 | **CI workflow configured, not run in this audit** | `.github/workflows/ci.yml` covers Ubuntu/macOS/Windows with Playwright Chromium; the same Python code was exercised on Android/Termux here |
| Android / Termux (aarch64) | **Verified manually** | This audit: native Chromium, full suite, real tunnel |
| Android / Termux (armv7) | **Previously smoke-tested** | Native installer/launcher on Android 7.1.2, 1 GB RAM + swap; full suite not run in this audit |
| macOS (x86_64/arm64) | **Code path + installer, not run here** | No macOS machine in this audit; unified Python code and installer syntax checked in CI |
| Windows 10/11 (x86_64) | **Code path + installer, not run here** | PowerShell installer and native-stderr handling; not manually executed in this audit |
| Other Linux architectures | **Untested** | cloudflared asset selection covers arm/386/amd64/arm64; browser may need a custom `browser_path` |

## Dependency versions

* Python ≥ 3.10 (`pyproject.toml`), tested on 3.14.
* Playwright ≥ 1.45; system Chromium can be used with `browser_path`/`MBA_BROWSER_PATH` or CDP.
* MCP Python SDK 1.30 in this audit.
* `cloudflared` latest official release; the quick-tunnel CLI flags used here are stable.

## Known limitations

* Headed mode and real-world sites were not part of this audit (no display; tests use local fixtures only).
* Cloudflare quick tunnels are ephemeral and depend on Cloudflare's service and your network's DNS. In this environment
  the system resolver did not resolve brand-new `*.trycloudflare.com` names immediately; verification used DNS-over-HTTPS
  plus `curl --resolve`, which confirms the tunnel itself. Normal networks usually resolve within seconds.
* The live-view tunnel is opt-in and still requires login. There is no built-in stable hostname or Cloudflare Access
  integration.
* No macOS/Windows runtime was available, so no manual claim is made beyond CI code-path coverage.
