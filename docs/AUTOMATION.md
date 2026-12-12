# Automation helpers: `act`, `verify`, macros and `extract_table`

These tools reduce round-trips for an agent without bypassing any security control.
Every action still goes through the normal runtime pipeline: URL guard, domain policy,
SAFE-mode approval, audit entry, rate limit, pause/take-over handling and the kill switch.

Credits: the *ideas* come from
[adityasasidhar/browsercontrol](https://github.com/adityasasidhar/browsercontrol)
(MIT, © 2026 Aditya Sasidhar) — batch `act`, `verify` assertions, action-log to
Playwright codegen, and structured table extraction. This is an independent
implementation for this project's architecture; no browsercontrol code was copied.
See `NOTICE` and the README credits.

## `act(steps, stop_on_error=True)`

Runs up to **25** steps in one MCP call. A step is an object with a tool name and its
arguments:

```json
{"tool": "act", "args": {"steps": [
  {"tool": "navigate", "args": {"url": "https://example.com"}},
  {"tool": "type_text", "args": {"selector": "#q", "text": "hello"}},
  {"tool": "click_el", "args": {"label": "Search"}},
  {"tool": "verify", "args": {"text": "Results"}}
]}}
```

The flat form (`{"tool": "navigate", "url": "..."}`) is also accepted.

**Allow-list only.** A batch may use: `navigate`, `click`, `click_el`, `type_text`,
`type_multiline`, `type_secret`, `press_key`, `scroll`, `hover`, `go_back`,
`go_forward`, `reload`, `wait_for`, `wait_until`, `select_option`, `set_checkbox`,
`clear_field`, `new_tab`, `switch_tab` and `verify`. It cannot nest `act`, run
JavaScript, download/upload, touch cookies or change tool/mode policy.

**Each step is a real tool call**, so it gets its own guard, approval and audit entry.
A denied or blocked step is reported as `FAILED`; with `stop_on_error=True` (default)
the remaining steps are skipped. Batches that mention `type_secret` are masked in the
audit log and live view.

**Refs age quickly.** Snapshot refs are valid only until the page changes. Prefer
`click_el` by label/role or a CSS selector for later steps in a batch.

## `verify(text|url|title|selector, count, present=True)`

A read-only assertion that returns `PASS: ...` or `FAIL: ...` instead of raising.
Give exactly one of `text`, `url`, `title`, or `selector` + `count`:

* `text` — visible text (`present=False` checks that it is absent);
* `url` / `title` — substring, glob (`*`, `?`) or `re:<regex>`;
* `selector` + `count` — exact number of matching elements.

Passing checks are remembered in memory and become `expect()` lines in
`macro_export`. A failed check never stops the agent by itself.

## Macro recorder: `macro_status`, `macro_export`, `macro_clear`

The recorder hooks the single runtime choke-point (`Runtime.call`) and records only
calls that **succeeded**, so a refused or denied action never ends up in a script.

* `macro_status` — how many steps are recorded and the last few (secrets masked).
* `macro_export(style="script"|"pytest", start_url="", save_as="")` — returns a
  Playwright Python script or a pytest test; with `save_as`, writes it to
  `<data_dir>/macros/` as a new `0600` file (never overwrites). Nothing is executed.
* `macro_clear` — forget the in-memory log and start a new macro.

**Stable locators.** Snapshot refs mean nothing after a reload. At record time the
target element is described first, and the exporter emits the best stable locator
candidate: `data-testid` → role + accessible name → label → placeholder → button/link
text → id → CSS. If the element cannot be described, the script contains a `TODO`
comment instead of a silent wrong locator.

**Secrets never reach the log.** Arguments marked secret (`type_text` on a
password/payment field, `type_secret`'s environment-variable name) are stored as a
masked marker, and `type_secret` becomes `REPLAY_SECRET_n` in the generated script.
Navigation URLs are redacted with the same query-key rules as the audit log, so
tokens/passwords do not leak into a macro. The log is in memory, capped at 500 events.
