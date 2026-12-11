import json
import re

from ..plugins import tool
from ..runtime import ToolError
from ..snapshot import SNAPSHOT_JS

BAD_JS = re.compile(r"\b(eval|importScripts|WebSocket|EventSource|sendBeacon|XMLHttpRequest)\b|new\s+Function|import\s*\(|chrome\.|__proto__|fetch\s*\(", re.I)


@tool(group="dom", scope="browser.read", security="Returns page-controlled data, fenced as untrusted.")
async def query_all(ctx, selector: str, limit: int = 30) -> str:
    """Text, tag and key attributes of elements matching a CSS selector."""
    page = await ctx.page()
    rows = await page.eval_on_selector_all(selector, """(els, n) => els.slice(0, n).map(e => ({tag: e.tagName.toLowerCase(),
        text: (e.innerText||'').trim().slice(0,120), id: e.id, cls: String(e.className).slice(0,60), href: e.href}))""", min(limit, 200))
    return ctx.wrap("\n".join(str(r) for r in rows) or "(no matches)", page.url)


@tool(group="dom", scope="browser.read",
      security="Page-controlled names/URLs only, fenced and truncated. Cheaper and safer than a screenshot.")
async def find_elements(ctx, role: str = "", name: str = "", limit: int = 20) -> str:
    """Compact list of interactive elements (ref/tag/role/name/rect) filtered by role and/or name.

    Examples: role="button", name="Save"; role="link", name="profile". Ref values work with
    click/type_text exactly like snapshot refs, so this is the low-token way to locate a control."""
    page = await ctx.page()
    d = await page.evaluate(SNAPSHOT_JS, 300)
    ctx.browser.remember_refs(page, d["els"])
    role_l, name_l = role.strip().lower(), name.strip().lower()
    rows = []
    for e in d["els"]:
        if role_l and role_l not in ((e.get("role") or "").lower(), (e.get("tag") or "").lower(),
                                     (e.get("type") or "").lower()):
            continue
        if name_l and name_l not in (e.get("name") or "").lower():
            continue
        rows.append({k: v for k, v in e.items()
                     if k in ("ref", "tag", "role", "type", "name", "id", "rect", "href",
                              "disabled", "checked", "sensitive") and v not in (None, "", [])})
        if len(rows) >= max(1, min(limit, 100)):
            break
    body = json.dumps(rows, ensure_ascii=False, separators=(",", ":")) if rows else "(no matches)"
    return f"url: {page.url}\n" + ctx.wrap(body, page.url)


# Marks only genuinely visible dialogs. Hidden/0x0 notification dialogs are ignored, so agents
# do not click inside the wrong one (a real Facebook failure: the first role=dialog was 0x0).
VISIBLE_DIALOGS_JS = """() => {
 const out=[];
 const seen=new Set();
 for (const el of document.querySelectorAll('[role=dialog],dialog,[aria-modal=true]')) {
  if (seen.has(el)) continue; seen.add(el);
  const r=el.getBoundingClientRect(), cs=getComputedStyle(el);
  if (r.width<40||r.height<40||cs.visibility==='hidden'||cs.display==='none'||cs.opacity==='0') continue;
  const n=out.length+1;
  el.setAttribute('data-mba-dialog', String(n));
  out.push({n, selector:`[data-mba-dialog="${n}"]`, tag:el.tagName.toLowerCase(),
   label:(el.getAttribute('aria-label')||'').slice(0,60),
   text:(el.innerText||'').trim().replace(/\\s+/g,' ').slice(0,200),
   rect:[Math.round(r.x),Math.round(r.y),Math.round(r.width),Math.round(r.height)]});
 }
 return out;
}"""


@tool(group="dom", scope="browser.read",
      security="Reads dialog text only, fenced as untrusted. Marks dialogs with a temporary attribute.")
async def visible_dialog(ctx) -> str:
    """Visible dialogs only (ignores hidden 0x0 ones) and a selector to scope clicks into each.

    Pass the returned selector as `within=` to click_el and similar tools."""
    page = await ctx.page()
    rows = await page.evaluate(VISIBLE_DIALOGS_JS)
    if not rows:
        return "url: " + page.url + "\n(no visible dialog)"
    lines = [f"url: {page.url}",
             "Use within=<selector> on click_el to stay inside one dialog."]
    for r in rows:
        lines.append(f"{r['n']}. {r['selector']} <{r['tag']}> label={r['label']!r} "
                     f"rect={r['rect']} text={r['text']!r}")
    return ctx.wrap("\n".join(lines), page.url)


@tool(group="dom", scope="browser.read",
      security="Headings, action labels and field names only; values on password/payment fields are omitted and the result is fenced.")
async def page_digest(ctx) -> str:
    """A ~30-line digest of what the page shows: headings, actions and form fields."""
    page = await ctx.page()
    d = await page.evaluate("""() => {
      const vis=el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);
        return r.width>2&&r.height>2&&s.visibility!=='hidden'&&s.display!=='none'&&r.bottom>0&&r.top<innerHeight;};
      const txt=el=>String(el.innerText||el.value||el.getAttribute('aria-label')||'').trim().replace(/\\s+/g,' ').slice(0,100);
      const heads=[...document.querySelectorAll('h1,h2,h3')].filter(vis).slice(0,8).map(h=>h.tagName+' '+txt(h));
      const actions=[...document.querySelectorAll('button,a[href],[role=button],[role=link]')].filter(vis).slice(0,20)
        .map(e=>txt(e)||e.tagName.toLowerCase()).filter(Boolean);
      const fields=[...document.querySelectorAll('input,textarea,select,[contenteditable=true]')].filter(vis).slice(0,15)
        .map(e=>{const t=(e.type||'')+' '+(e.autocomplete||'')+' '+(e.name||'');
          const sens=/password|cc-|card|cvv|cvc|iban|ssn|otp/i.test(t);
          return {tag:e.tagName.toLowerCase(),type:(e.type||'').toLowerCase(),
            name:(e.getAttribute('aria-label')||e.placeholder||e.name||e.id||'').slice(0,80),
            value:sens?undefined:String(e.value||'').slice(0,60)};});
      return {title:document.title,heads,actions,fields,
        scroll:{y:Math.round(scrollY),h:document.documentElement.scrollHeight,vh:innerHeight}};
    }""")
    lines = [f"url: {page.url}", f"title: {d['title']}",
             f"scroll: y={d['scroll']['y']} of {d['scroll']['h']} (viewport {d['scroll']['vh']})"]
    if d["heads"]:
        lines += ["--- headings ---", *d["heads"]]
    if d["actions"]:
        lines += ["--- actions ---", *[f"- {a}" for a in d["actions"]]]
    if d["fields"]:
        lines += ["--- fields ---", *[f"- {json.dumps(f, ensure_ascii=False, separators=(',', ':'))}"
                                       for f in d["fields"]]]
    return ctx.wrap("\n".join(lines), page.url)


@tool(group="dom", scope="browser.read", security="Reads links only; untrusted fence.")
async def extract_links(ctx, contains: str = "", limit: int = 100) -> str:
    """All links on the page (optionally filtered by substring)."""
    page = await ctx.page()
    links = await page.eval_on_selector_all("a[href]", "els => els.map(a => [a.innerText.trim().slice(0,80), a.href])")
    rows = [f"{t} -> {h}" for t, h in links if contains.lower() in h.lower() and h.startswith("http")][:limit]
    return ctx.wrap("\n".join(rows) or "(none)", page.url)


@tool(group="dom", scope="browser.read", security="Reads tables only; untrusted fence.")
async def extract_tables(ctx, limit: int = 5) -> str:
    """Tables as TSV text."""
    page = await ctx.page()
    tabs = await page.eval_on_selector_all("table", """(ts, n) => ts.slice(0,n).map(t => [...t.rows].slice(0,100).map(r =>
        [...r.cells].map(c => c.innerText.trim().replace(/\\s+/g,' ')).join('\\t')).join('\\n'))""", limit)
    return ctx.wrap("\n\n".join(tabs) or "(no tables)", page.url)


@tool(group="dom", scope="browser.read", security="Reads headings only.")
async def extract_headings(ctx) -> str:
    """h1-h4 outline."""
    page = await ctx.page()
    hs = await page.eval_on_selector_all("h1,h2,h3,h4", "els => els.slice(0,100).map(h => h.tagName + ' ' + h.innerText.trim().slice(0,120))")
    return ctx.wrap("\n".join(hs) or "(none)", page.url)


@tool(group="dom", scope="browser.read", security="Reads one attribute (value could be sensitive, e.g. hidden inputs); untrusted fence.")
async def get_attribute(ctx, name: str, ref: str = "", selector: str = "") -> str:
    """Read an attribute of an element."""
    page = await ctx.page()
    loc = await ctx.browser.locator(page, ref=ref or None, selector=selector or None)
    info = await ctx.browser.info(loc)
    if info.get("password") and name.lower() == "value":
        raise ToolError("password values are never exposed")
    return ctx.wrap(str(await loc.get_attribute(name)), page.url)


@tool(group="dom", scope="browser.read", risk="medium",
      security="Raw HTML may include hidden injection text and inline secrets (CSRF tokens); fenced, size-limited.")
async def get_html(ctx, selector: str = "html") -> str:
    """Outer HTML of an element (truncated)."""
    page = await ctx.page()
    return ctx.wrap(await page.locator(selector).first.evaluate("e => e.outerHTML"), page.url)


@tool(group="dom", scope="browser.read", security="Adds a temporary outline to an element (DOM style change only).")
async def highlight_element(ctx, ref: str = "", selector: str = "") -> str:
    """Outline an element in red so the watching human can see it."""
    loc = await ctx.browser.locator(await ctx.page(), ref=ref or None, selector=selector or None)
    await loc.evaluate("e => { e.style.outline='3px solid red'; setTimeout(()=>e.style.outline='', 4000); }")
    return "Highlighted."


@tool(group="dom", scope="browser.read", security="Metadata only; untrusted fence.")
async def page_metadata(ctx) -> str:
    """Title, canonical URL, description, Open Graph tags."""
    page = await ctx.page()
    d = await page.evaluate("""() => ({title: document.title, canonical: (document.querySelector('link[rel=canonical]')||{}).href,
        meta: [...document.querySelectorAll('meta[name],meta[property]')].slice(0,40).map(m => (m.name||m.getAttribute('property'))+': '+(m.content||'').slice(0,160))})""")
    return ctx.wrap(str(d), page.url)


@tool(group="dom", scope="browser.read", security="Accessibility tree text; untrusted fence.")
async def accessibility_tree(ctx) -> str:
    """ARIA snapshot of the page body."""
    page = await ctx.page()
    return ctx.wrap(await page.locator("body").aria_snapshot(), page.url)


@tool(group="dom", scope="browser.read", security="Heuristic main-content extraction; untrusted fence.")
async def reader_mode(ctx) -> str:
    """Main article text without nav/ads (heuristic)."""
    page = await ctx.page()
    t = await page.evaluate("""() => { const c = document.querySelector('article, main, [role=main]') || document.body;
        return [...c.querySelectorAll('h1,h2,h3,p,li,pre,blockquote')].map(e => e.innerText.trim()).filter(Boolean).join('\\n\\n'); }""")
    return ctx.wrap(t, page.url)


@tool(group="dom", scope="js.evaluate", risk="critical", timeout=30, name="run_page_script",
      security="Runs a short JavaScript expression in the current page and returns its JSON result. A pattern guard blocks eval/network APIs/import/chrome.* (a speed bump, not a sandbox). Output is fenced and size-limited. Approval in SAFE mode.")
async def evaluate_js(ctx, expression: str) -> str:
    """Run a short JavaScript expression in the current page and return its result."""
    if len(expression) > 5000:
        raise ToolError("expression too long")
    if BAD_JS.search(expression):
        raise ToolError("expression uses a blocked API (eval/Function/import/fetch/WebSocket/XHR/chrome.*)")
    page = await ctx.page()
    return ctx.wrap(str(await page.evaluate(expression)), page.url)
