"""Session recorder + Playwright script generator (hybrid feature).

Idea inspired by browsercontrol's ``codegen`` (adityasasidhar/browsercontrol, MIT): turn what
the agent just did into a replayable script. This implementation is independent and fits this
project's security model:

* it hooks the single runtime choke-point (``Runtime.call``) and only records calls that
  SUCCEEDED, so a refused/denied action never ends up in a script;
* snapshot refs (``ref="12"``) mean nothing after a reload, so at record time the target element
  is described by stable locator candidates (test id, role+name, label, placeholder, text, id,
  CSS) and the best one is emitted;
* secrets are never written: masked ``text`` and ``type_secret`` become environment variables
  (``REPLAY_SECRET_n``) in the generated script;
* the log is in memory only, capped, and cleared with ``macro_clear``.
"""
from __future__ import annotations

import json
import time
from typing import Any

from .audit import redact_url

MAX_EVENTS = 500
RECORDED = {"navigate", "click", "click_el", "type_text", "type_multiline", "press_key", "scroll",
            "hover", "go_back", "go_forward", "reload", "wait_for", "wait_until", "select_option",
            "set_checkbox", "clear_field", "type_secret", "new_tab", "switch_tab", "close_tab"}
REF_TOOLS = {"click", "type_text", "type_multiline", "hover", "select_option", "set_checkbox",
             "clear_field", "type_secret"}

# Runs on the element a snapshot ref points at; returns locator candidates, best first.
DESCRIBE_JS = r"""el => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const tag = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
  const implicit = () => {
    if (tag === 'a' && el.hasAttribute('href')) return 'link';
    if (tag === 'button') return 'button';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag !== 'input') return '';
    if (['button','submit','reset','image'].includes(type)) return 'button';
    if (['checkbox','radio'].includes(type)) return type;
    if (type === 'search') return 'searchbox';
    if (['','text','email','tel','url'].includes(type)) return 'textbox';
    return '';
  };
  const role = (el.getAttribute('role') || '').split(' ')[0] || implicit();
  const label = clean(el.getAttribute('aria-label') || (el.labels && el.labels[0] ? el.labels[0].innerText : '')).slice(0, 100);
  const text = clean(el.innerText || (type === 'password' ? '' : el.value || '')).slice(0, 60);
  // An input's current value is never an accessible name (it can be a password/OTP/token).
  const name = label || (['a','button','summary'].includes(tag) ? text : '');
  const q = s => JSON.stringify(s);
  const c = [];
  const tid = el.getAttribute('data-testid') || el.getAttribute('data-test-id');
  if (tid) c.push(`page.get_by_test_id(${q(tid)})`);
  if (role && name) c.push(`page.get_by_role(${q(role)}, name=${q(name)}, exact=True)`);
  if (label) c.push(`page.get_by_label(${q(label)}, exact=True)`);
  if (el.placeholder) c.push(`page.get_by_placeholder(${q(clean(el.placeholder).slice(0, 100))}, exact=True)`);
  if (text && ['a','button','summary'].includes(tag)) c.push(`page.get_by_text(${q(text)}, exact=True)`);
  if (el.id && /^[A-Za-z][\w-]*$/.test(el.id)) c.push(`page.locator(${q('#' + el.id)})`);
  if (el.name) c.push(`page.locator(${q(tag + '[name="' + el.name + '"]')})`);
  c.push(`page.locator(${q(tag)}).first`);
  return {candidates: c, password: type === 'password'};
}"""


class Recorder:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.enabled = True
        self.started = time.time()

    def clear(self) -> None:
        self.events.clear()
        self.started = time.time()

    async def describe(self, rt, spec, kwargs) -> dict | None:
        """Best-effort element description BEFORE the tool runs (never raises)."""
        if not self.enabled or spec.name not in REF_TOOLS or not kwargs.get("ref"):
            return None
        try:
            page = await rt.browser.active_page()
            ref = str(kwargs["ref"])
            if not ref.isdigit():
                return None
            return await page.locator(f'[data-mba-ref="{ref}"]').first.evaluate(DESCRIBE_JS, timeout=1500)
        except Exception:
            return None

    def add(self, spec, kwargs: dict, secret_args: set[str], desc: dict | None) -> None:
        if not self.enabled or spec.name not in RECORDED:
            return
        args = {k: v for k, v in kwargs.items() if v not in ("", None, -1)}
        for k in secret_args:
            if k in args:
                args[k] = {"__secret__": True}   # never retain a secret value in memory or macro_status
        if spec.name == "navigate" and isinstance(args.get("url"), str):
            args["url"] = redact_url(args["url"])   # no tokens/passwords in the in-memory log or exported script
        self.events.append({"tool": spec.name, "args": args, "desc": desc, "ts": round(time.time() - self.started, 2)})
        del self.events[:-MAX_EVENTS]

    def add_assert(self, kind: str, **args: Any) -> None:
        """Record a PASSING verify() check; it becomes an expect() line in the exported script."""
        if self.enabled:
            self.events.append({"tool": kind, "args": args, "desc": None, "ts": round(time.time() - self.started, 2)})
            del self.events[:-MAX_EVENTS]

    # -- rendering ---------------------------------------------------------------------------
    def to_python(self, style: str = "script", start_url: str = "") -> str:
        body, secrets = self._body()
        if style == "pytest":
            head = ["import os", "import re", "from playwright.sync_api import Page, expect", "", "", "def test_recorded_flow(page: Page):"]
            ind = "    "
        else:
            head = ["import os", "import re", "from playwright.sync_api import expect, sync_playwright", "", "",
                    "def run(playwright):",
                    "    browser = playwright.chromium.launch(headless=False)",
                    "    context = browser.new_context()",
                    "    page = context.new_page()"]
            ind = "    "
        lines = ["# Generated by mcp-browser-agent (macro recorder). Review before running.",
                 f"# {len(self.events)} recorded step(s)."]
        for i, name in enumerate(secrets, 1):
            lines.append(f"# secret {i}: set env var {name} before running")
        lines += head
        if start_url:
            body.insert(0, f"page.goto({json.dumps(redact_url(start_url))})")
        lines += [ind + b for b in (body or ["pass"])]
        if style != "pytest":
            lines += ["    context.close()", "    browser.close()", "", "", "with sync_playwright() as p:", "    run(p)"]
        return "\n".join(lines) + "\n"

    def _loc(self, ev: dict) -> str:
        a, d = ev["args"], ev.get("desc")
        if a.get("selector"):
            return f"page.locator({json.dumps(a['selector'])}).first"
        if d and d.get("candidates"):
            return d["candidates"][0]
        if a.get("ref"):
            return f'page.locator("[data-mba-ref=\\"{a["ref"]}\\"]")'
        return "page.locator('body')"

    def _todo(self, ev: dict) -> list[str]:
        """A ref that could not be described cannot be replayed reliably: say so, don't hide it."""
        a, d = ev["args"], ev.get("desc")
        if a.get("ref") and not a.get("selector") and not (d and d.get("candidates")):
            return [f'# TODO: ref {a["ref"]} was not describable; replace the next locator with a stable one']
        return []

    def _body(self) -> tuple[list[str], list[str]]:
        out: list[str] = []
        secrets: list[str] = []
        q = json.dumps

        def secret_env() -> str:
            name = f"REPLAY_SECRET_{len(secrets) + 1}"
            secrets.append(name)
            return f'os.environ[{q(name)}]'

        for ev in self.events:
            t, a = ev["tool"], ev["args"]
            out.extend(self._todo(ev))
            if t == "navigate":
                url = a["url"] if "://" in a["url"] or a["url"].startswith("about:") else "https://" + a["url"]
                out.append(f"page.goto({q(url)})")
            elif t == "click":
                if a.get("ref") or a.get("selector"):
                    opts = []
                    if a.get("button", "left") != "left":
                        opts.append(f"button={q(a['button'])}")
                    if a.get("double"):
                        opts.append("click_count=2")
                    out.append(f"{self._loc(ev)}.click({', '.join(opts)})")
                else:
                    out.append(f"page.mouse.click({a.get('x', 0)}, {a.get('y', 0)})")
            elif t == "click_el":
                if a.get("selector"):
                    loc = f"page.locator({q(a['selector'])}).first"
                elif a.get("role"):
                    loc = f"page.get_by_role({q(a['role'])}, name={q(a.get('label', ''))}, exact={bool(a.get('exact', True))})"
                    loc += f".nth({a['nth']})" if a.get("nth") else ".first"
                else:
                    loc = f"page.get_by_text({q(a.get('label', ''))}, exact={bool(a.get('exact', True))})"
                    loc += f".nth({a['nth']})" if a.get("nth") else ".first"
                if a.get("within"):
                    loc = loc.replace("page.", f"page.locator({q(a['within'])}).first.", 1)
                out.append(f"{loc}.click({'click_count=2' if a.get('double') else ''})")
            elif t in ("type_text", "type_multiline"):
                val = secret_env() if isinstance(a.get("text"), dict) else q(a.get("text", ""))
                if a.get("ref") or a.get("selector"):
                    out.append(f"{self._loc(ev)}.fill({val})")
                else:
                    out.append(f"page.keyboard.type({val})")
                if a.get("submit"):
                    out.append('page.keyboard.press("Enter")')
            elif t == "type_secret":
                out.append(f"{self._loc(ev)}.fill({secret_env()})")
                if a.get("submit"):
                    out.append('page.keyboard.press("Enter")')
            elif t == "press_key":
                out.append(f"page.keyboard.press({q(a['key'])})")
            elif t == "scroll":
                d, n = a.get("direction", "down"), a.get("amount", 600)
                js = {"top": "window.scrollTo(0, 0)", "bottom": "window.scrollTo(0, document.documentElement.scrollHeight)",
                      "up": f"window.scrollBy(0, -{n})", "down": f"window.scrollBy(0, {n})",
                      "left": f"window.scrollBy(-{n}, 0)", "right": f"window.scrollBy({n}, 0)"}[d]
                out.append(f"page.evaluate({q(js)})")
            elif t == "hover":
                out.append(f"{self._loc(ev)}.hover()")
            elif t == "go_back":
                out.append("page.go_back()")
            elif t == "go_forward":
                out.append("page.go_forward()")
            elif t == "reload":
                out.append("page.reload()")
            elif t == "wait_for":
                if a.get("selector"):
                    out.append(f"page.locator({q(a['selector'])}).first.wait_for()")
                if a.get("text"):
                    out.append(f"page.get_by_text({q(a['text'])}).first.wait_for()")
                if a.get("state"):
                    out.append(f"page.wait_for_load_state({q(a['state'])})")
                if a.get("seconds"):
                    out.append(f"page.wait_for_timeout({int(float(a['seconds']) * 1000)})")
            elif t == "wait_until":
                if a.get("selector"):
                    out.append(f"page.locator({q(a['selector'])}).first.wait_for(state=\"visible\")")
                if a.get("text"):
                    out.append(f"page.get_by_text({q(a['text'])}).first.wait_for()")
                if a.get("url_contains"):
                    out.append(f"page.wait_for_url(lambda u: {q(a['url_contains'])} in u)")
            elif t == "select_option":
                key = "label" if a.get("label") else "value"
                out.append(f"{self._loc(ev)}.select_option({key}={q(a.get(key, ''))})")
            elif t == "set_checkbox":
                out.append(f"{self._loc(ev)}.set_checked({bool(a.get('checked', True))})")
            elif t == "clear_field":
                out.append(f'{self._loc(ev)}.fill("")')
            elif t == "assert_text":
                out.append(f"expect(page.get_by_text({q(a['text'])}).first).to_be_visible()" if a.get("present", True)
                           else f"expect(page.get_by_text({q(a['text'])})).to_have_count(0)")
            elif t == "assert_url":
                out.append(f"expect(page).to_have_url(re.compile({q(a['regex'])}))")
            elif t == "assert_title":
                out.append(f"expect(page).to_have_title(re.compile({q(a['regex'])}))")
            elif t == "assert_count":
                out.append(f"expect(page.locator({q(a['selector'])})).to_have_count({int(a['count'])})")
            elif t in ("new_tab", "switch_tab", "close_tab"):
                out.append(f"# {t}({', '.join(f'{k}={v!r}' for k, v in a.items())}) - multi-tab flows need manual editing")
        return out, secrets
