"""Hybrid automation tools: batch ``act``, ``verify`` assertions, macro export, table extraction.

Ideas adapted from adityasasidhar/browsercontrol (MIT, (c) 2026 Aditya Sasidhar): the batching
``act`` tool, ``verify`` (PASS/FAIL checks that become ``expect()`` lines) and ``export_test``
codegen, and structured table extraction. The code here is an independent implementation that
goes through THIS project's security pipeline: every ``act`` step is dispatched through
``Runtime.call``, so each step keeps its own guard, approval, audit entry, rate-limit slot,
kill-switch and pause/take-over handling.
"""
import csv
import io
import json
import re
from typing import Any

from ..plugins import tool
from ..runtime import ToolError

# Tools a batch may run. Deliberately excludes navigation-by-search, downloads, uploads, JS evaluation,
# cookies, tab-closing of other tools and anything that changes tool/mode policy; act cannot nest.
ACT_TOOLS = {"navigate", "click", "click_el", "type_text", "type_multiline", "type_secret", "press_key",
             "scroll", "hover", "go_back", "go_forward", "reload", "wait_for", "wait_until", "select_option",
             "set_checkbox", "clear_field", "new_tab", "switch_tab", "verify"}
MAX_STEPS = 25


def _normalise_step(step: Any, i: int) -> tuple[str, dict]:
    if not isinstance(step, dict):
        raise ToolError(f"step {i} must be an object like {{\"tool\": \"click_el\", \"args\": {{...}}}}")
    step = dict(step)
    name = step.pop("tool", None) or step.pop("action", None)
    args = step.pop("args", None)
    if args is None:
        args = step                      # flat form: {"tool": "navigate", "url": "..."}
    if not isinstance(args, dict) or not isinstance(name, str):
        raise ToolError(f"step {i}: needs a 'tool' name and an 'args' object")
    if name not in ACT_TOOLS:
        raise ToolError(f"step {i}: tool {name!r} cannot run inside act (allowed: {', '.join(sorted(ACT_TOOLS))})")
    return name, args


def _to_regex(pattern: str) -> str:
    """Plain substring, glob (* ?) or 're:<regex>' -> a regex string."""
    if pattern.startswith("re:"):
        return pattern[3:]
    if "*" in pattern or "?" in pattern:
        return "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.escape(pattern)


@tool(group="automation", scope="browser.interact", risk="medium", timeout=240,
      security="Runs up to 25 allow-listed tools, each dispatched through the normal runtime pipeline (URL guard, "
               "SAFE approvals, audit, rate limit, kill switch). Cannot nest, download, upload or run JS.")
async def act(ctx, steps: list[dict], stop_on_error: bool = True) -> str:
    """Run several steps in ONE call. Each step: {"tool": "click_el", "args": {"label": "Save"}}.
    Allowed: navigate, click, click_el, type_text, type_multiline, type_secret, press_key, scroll, hover, go_back,
    go_forward, reload, wait_for, wait_until, select_option, set_checkbox, clear_field, new_tab, switch_tab, verify.
    Refs from one snapshot stay valid only until the page changes, so prefer click_el/selectors for later steps."""
    if not steps:
        raise ToolError("steps is empty")
    if len(steps) > MAX_STEPS:
        raise ToolError(f"at most {MAX_STEPS} steps per act call")
    plan = [_normalise_step(s, i) for i, s in enumerate(steps, 1)]
    if any(n == "type_secret" for n, _ in plan):
        ctx.mark_secret("steps")          # never echo a batch that references secrets in logs/live view
    reg = ctx.rt.registry
    lines, failed = [], 0
    ran = 0
    for i, (name, args) in enumerate(plan, 1):
        ran += 1
        spec = reg.specs.get(name)
        if spec is None:
            lines.append(f"{i}. FAILED {name}: unknown tool")
            failed += 1
        else:
            try:
                res = await ctx.rt.call(spec, args)
                text = res if isinstance(res, str) else json.dumps(res, default=str)
                lines.append(f"{i}. ok {name}: {text[:300]}")
                continue
            except Exception as e:       # ToolError from the runtime: denied / blocked / killed / failed
                lines.append(f"{i}. FAILED {name}: {str(e)[:300]}")
                failed += 1
        if stop_on_error:
            if len(plan) > i:
                lines.append(f"... {len(plan) - i} remaining step(s) skipped")
            break
    return ctx.wrap(f"Ran {ran} of {len(plan)} step(s), {failed} failed.\n" + "\n".join(lines), "act")


@tool(group="automation", scope="browser.read",
      security="Read-only check. Passing checks are recorded (in memory) so macro_export can emit expect() lines.")
async def verify(ctx, text: str = "", url: str = "", title: str = "", selector: str = "", count: int = -1,
                 present: bool = True) -> str:
    """Assert something about the page; returns 'PASS: ...' or 'FAIL: ...' (does not raise).
    Give exactly one of: text (visible text; present=False means it must be absent), url (substring, glob or
    're:<regex>'), title (same pattern rules), selector with count (exact number of matches)."""
    given = [n for n, v in (("text", text), ("url", url), ("title", title)) if v] + (["selector"] if selector else [])
    if len(given) != 1:
        raise ToolError("give exactly one of text, url, title, selector")
    page = await ctx.page()
    rec = ctx.rt.recorder
    if text:
        loc = page.get_by_text(text)
        found = bool(await loc.evaluate_all(
            "els => els.some(e => { const s = getComputedStyle(e); const r = e.getBoundingClientRect();"
            " return s.visibility !== 'hidden' && !!(r.width || r.height); })"))
        ok = found == present
        if ok:
            rec.add_assert("assert_text", text=text, present=present)
        return f"{'PASS' if ok else 'FAIL'}: text {text!r} is {'visible' if found else 'not visible'}"
    if url:
        ok = re.search(_to_regex(url), page.url) is not None
        if ok:
            rec.add_assert("assert_url", regex=_to_regex(url))
        from ..audit import redact_url
        return f"{'PASS' if ok else 'FAIL'}: URL {redact_url(page.url)} {'matches' if ok else 'does not match'} {url!r}"
    if title:
        t = await page.title()
        ok = re.search(_to_regex(title), t) is not None
        if ok:
            rec.add_assert("assert_title", regex=_to_regex(title))
        return f"{'PASS' if ok else 'FAIL'}: title {ctx.wrap(t, 'title')} {'matches' if ok else 'does not match'} {title!r}"
    if count < 0:
        raise ToolError("selector needs count >= 0")
    n = await page.locator(selector).count()
    ok = n == count
    if ok:
        rec.add_assert("assert_count", selector=selector, count=count)
    return f"{'PASS' if ok else 'FAIL'}: {n} element(s) match {selector!r}, expected {count}"


@tool(group="automation", scope="browser.read", security="Returns the in-memory list of recorded successful steps (args only; secrets masked).")
async def macro_status(ctx) -> str:
    """How many steps the macro recorder holds, and the last few."""
    ev = ctx.rt.recorder.events
    tail = [f"{e['ts']:>7}s {e['tool']} {json.dumps({k: ('***' if isinstance(v, dict) else v) for k, v in e['args'].items()}, default=str)[:140]}"
            for e in ev[-10:]]
    return ctx.wrap(f"{len(ev)} recorded step(s).\n" + "\n".join(tail), "macro")


@tool(group="automation", scope="files.write", risk="medium",
      security="Generates a Playwright script from steps that already SUCCEEDED. Secrets become REPLAY_SECRET_n env vars; nothing "
               "executes. If save_as is set the script is written to the sandbox data dir (0600, never overwrites).")
async def macro_export(ctx, style: str = "script", start_url: str = "", save_as: str = "") -> str:
    """Turn the session so far into a replayable Playwright (python) script or pytest test. style: script|pytest."""
    if style not in ("script", "pytest"):
        raise ToolError("style must be 'script' or 'pytest'")
    if start_url and not start_url.startswith(("http://", "https://")):
        raise ToolError("start_url must be an http(s) URL")
    code = ctx.rt.recorder.to_python(style, start_url)
    if not save_as:
        return ctx.wrap(code, "macro")
    from .. import files
    d = ctx.settings.data_dir / "macros"
    d.mkdir(parents=True, exist_ok=True)
    name = files.safe_filename(save_as)
    if not name.endswith(".py"):
        name += ".py"
    dest = files.unique_path(d, name)
    files.write_private(dest, code.encode())
    return f"Saved {len(ctx.rt.recorder.events)} step(s) to {dest}"


@tool(group="automation", scope="browser.interact", security="Clears the in-memory macro recorder only.")
async def macro_clear(ctx) -> str:
    """Forget all recorded steps and start a new macro."""
    n = len(ctx.rt.recorder.events)
    ctx.rt.recorder.clear()
    return f"Cleared {n} step(s)."


_TABLE_JS = r"""([sel, idx]) => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const tables = [...document.querySelectorAll(sel)];
  if (idx < 1 || idx > tables.length) return {count: tables.length};
  const t = tables[idx - 1];
  let rows;
  if (t.tagName === 'TABLE') rows = [...t.rows].map(r => [...r.cells].flatMap(c => Array(Math.min(c.colSpan || 1, 30)).fill(clean(c.innerText))));
  else rows = [...t.querySelectorAll('[role=row]')].map(r => [...r.querySelectorAll('[role=cell],[role=gridcell],[role=columnheader],[role=rowheader]')].map(c => clean(c.innerText)));
  rows = rows.filter(r => r.length);
  const hasHead = t.tagName === 'TABLE' ? !!(t.tHead || (t.rows[0] && [...t.rows[0].cells].every(c => c.tagName === 'TH'))) : !!t.querySelector('[role=columnheader]');
  return {count: tables.length, headers: hasHead && rows.length ? rows[0] : [], rows: hasHead ? rows.slice(1) : rows};
}"""


@tool(group="automation", scope="browser.read", security="Read-only DOM extraction; output is page-controlled so it is fenced as untrusted.")
async def extract_table(ctx, index: int = 1, selector: str = "table, [role=table], [role=grid]",
                        format: str = "markdown", max_rows: int = 200) -> str:
    """Extract the Nth table on the page (HTML or ARIA) as markdown, csv or json."""
    if format not in ("markdown", "csv", "json"):
        raise ToolError("format must be markdown, csv or json")
    page = await ctx.page()
    d = await page.evaluate(_TABLE_JS, [selector, index])
    if "rows" not in d:
        raise ToolError(f"table {index} not found; page has {d['count']} matching table(s)")
    headers, rows = d["headers"], d["rows"][:max(1, min(max_rows, 1000))]
    if format == "json":
        if headers:
            width = max([len(headers)] + [len(r) for r in rows] or [0])
            keys, seen = [], {}
            for i in range(width):
                base = (headers[i] if i < len(headers) else "") or f"col{i + 1}"
                seen[base] = seen.get(base, 0) + 1
                keys.append(base if seen[base] == 1 else f"{base}_{seen[base]}")
            out = json.dumps([{k: (r[i] if i < len(r) else "") for i, k in enumerate(keys)} for r in rows],
                             ensure_ascii=False)
        else:
            out = json.dumps(rows, ensure_ascii=False)
    elif format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        if headers:
            w.writerow(headers)
        w.writerows(rows)
        out = buf.getvalue()
    else:
        width = max([len(headers)] + [len(r) for r in rows] or [0])
        pad = lambda r: [c.replace("|", "\\|") for c in r] + [""] * (width - len(r))   # noqa: E731
        head = headers or [f"col{i + 1}" for i in range(width)]
        out = ("\n".join(["| " + " | ".join(pad(head)) + " |", "|" + "---|" * width]
                         + ["| " + " | ".join(pad(r)) + " |" for r in rows]) if width else "(empty table)")
    return ctx.wrap(f"{len(d['rows'])} row(s), table {index} of {d['count']}\n{out}", "table")
