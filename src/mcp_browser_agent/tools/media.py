from typing import Literal

from ..plugins import tool
from ..runtime import ToolError
from ._helpers import fetch_to_sandbox


@tool(group="media", scope="browser.read", security="Lists media elements; untrusted fence.")
async def list_media(ctx) -> str:
    """Video/audio elements, with state."""
    page = await ctx.page()
    rows = await page.evaluate("""() => [...document.querySelectorAll('video,audio')].map((m,i) => (m.dataset.mbaRef ||= 'm'+i, {i, tag:m.tagName, src:(m.currentSrc||'').slice(0,160), paused:m.paused, t:Math.round(m.currentTime), d:Math.round(m.duration||0), muted:m.muted}))""")
    return ctx.wrap("\n".join(map(str, rows)) or "(none)", page.url)


@tool(group="media", scope="media.control", risk="medium", security="Play/pause/mute/seek/speed on media elements.")
async def media_control(ctx, index: int, action: Literal["play", "pause", "mute", "unmute", "seek", "speed"], value: float = 0) -> str:
    """Control the index-th media element on the page."""
    page = await ctx.page()
    r = await page.evaluate("""async ([i,a,v]) => { const m = document.querySelectorAll('video,audio')[i]; if(!m) return 'no such media';
        if(a==='play') await m.play(); else if(a==='pause') m.pause(); else if(a==='mute') m.muted=true; else if(a==='unmute') m.muted=false;
        else if(a==='seek') m.currentTime=v; else if(a==='speed') m.playbackRate=Math.max(0.25,Math.min(4,v)); return 'ok'; }""", [index, action, value])
    return r


@tool(group="media", scope="files.download", risk="high", timeout=180,
      security="Downloads the media element's direct src into the sandbox (blob:/streaming sources are refused). Same download protections. Approval in SAFE mode.")
async def download_media(ctx, index: int) -> dict:
    """Download the index-th video/audio file."""
    page = await ctx.page()
    src = await page.evaluate("i => (document.querySelectorAll('video,audio')[i] || {}).currentSrc", index)
    if not src or not src.startswith("http"):
        raise ToolError("no direct http(s) source (blob/stream sources are not supported)")
    return await fetch_to_sandbox(ctx, src)


@tool(group="media", scope="files.write", risk="medium", security="Writes a PNG into the sandbox downloads dir.")
async def screenshot_to_file(ctx, filename: str = "shot.png", full_page: bool = False, ref: str = "") -> dict:
    """Save a screenshot as a file."""
    from .. import files
    page = await ctx.page()
    data = await (await ctx.browser.locator(page, ref=ref)).screenshot() if ref else await page.screenshot(full_page=full_page)
    dest = files.unique_path(ctx.settings.downloads_dir, files.safe_filename(filename))
    files.write_private(dest, data)
    return {"path": str(dest), "size": len(data)}


@tool(group="media", scope="files.write", risk="medium",
      security="Needs Pillow (optional extra). Operates only on files inside the sandbox downloads dir; output .png/.jpg/.webp only.")
async def image_convert(ctx, filename: str, fmt: Literal["png", "jpg", "webp"] = "png", max_width: int = 0) -> dict:
    """Convert/resize an image already in the sandbox downloads dir."""
    try:
        from PIL import Image as PI
    except ImportError:
        raise ToolError("install the media extra: pip install 'mcp-browser-agent[media]'")
    from .. import files
    from ._helpers import sandbox_file
    p = sandbox_file(ctx.settings.downloads_dir, filename)
    PI.MAX_IMAGE_PIXELS = 50_000_000
    im = PI.open(p)
    if max_width and im.width > max_width:
        im = im.resize((max_width, int(im.height * max_width / im.width)))
    if fmt == "jpg":
        im = im.convert("RGB")
    dest = files.unique_path(ctx.settings.downloads_dir, f"{p.stem}.{fmt}")
    import io
    buf = io.BytesIO()
    im.save(buf, "JPEG" if fmt == "jpg" else fmt.upper())
    files.write_private(dest, buf.getvalue())
    return {"path": str(dest)}
