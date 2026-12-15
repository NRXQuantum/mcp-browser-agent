import os
import re

from ..plugins import tool
from ..runtime import ToolError
from ._helpers import sandbox_file


@tool(group="forms", scope="forms.write", risk="medium",
      security="Password/payment/file fields are refused here (use type_secret / upload_file, which have their own approvals).")
async def fill_form(ctx, fields: dict[str, str]) -> str:
    """Fill several fields at once: {ref: value}. Refs come from snapshot."""
    page = await ctx.page()
    n = 0
    for ref, value in fields.items():
        loc = await ctx.browser.locator(page, ref=ref)
        info = await ctx.browser.info(loc)
        if info.get("password") or info.get("payment") or info.get("file"):
            raise ToolError(f"field {ref} is sensitive; use type_secret/upload_file")
        if ctx.is_sensitive_site(page.url):
            await ctx.confirm(f"Fill form fields on sensitive-category site {page.url}", risk="high")
        await ctx.browser.click_locator(page, loc)
        await loc.fill(value)
        n += 1
    return f"Filled {n} fields."


@tool(group="forms", scope="forms.write", security="Selects an option in a <select>.")
async def select_option(ctx, ref: str, value: str = "", label: str = "") -> str:
    """Choose a <select> option by value or visible label."""
    loc = await ctx.browser.locator(await ctx.page(), ref=ref)
    await loc.select_option(value=value or None, label=label or None)
    return "Selected."


@tool(group="forms", scope="forms.write", security="Toggles a checkbox/radio.")
async def set_checkbox(ctx, ref: str, checked: bool = True) -> str:
    """Check or uncheck a checkbox/radio."""
    loc = await ctx.browser.locator(await ctx.page(), ref=ref)
    await loc.set_checked(checked)
    return f"checked={checked}"


@tool(group="forms", scope="forms.write", security="Clears one input.")
async def clear_field(ctx, ref: str) -> str:
    """Clear an input."""
    await (await ctx.browser.locator(await ctx.page(), ref=ref)).fill("")
    return "Cleared."


@tool(group="forms", scope="forms.submit", risk="high", security="Submits a form (may send data to a third party). Approval in SAFE mode.")
async def submit_form(ctx, ref: str) -> str:
    """Submit the form containing the element `ref`."""
    page = await ctx.page()
    loc = await ctx.browser.locator(page, ref=ref)
    await loc.evaluate("el => (el.form || el.closest('form')).requestSubmit()")
    await page.wait_for_timeout(500)
    return f"Submitted. Now at {page.url}"


FIND_INPUT_IN = """root => {
  if (!root) return null;
  if (root.matches && root.matches('input[type=file]')) return root;
  let el = root.querySelector && root.querySelector('input[type=file]');
  if (el) return el;
  const lab = root.closest && root.closest('label');
  if (lab) {
    if (lab.control && lab.control.matches('input[type=file]')) return lab.control;
    el = lab.querySelector('input[type=file]');
    if (el) return el;
  }
  const form = root.closest && root.closest('form');
  if (form) {
    el = form.querySelector('input[type=file]');
    if (el) return el;
  }
  return null;
}"""

FIRST_INPUT = """() => {
  const all = [...document.querySelectorAll('input[type=file]')];
  return all.find(x => x.offsetParent !== null) || all[0] || null;
}"""

VISIBLE_FILE_INPUTS = """() => [...document.querySelectorAll('input[type=file]')].map((el, i) => {
  const r = el.getBoundingClientRect(), s = getComputedStyle(el);
  return {i, name: el.name || '', id: el.id || '', accept: (el.accept || '').slice(0, 60),
          multiple: !!el.multiple,
          visible: r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none'};
}).filter(x => x.visible)"""


async def _find_file_input(ctx, page, ref: str, selector: str):
    """A file input inside the referenced element/label/form, or the page's first one."""
    if selector:
        loc = page.locator(selector).first
        try:
            await loc.wait_for(state="attached", timeout=5000)
        except Exception:
            raise ToolError(f"selector {selector!r} not found within 5s on {page.url}; "
                            "take a snapshot or call visible_dialog for the current DOM") from None
        handle = await loc.element_handle()
        if handle is None:
            return None
        found = await handle.evaluate_handle(FIND_INPUT_IN)
        return found.as_element()
    if ref:
        loc = await ctx.browser.locator(page, ref=ref)
        handle = await loc.element_handle()
        if handle is None:
            return None
        found = await handle.evaluate_handle(FIND_INPUT_IN)
        return found.as_element()
    found = await page.evaluate_handle(FIRST_INPUT)
    return found.as_element()


async def _drop_file(ctx, page, path, ref: str, selector: str) -> str:
    """Send a real drag-enter/drag-over/drop sequence with the file onto an element."""
    if ref:
        loc = await ctx.browser.locator(page, ref=ref)
        where = f"ref {ref}"
    elif selector:
        loc = page.locator(selector).first
        try:
            await loc.wait_for(state="attached", timeout=5000)
        except Exception:
            raise ToolError(f"selector {selector!r} not found within 5s on {page.url}; "
                            "take a snapshot or call visible_dialog for the current DOM") from None
        where = selector
    else:
        raise ToolError("drop=True needs ref (from snapshot) or selector to know where to drop the file")
    box = await loc.bounding_box()
    if not box:
        raise ToolError("that element has no visible area to drop onto")
    vp = page.viewport_size or {"width": ctx.settings.viewport_width, "height": ctx.settings.viewport_height}
    x = min(max(2.0, box["x"] + box["width"] / 2), float(vp["width"]) - 2)
    y = min(max(2.0, box["y"] + box["height"] / 2), float(vp["height"]) - 2)
    cdp = await ctx.browser.context.new_cdp_session(page)
    try:
        data = {"items": [], "files": [str(path)], "dragOperationsMask": 1}
        for kind in ("dragEnter", "dragOver", "drop"):
            await cdp.send("Input.dispatchDragEvent", {"type": kind, "x": x, "y": y, "data": data})
    finally:
        try:
            await cdp.detach()
        except Exception:
            pass
    await page.wait_for_timeout(300)
    return where


@tool(group="forms", scope="files.read", security="Lists only the sandbox uploads directory; never reads arbitrary device paths.")
async def list_uploads(ctx) -> str:
    """Files the human uploaded through the live view (name, kind, size, image dimensions).

    Use a name from this list with upload_file. If it is empty, ask the user to add the file in the
    live view's Files tab (they can pick, paste or drag it there)."""
    from .. import files
    vd = ctx.settings.uploads_dir
    rows = []
    for p in sorted(vd.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True) if vd.is_dir() else []:
        if not p.is_file() or p.name.startswith("."):
            continue
        m = files.upload_meta(p)
        extra = ""
        if m.get("width"):
            extra = f" | {m['width']}x{m['height']}"
        if m["kind"] == "blocked":
            extra += f" | NOT USABLE: {m['mime']}"
        rows.append(f"{m['name']} | {m['kind']} | {m['size'] // 1024} KB{extra}")
    return "\n".join(rows) or "(no uploads yet — ask the user to add a file in the live view > Files)"


@tool(group="forms", scope="files.upload", risk="critical", timeout=120,
      security="Uploads ONLY files from the sandbox uploads dir (never arbitrary paths, so the agent cannot read the user's files). "
               "Images/video/audio/PDF/text and checked .zip archives only; executables and unsafe archives blocked. Approval in SAFE mode.")
async def upload_file(ctx, filename: str, ref: str = "", selector: str = "", drop: bool = False) -> str:
    """Attach a file from the live-view uploads folder to a file input, or drop it on an element.

    `filename` comes from list_uploads. `ref` (snapshot) or `selector` can point at a button, label,
    form or drop area; the file input inside it is found automatically. If the page has more than
    one visible file input and neither is given, the call is refused so the image cannot land in
    the wrong place. The attachment is verified by reading input.files back. With no input at all,
    pass `drop=True` to send a real drag-and-drop (works for "drop your image here" boxes)."""
    from .. import files
    p = sandbox_file(ctx.settings.uploads_dir, filename)
    if p.stat().st_size > max(1, int(ctx.settings.max_upload_mb)) * 1024 * 1024:
        raise ToolError(f"file is larger than {ctx.settings.max_upload_mb} MB")
    try:
        with p.open("rb") as fh:
            head = fh.read(4096)
        kind, _mime = files.sniff_upload(p.name, head, path=p)
    except (OSError, ValueError) as e:
        raise ToolError(f"upload blocked: {e}") from None
    page = await ctx.page()
    target = f"ref {ref}" if ref else (selector or "the first visible file input")
    if not drop:
        if not (ref or selector):
            inputs = await page.evaluate(VISIBLE_FILE_INPUTS)
            if len(inputs) > 1:
                desc = "; ".join(f"#{x['i']} name={x['name']!r} id={x['id']!r} "
                                 f"accept={x['accept']!r}" for x in inputs)
                raise ToolError(f"this page has {len(inputs)} visible file inputs; choose one with "
                                f"ref (from snapshot) or selector: {desc}")
        inp = await _find_file_input(ctx, page, ref, selector)
        if inp is not None:
            await inp.set_input_files(str(p))
            got = await inp.evaluate("""el => ({n: el.files ? el.files.length : 0,
                name: el.files && el.files[0] ? el.files[0].name : ''})""")
            if got.get("n") != 1 or got.get("name") != p.name:
                raise ToolError(f"the file did not attach to {target}: input now holds "
                                f"{got.get('n')} file(s) ({got.get('name')!r}); pick a different "
                                "input with ref/selector")
            return f"Attached {p.name} ({kind}, {p.stat().st_size} bytes) to {target} and verified it."
        if not (ref or selector):
            raise ToolError("no file input on this page; pass ref/selector with drop=True for a drag-and-drop area")
        drop = True
    where = await _drop_file(ctx, page, p, ref, selector)
    return f"Dropped {p.name} ({kind}, {p.stat().st_size} bytes) onto {where}."


@tool(group="forms", scope="credentials.use", risk="critical",
      security="Types a secret read from an env var named MBA_SECRET_*. The model never sees the value; it is masked in logs and live view. Approval in SAFE mode.")
async def type_secret(ctx, ref: str, env_var: str, submit: bool = False) -> str:
    """Type the value of env var MBA_SECRET_<name> into a field (password-manager hook)."""
    ctx.mark_secret("env_var")
    if not re.fullmatch(r"MBA_SECRET_[A-Z0-9_]{1,40}", env_var):
        raise ToolError("env_var must match MBA_SECRET_[A-Z0-9_]+")
    val = os.environ.get(env_var)
    if val is None:
        raise ToolError("that environment variable is not set")
    page = await ctx.page()
    loc = await ctx.browser.locator(page, ref=ref)
    await ctx.browser.click_locator(page, loc)
    await page.keyboard.press("ControlOrMeta+A")
    await ctx.browser.type_text(page, val, secret=True)
    if submit:
        await page.keyboard.press("Enter")
    return "Typed secret (value not shown)."
