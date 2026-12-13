import asyncio
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp.utilities.types import Image

from ..plugins import tool
from ..runtime import ToolError
from ._helpers import fetch_to_sandbox

VIDEO_MAX_SECONDS = 120.0        # hard cap even when the agent records until stop()
VIDEO_MAX_FRAMES = 300
VIDEO_MAX_MB = 40
VIDEO_MAX_FPS = 15.0
_BITRATE_RE = re.compile(r"^\d+(?:\.\d+)?[kKmM]?$")


# -- recording helpers -------------------------------------------------------------------------
def _ffmpeg() -> str | None:
    """An ffmpeg binary if one is installed (Termux/desktop), else None."""
    for p in (os.environ.get("MBA_FFMPEG"), shutil.which("ffmpeg"),
              "/data/data/com.termux/files/usr/bin/ffmpeg", "/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _pillow():
    try:
        from PIL import Image as PI
        return PI
    except ImportError:
        return None


def _videos_dir(settings) -> Path:
    d = Path(settings.downloads_dir) / "videos"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def _checked(seconds: float, fps: float, quality: int, scale_width: int, bitrate: str) -> tuple:
    seconds = float(seconds)
    fps = float(fps)
    if not (0.0 <= seconds <= VIDEO_MAX_SECONDS):
        raise ToolError(f"seconds must be between 0 and {VIDEO_MAX_SECONDS:g} (0 = record until stop_recording)")
    if not (1.0 <= fps <= VIDEO_MAX_FPS):
        raise ToolError(f"fps must be between 1 and {VIDEO_MAX_FPS:g}")
    quality = int(quality)
    if not (30 <= quality <= 90):
        raise ToolError("quality must be between 30 and 90")
    scale_width = int(scale_width or 0)
    if scale_width and not (120 <= scale_width <= 3840):
        raise ToolError("scale_width must be 0 (native) or between 120 and 3840")
    bitrate = (bitrate or "").strip()
    if bitrate and not _BITRATE_RE.match(bitrate):
        raise ToolError("bitrate must look like 800k, 1M or 1200000")
    if seconds and fps * seconds > VIDEO_MAX_FRAMES:
        raise ToolError(f"too many frames: reduce fps/seconds (max {VIDEO_MAX_FRAMES} frames)")
    return seconds, fps, quality, scale_width, bitrate


async def _region(ctx, ref: str, x: float, y: float, width: int, height: int) -> dict | None:
    """Resolve the recording rectangle (viewport-relative CSS pixels), or None for the viewport."""
    page = await ctx.page()
    vp = page.viewport_size or {"width": ctx.settings.viewport_width, "height": ctx.settings.viewport_height}
    vw, vh = float(vp["width"]), float(vp["height"])
    if ref:
        box = await (await ctx.browser.locator(page, ref=ref)).bounding_box()
        if not box:
            raise ToolError("that element has no visible box to record")
        rx, ry, rw, rh = box["x"], box["y"], box["width"], box["height"]
    elif x >= 0 and y >= 0 and width > 0 and height > 0:
        rx, ry, rw, rh = float(x), float(y), float(width), float(height)
    else:
        return None
    rx = min(max(0.0, rx), vw - 1.0)
    ry = min(max(0.0, ry), vh - 1.0)
    rw, rh = min(rw, vw - rx), min(rh, vh - ry)
    if rw < 2 or rh < 2:
        raise ToolError("recording region is empty or off-screen")
    return {"x": round(rx, 1), "y": round(ry, 1), "width": round(rw, 1), "height": round(rh, 1)}


class _Recording:
    """One in-progress screen recording (frames on disk, timestamps in memory)."""

    def __init__(self, ctx, page, region, seconds, fps, quality, scale_width, bitrate, fmt, name):
        self.ctx, self.bm, self.page = ctx, ctx.browser, page
        self.region, self.seconds, self.fps = region, seconds, fps
        self.quality, self.scale_width, self.bitrate, self.fmt = quality, scale_width, bitrate, fmt
        self.base = name
        self.dir = Path(tempfile.mkdtemp(prefix="mba-rec-"))
        self.times: list[float] = []
        self.elapsed = 0.0
        self.stop_event = asyncio.Event()
        self.done = asyncio.Event()
        self.error: Exception | None = None
        self.task: asyncio.Task | None = None

    @property
    def frames(self) -> list[Path]:
        return sorted(self.dir.glob("*.jpg"))

    def start(self) -> None:
        self.task = asyncio.ensure_future(self._run())
        self.bm.rt.bus.publish({"t": "recording", "active": True, "fps": self.fps,
                                "region": self.region, "started": time.time()})

    async def _run(self) -> None:
        t0 = time.monotonic()
        deadline = t0 + (self.seconds or VIDEO_MAX_SECONDS)
        interval = 1.0 / self.fps
        next_at = t0
        i = fails = 0
        try:
            while True:
                if self.bm.rt.killed or self.bm._closing:
                    self.error = ToolError("recording stopped by the kill switch")
                    break
                if i and (self.stop_event.is_set() or time.monotonic() >= deadline):
                    break
                if i >= VIDEO_MAX_FRAMES:
                    break
                try:
                    data = await self.page.screenshot(type="jpeg", quality=self.quality, clip=self.region)
                except Exception:
                    fails += 1
                    if not i and fails >= 3:
                        self.error = ToolError("could not capture the page (is it navigating?)")
                        break
                    if fails >= 12:
                        self.error = ToolError("recording lost the page; stopped")
                        break
                    await asyncio.sleep(0.12)
                    continue
                fails = 0
                (self.dir / f"{i:05d}.jpg").write_bytes(data)
                self.times.append(round(time.monotonic() - t0, 4))
                i += 1
                next_at += interval
                delay = next_at - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                else:
                    next_at = time.monotonic()
        except asyncio.CancelledError:
            self.error = ToolError("recording cancelled")
            raise
        except Exception as e:
            self.error = e if isinstance(e, ToolError) else ToolError(f"recording failed: {e}")
        finally:
            self.elapsed = round(time.monotonic() - t0, 4)
            self.done.set()

    def stop(self) -> None:
        self.stop_event.set()

    async def finish(self) -> None:
        if not self.done.is_set():
            self.stop_event.set()
            await self.done.wait()
        if self.task and not self.task.done():
            self.task.cancel()
        if self.error:
            self.cleanup()
            raise self.error

    async def cancel(self) -> None:
        self.stop_event.set()
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass
        self.cleanup()

    def abort(self) -> None:
        """Synchronous best-effort stop (safe to call while the caller is being cancelled)."""
        self.stop_event.set()
        if self.task and not self.task.done():
            self.task.cancel()
        self.cleanup()

    def cleanup(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)
        if self.bm.recording is self:
            self.bm.recording = None
        try:
            self.bm.rt.bus.publish({"t": "recording", "active": False})
        except Exception:
            pass


def _sheet(items: list[tuple[bytes, str]], cell_w: int = 480, cols: int = 3) -> bytes | None:
    """Compose a labelled contact sheet (storyboard). Needs Pillow; None if unavailable."""
    PI = _pillow()
    if not PI or not items:
        return None
    from PIL import Image as PILImage, ImageDraw, ImageFont
    cell_w = max(120, min(640, int(cell_w)))
    cols = max(1, min(4, cols))
    items = items[: cols * 4]
    rows = math.ceil(len(items) / cols)
    first = PILImage.open(io.BytesIO(items[0][0])).convert("RGB")
    cell_h = max(60, round(cell_w * first.height / max(1, first.width)))
    gap, label_h = 6, 18
    W = cols * cell_w + (cols + 1) * gap
    H = rows * (cell_h + label_h) + (rows + 1) * gap
    sheet = PILImage.new("RGB", (W, H), (14, 18, 26))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.load_default(size=13)
    except TypeError:
        font = ImageFont.load_default()
    for idx, (data, label) in enumerate(items):
        r, c = divmod(idx, cols)
        x = gap + c * (cell_w + gap)
        y = gap + r * (cell_h + label_h + gap)
        im = PILImage.open(io.BytesIO(data)).convert("RGB").resize((cell_w, cell_h))
        draw.rectangle((x, y, x + cell_w, y + label_h - 2), fill=(32, 38, 50))
        draw.text((x + 5, y + 2), label[:40], fill=(235, 240, 255), font=font)
        sheet.paste(im, (x, y + label_h))
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=82)
    return buf.getvalue()


def _encode(rec: _Recording) -> list:
    """Write the recording to the sandbox and return [storyboard Image, metadata text]."""
    from .. import files
    s = rec.ctx.settings
    vd = _videos_dir(s)
    paths = rec.frames
    if not paths:
        raise ToolError("nothing was recorded")
    n = len(paths)
    dur = max(rec.elapsed, rec.times[-1] + 1.0 / rec.fps, 0.05)
    eff = n / dur
    PI, ff = _pillow(), _ffmpeg()
    fmt = rec.fmt
    if fmt == "auto":
        fmt = "mp4" if ff else ("gif" if PI else "frames")
    if fmt in ("mp4", "webm") and not ff:
        raise ToolError("ffmpeg is required for mp4/webm; install it or use fmt='gif'/'frames'")
    if fmt == "gif" and not PI:
        raise ToolError("Pillow is required for gif; install the media extra or use fmt='frames'")
    limit = min(VIDEO_MAX_MB, int(getattr(s, "max_download_mb", VIDEO_MAX_MB))) * 1024 * 1024
    tmp_out = rec.dir / f"out.{fmt}"
    taken: list[tuple[Path, float]]
    if fmt in ("mp4", "webm"):
        # x264/VP9 reject odd frame dimensions ("Invalid argument" from libx264). Record a
        # cropped region or a phone viewport can easily be odd, so always round both sides.
        vf = ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
        if rec.scale_width:
            even = rec.scale_width - (rec.scale_width % 2)
            vf = ["-vf", f"scale={even}:-2"]
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-framerate", f"{eff:.4f}",
               "-i", str(rec.dir / "%05d.jpg"), *vf]
        if fmt == "webm":
            cmd += ["-c:v", "libvpx-vp9", "-pix_fmt", "yuv420p", "-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1"]
            cmd += ["-b:v", rec.bitrate] if rec.bitrate else ["-b:v", "0", "-crf", "32"]
        else:
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
            cmd += ["-b:v", rec.bitrate] if rec.bitrate else ["-crf", "26"]
        cmd.append(str(tmp_out))
        proc = subprocess.run(cmd, capture_output=True, timeout=240)
        if proc.returncode != 0:
            raise ToolError(f"ffmpeg failed: {proc.stderr.decode('utf-8', 'replace')[-300:]}")
        data = tmp_out.read_bytes()
        if len(data) > limit:
            raise ToolError(f"video is larger than {limit // (1024 * 1024)} MB; lower seconds/fps/quality or set scale_width")
        dest = files.unique_path(vd, rec.base + "." + fmt)
        files.write_private(dest, data)
        size_bytes = len(data)
        taken = list(zip(paths, rec.times))
    elif fmt == "gif":
        step = max(1, math.ceil(n / 150))
        idxs = list(range(0, n, step))
        imgs, durations = [], []
        for k, j in enumerate(idxs):
            im = PI.open(paths[j]).convert("RGB")
            if rec.scale_width and im.width > rec.scale_width:
                im = im.resize((rec.scale_width, max(2, round(im.height * rec.scale_width / im.width))))
            imgs.append(im)
            nxt = rec.times[idxs[k + 1]] if k + 1 < len(idxs) else rec.times[j] + dur / max(1, len(idxs))
            durations.append(max(20, int((nxt - rec.times[j]) * 1000)))
        buf = io.BytesIO()
        imgs[0].save(buf, "GIF", save_all=True, append_images=imgs[1:], duration=durations,
                     loop=0, optimize=True, disposal=2)
        data = buf.getvalue()
        if len(data) > limit:
            raise ToolError(f"GIF is larger than {limit // (1024 * 1024)} MB; lower seconds/fps/quality or set scale_width")
        dest = files.unique_path(vd, rec.base + ".gif")
        files.write_private(dest, data)
        size_bytes = len(data)
        taken = [(paths[j], rec.times[j]) for j in idxs]
    else:  # frames
        dest = files.unique_path(vd, rec.base + ".frames")
        dest.mkdir(mode=0o700)
        for i, p in enumerate(paths):
            raw = p.read_bytes()
            if rec.scale_width and PI:
                im = PI.open(io.BytesIO(raw)).convert("RGB")
                im = im.resize((rec.scale_width, max(2, round(im.height * rec.scale_width / im.width))))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=rec.quality)
                raw = buf.getvalue()
            files.write_private(dest / f"{i:05d}.jpg", raw)
        taken = list(zip(paths, rec.times))
        size_bytes = sum(f.stat().st_size for f in dest.glob("*.jpg"))
    base_w, base_h = ((rec.region["width"], rec.region["height"]) if rec.region
                      else (s.viewport_width, s.viewport_height))
    out_w = rec.scale_width or max(2, round(base_w))
    out_h = max(2, round(out_w * base_h / max(1.0, base_w)))
    manifest = {
        "name": dest.name, "format": fmt, "path": str(dest), "started": time.time() - dur,
        "duration": round(dur, 3), "fps": round(eff, 3), "frames": n,
        "requested": {"seconds": rec.seconds or "until_stop", "fps": rec.fps, "quality": rec.quality,
                      "bitrate": rec.bitrate or "auto", "scale_width": rec.scale_width or "native"},
        "width": out_w, "height": out_h, "region": rec.region,
        "size": size_bytes, "source": "live_view", "timestamps": rec.times,
    }
    try:
        files.write_private(vd / (dest.name + ".json"), json.dumps(manifest, ensure_ascii=False).encode())
    except FileExistsError:
        pass
    picks = (sorted({round(i * (len(taken) - 1) / 8) for i in range(min(9, len(taken)))}) if len(taken) > 1
             else [0])
    items = [(taken[i][0].read_bytes(), f"{taken[i][1]:.1f}s") for i in picks]
    sheet = _sheet(items, cell_w=min(480, max(160, rec.scale_width or out_w)), cols=3)
    content: list = [json.dumps(manifest, ensure_ascii=False)]
    if sheet:
        content.insert(0, Image(data=sheet, format="jpeg"))
    else:
        content = [Image(data=taken[i][0].read_bytes(), format="jpeg")
                   for i in picks[:6]] + content
    return content


async def _start(ctx, seconds, fps, ref, x, y, width, height, scale_width, quality, bitrate, fmt, name) -> _Recording:
    seconds, fps, quality, scale_width, bitrate = _checked(seconds, fps, quality, scale_width, bitrate)
    if ctx.browser.recording is not None:
        raise ToolError("a recording is already running; call stop_recording first")
    page = await ctx.page()
    region = await _region(ctx, ref, x, y, width, height)
    base = name.strip() or ("rec_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    rec = _Recording(ctx, page, region, seconds, fps, quality, scale_width, bitrate, fmt,
                     re.sub(r"[^\w.\-]", "_", base)[:60])
    ctx.browser.recording = rec
    rec.start()
    return rec


def _read_manifest(path: Path) -> dict:
    for cand in (path.with_name(path.name + ".json"), path.with_name(path.stem + ".json")):
        if cand.is_file():
            try:
                return json.loads(cand.read_text("utf-8"))
            except Exception:
                pass
    return {}


def _resolve_recording(settings, filename: str) -> tuple[Path, dict]:
    from .. import files
    vd = _videos_dir(settings)
    name = files.safe_filename(filename)
    p = (vd / name).resolve()
    if not files.inside(vd, p):
        raise ToolError("recording must be inside the sandbox videos dir")
    stem = p.stem if p.suffix else p.name
    cands = [vd / name, vd / (stem + ".mp4"), vd / (stem + ".webm"), vd / (stem + ".gif"),
             vd / (stem + ".frames")]
    for c in cands:
        if c.exists():
            return c, _read_manifest(c)
    raise ToolError(f"no such recording: {name}")


def _extract_video(ff: str, path: Path, times: list[float]) -> list[bytes]:
    out = []
    with tempfile.TemporaryDirectory(prefix="mba-frames-") as td:
        for i, t in enumerate(times):
            dest = Path(td) / f"{i:03d}.jpg"
            proc = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, t):.3f}",
                                   "-i", str(path), "-frames:v", "1", "-q:v", "3", "-y", str(dest)],
                                  capture_output=True, timeout=30)
            if proc.returncode == 0 and dest.is_file():
                out.append(dest.read_bytes())
            else:
                out.append(b"")
    return out


def _sample_times(start: float, end: float, count: int) -> list[float]:
    count = max(2, min(12, int(count)))
    span = max(0.0, end - start)
    if span <= 0:
        return [max(0.0, start)] * count
    return [start + span * i / (count - 1) for i in range(count)]


def _frames_between(settings, path: Path, manifest: dict, start: float, end: float, count: int) -> list[tuple[bytes, float]]:
    """Evenly spaced JPEG frames (bytes, time) for a saved recording between start and end."""
    times = [float(t) for t in manifest.get("timestamps") or []]
    dur = float(manifest.get("duration") or 0.0)
    if end <= 0:
        end = dur or start
    end = min(end, dur) if dur else end
    end = max(end, start)
    picks = _sample_times(start, end, count)
    if path.is_dir():
        frames = sorted(path.glob("*.jpg"))
        if not frames:
            raise ToolError("that recording has no frames")
        out = []
        for t in picks:
            if times:
                i = min(range(len(times)), key=lambda k: abs(times[k] - t))
            else:
                i = min(len(frames) - 1, max(0, round(t / max(dur, 1e-6) * (len(frames) - 1))))
            i = min(i, len(frames) - 1)
            out.append((frames[i].read_bytes(), times[i] if i < len(times) else t))
        return out
    if path.suffix.lower() == ".gif":
        PI = _pillow()
        if PI:   # Pillow seeks GIF frames reliably; ffmpeg's GIF seeking drops frames
            im = PI.open(path)
            total = max(1, int(getattr(im, "n_frames", 1)))
            last = max(dur, manifest.get("duration") or 0.0, 1e-6)
            out = []
            for t in picks:
                im.seek(min(total - 1, max(0, round(t / last * (total - 1)))))
                buf = io.BytesIO()
                im.convert("RGB").save(buf, "JPEG", quality=82)
                out.append((buf.getvalue(), t))
            return out
    ff = _ffmpeg()
    if ff:
        data = _extract_video(ff, path, picks)
        return [(b, t) for b, t in zip(data, picks) if b]
    raise ToolError("ffmpeg (or Pillow for GIF) is required to read frames from this recording")


def _storyboard_content(items: list[tuple[bytes, float]], note: dict, cell_w: int) -> list:
    items = items[:12]
    sheet = _sheet([(data, f"{t:.2f}s") for data, t in items], cell_w=cell_w, cols=3)
    content: list = [json.dumps(note, ensure_ascii=False)]
    if sheet:
        content.insert(0, Image(data=sheet, format="jpeg"))
    else:
        content = [Image(data=data, format="jpeg") for data, _ in items[:6]] + content
    return content


# -- recording tools ---------------------------------------------------------------------------
@tool(group="media", scope="files.write", risk="medium", timeout=300,
      security="Captures the live page (or one element/region) into the sandbox. Recordings can contain private data; "
               "no audio, no microphone, nothing leaves the sandbox.")
async def record_video(ctx, seconds: float = 5.0, fps: float = 5.0, ref: str = "",
                       x: float = -1, y: float = -1, width: int = 0, height: int = 0,
                       scale_width: int = 0, quality: int = 60, bitrate: str = "",
                       format: Literal["auto", "mp4", "webm", "gif", "frames"] = "auto",
                       name: str = "") -> list:
    """Record the page for `seconds` at `fps`, save it in the sandbox, and return a labelled storyboard of the key frames.

    Record the viewport by default, or one element (`ref` from snapshot) or a rectangle (x, y, width, height).
    `scale_width` shrinks the output (0 = native), `quality` is 30-90 and `bitrate` looks like 800k/1M.
    `format` auto-picks mp4 when ffmpeg is installed, otherwise gif. For an open-ended recording while you
    keep working, use start_recording / stop_recording instead."""
    rec = await _start(ctx, seconds, fps, ref, x, y, width, height, scale_width, quality, bitrate, format, name)
    try:
        await rec.done.wait()
        if rec.error:
            raise rec.error
        return await asyncio.to_thread(_encode, rec)
    finally:
        rec.abort()


@tool(group="media", scope="files.write", risk="medium",
      security="Starts a live-page screen recording into a temp dir; no audio, capped at 120 s. Stop it to save.")
async def start_recording(ctx, seconds: float = 0.0, fps: float = 5.0, ref: str = "",
                          x: float = -1, y: float = -1, width: int = 0, height: int = 0,
                          scale_width: int = 0, quality: int = 60, bitrate: str = "",
                          format: Literal["auto", "mp4", "webm", "gif", "frames"] = "auto",
                          name: str = "") -> str:
    """Start recording while you keep driving the page; call stop_recording to save and get a storyboard.

    Defaults are the standard profile: whole viewport, 5 fps, quality 60, native size, mp4 if ffmpeg
    exists. `seconds` 0 means record until stop_recording (hard cap 120 s). Everything is optional, so
    `start_recording()` then `stop_recording()` uses the defaults. Pass ref/x/y/width/height to record
    only one element or rectangle."""
    rec = await _start(ctx, seconds, fps, ref, x, y, width, height, scale_width, quality, bitrate, format, name)
    where = (f"region {rec.region['width']:.0f}x{rec.region['height']:.0f} at ({rec.region['x']:.0f},{rec.region['y']:.0f})"
             if rec.region else "whole viewport")
    return (f"Recording {where} at up to {rec.fps:g} fps ({rec.fmt} output). "
            f"Call stop_recording when done; it saves to the sandbox and returns a storyboard.")


@tool(group="media", scope="files.write", risk="medium", timeout=300,
      security="Stops the current recording and writes it into the sandbox downloads/videos dir.")
async def stop_recording(ctx) -> list:
    """Stop the running recording, save the video (or GIF/frames), and return a labelled storyboard."""
    rec = getattr(ctx.browser, "recording", None)
    if rec is None:
        raise ToolError("no recording is running")
    try:
        await rec.finish()
        return await asyncio.to_thread(_encode, rec)
    finally:
        rec.abort()


@tool(group="media", scope="files.read", security="Lists recording files inside the sandbox videos dir only.")
async def list_recordings(ctx) -> str:
    """Saved recordings (name, format, duration, size) in the sandbox videos dir."""
    vd = _videos_dir(ctx.settings)
    rows = []
    for p in sorted(vd.iterdir()):
        if p.name.endswith(".json"):
            continue
        m = _read_manifest(p)
        size = m.get("size")
        if size is None:
            size = sum(f.stat().st_size for f in p.glob("*.jpg")) if p.is_dir() else p.stat().st_size
        rows.append(f"{p.name} | {m.get('format', p.suffix.lstrip('.') or 'frames')} | "
                    f"{float(m.get('duration') or 0):.1f}s | {int(size) // 1024} KB")
    return "\n".join(rows) or "(none)"


@tool(group="media", scope="files.read", security="Reads only files inside the sandbox videos dir; returns images.")
async def video_frames(ctx, filename: str, start: float = 0.0, end: float = 0.0, count: int = 9,
                       scale_width: int = 480) -> list:
    """Return a labelled storyboard of `count` frames between `start` and `end` seconds of a saved recording.

    `end` 0 means the end of the recording. Use it to inspect exactly what happened in a particular
    moment (for example `start=3, end=6`)."""
    start = max(0.0, float(start))
    end = max(start, float(end))
    count = max(2, min(12, int(count)))
    scale_width = max(120, min(960, int(scale_width or 480)))
    path, manifest = _resolve_recording(ctx.settings, filename)
    items = await asyncio.to_thread(_frames_between, ctx.settings, path, manifest, start, end, count)
    if not items:
        raise ToolError("no frames in that time range")
    note = {"file": path.name, "start": start, "end": end or manifest.get("duration", 0),
            "frames": [round(t, 2) for _, t in items]}
    return _storyboard_content(items, note, scale_width)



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
