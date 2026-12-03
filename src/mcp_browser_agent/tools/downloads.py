import asyncio
import re
from urllib.parse import urljoin, urlsplit

from .. import files
from ..plugins import tool
from ..runtime import ToolError
from ._helpers import fetch_to_sandbox

_SEC = ("Saves into the sandbox downloads dir (0600, no exec bit). Executables/scripts blocked by extension AND magic bytes; "
        "redirect hops re-validated; size capped. Approval in SAFE mode.")


@tool(group="downloads", scope="files.download", risk="high", timeout=120, security=_SEC)
async def download_url(ctx, url: str, filename: str = "") -> dict:
    """Download a file from a URL into the sandbox."""
    return await fetch_to_sandbox(ctx, url, filename)


@tool(group="downloads", scope="files.download", risk="high", timeout=120, security=_SEC)
async def download_image(ctx, ref: str = "", selector: str = "img") -> dict:
    """Download an image: element `ref`, or the first element matching `selector` (default: first <img>)."""
    page = await ctx.page()
    src = await (await ctx.browser.locator(page, ref=ref or None, selector=None if ref else selector)).evaluate("e => e.currentSrc || e.src")
    if not src or src.startswith("data:"):
        raise ToolError("element has no downloadable src")
    return await fetch_to_sandbox(ctx, urljoin(page.url, src))


@tool(group="downloads", scope="files.download", risk="high", timeout=300, security=_SEC + " Limited to 25 files per call.")
async def download_all_images(ctx, limit: int = 25, min_size: int = 100) -> list:
    """Download images on the page (skips tiny icons)."""
    page = await ctx.page()
    urls = await page.eval_on_selector_all("img", "(els,m) => [...new Set(els.filter(i => i.naturalWidth>=m && i.currentSrc).map(i => i.currentSrc))]", min_size)
    out = []
    for u in urls[:min(limit, 25)]:
        try:
            out.append(await fetch_to_sandbox(ctx, u))
        except Exception as e:
            out.append({"url": u, "error": str(e)[:120]})
    return out


@tool(group="downloads", scope="files.download", risk="high", timeout=300, security=_SEC + " Limited to 25 files per call.")
async def download_links(ctx, extensions: list[str], limit: int = 10) -> list:
    """Download linked files with the given extensions (e.g. ['pdf'])."""
    page = await ctx.page()
    hrefs = await page.eval_on_selector_all("a[href]", "els => [...new Set(els.map(a => a.href))]")
    exts = {e.lower().lstrip(".") for e in extensions}
    out = []
    for h in hrefs:
        if files.ext_of(urlsplit(h).path) in exts and len(out) < min(limit, 25):
            try:
                out.append(await fetch_to_sandbox(ctx, h))
            except Exception as e:
                out.append({"url": h, "error": str(e)[:120]})
    return out


@tool(group="downloads", scope="files.download", risk="high", security="Saves rendered HTML as .html.txt-safe copy (inert). Approval in SAFE mode.")
async def save_page_html(ctx, filename: str = "page.html") -> dict:
    """Save the current page's HTML into the sandbox."""
    page = await ctx.page()
    dest = files.unique_path(ctx.settings.downloads_dir, re.sub(r"\.html?$", "", files.safe_filename(filename)) + ".html")
    files.write_private(dest, (await page.content()).encode())
    return {"path": str(dest), "warning": "HTML can contain active content; do not open outside the browser sandbox."}


@tool(group="downloads", scope="files.download", risk="high", security="Saves a PDF render into the sandbox (headless only).")
async def save_pdf(ctx, filename: str = "page.pdf") -> dict:
    """Print the page to PDF (headless Chromium only)."""
    page = await ctx.page()
    data = await page.pdf()
    dest = files.unique_path(ctx.settings.downloads_dir, files.safe_filename(filename))
    files.write_private(dest, data)
    return {"path": str(dest), "size": len(data)}


@tool(group="downloads", scope="files.read", security="Lists sandbox download records only.")
async def list_downloads(ctx) -> list:
    """Download history (browser-initiated and tool-initiated)."""
    return ctx.browser.downloads[-50:]


@tool(group="downloads", scope="files.write", risk="medium", security="Deletes a file inside the sandbox downloads dir only.")
async def delete_download(ctx, filename: str) -> str:
    """Delete a downloaded file from the sandbox."""
    p = (ctx.settings.downloads_dir / files.safe_filename(filename)).resolve()
    if not files.inside(ctx.settings.downloads_dir, p) or not p.is_file():
        raise ToolError("no such download")
    p.unlink()
    return "Deleted."
