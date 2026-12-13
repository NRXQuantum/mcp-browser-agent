"""Shared helpers for tool modules (not a tool module itself)."""
import asyncio
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from .. import files
from ..runtime import ToolError


async def fetch_to_sandbox(ctx, url: str, name: str = "", max_hops: int = 5) -> dict:
    """Fetch a URL with the browser's isolated cookie jar; every redirect hop is re-validated."""
    s = ctx.settings
    cur = url
    for _ in range(max_hops + 1):
        await ctx.check_url(cur)
        resp = await ctx.browser.context.request.get(cur, max_redirects=0, timeout=30000)
        if resp.status in (301, 302, 303, 307, 308) and resp.headers.get("location"):
            cur = urljoin(cur, resp.headers["location"])
            continue
        break
    else:
        raise ToolError("too many redirects")
    if not resp.ok:
        raise ToolError(f"HTTP {resp.status}")
    limit = s.max_download_mb * 1024 * 1024
    try:
        if int(resp.headers.get("content-length", 0)) > limit:
            raise ToolError(f"file larger than {s.max_download_mb} MB")
    except ValueError:
        pass
    body = await resp.body()
    if len(body) > limit:
        raise ToolError(f"file larger than {s.max_download_mb} MB")
    fname = files.safe_filename(name or Path(urlsplit(cur).path).name or "download")
    if "." not in fname:
        ctype = resp.headers.get("content-type", "").split(";")[0]
        fname += {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp",
                  "application/pdf": ".pdf", "text/html": ".html"}.get(ctype, ".bin")
    blocked, note = files.classify(fname, body[:16], s.allow_risky_downloads)
    if blocked:
        ctx.rt.audit.write("download_blocked", name=fname, reason=note)
        raise ToolError(f"download blocked: {note}")
    dest = files.unique_path(s.downloads_dir, fname)
    files.write_private(dest, body)
    rec = {"name": dest.name, "path": str(dest), "size": len(body), "warning": note, "source": urlsplit(cur).netloc,
           "status": "saved", "ts": time.time()}
    ctx.browser.downloads.append(rec)
    return rec


def sandbox_file(base: Path, name: str) -> Path:
    p = (base / files.safe_filename(name)).resolve()
    if not files.inside(base, p) or not p.is_file():
        try:
            names = sorted(x.name for x in base.iterdir()
                           if x.is_file() and not x.name.startswith("."))[:8]
        except OSError:
            names = []
        hint = ("; available: " + ", ".join(names)) if names else ("; the folder is empty")
        raise ToolError(f"file {name!r} must exist directly inside {base}{hint}. "
                        "The agent cannot read arbitrary paths; ask the human to add the file "
                        "or use the matching list_* tool to see allowed names.")
    return p
