"""Screen recording tools: fixed clips, start/stop, region capture, storyboards and saved frames."""
import asyncio
import json
import os

import pytest
from mcp.server.fastmcp.utilities.types import Image

from conftest import call
from mcp_browser_agent.runtime import ToolError

PAGE = ("<body style='margin:0;background:#123'>"
        "<button id=box style='width:160px;height:90px;background:#e33;border:0'></button>"
        "<h1 id=title style='color:#fff'>recording test</h1></body>")


def videos(home):
    return os.path.join(str(home), "downloads", "videos")


def manifest_of(home, name):
    with open(os.path.join(videos(home), name + ".json"), encoding="utf-8") as fh:
        return json.load(fh)


async def test_record_video_saves_clip_and_returns_storyboard(env, home):
    rt, bm = env
    page = await bm.active_page()
    await page.set_content(PAGE)
    out = await call(rt, "record_video", seconds=1.0, fps=4, quality=55, name="clip")
    assert isinstance(out, list) and isinstance(out[0], Image) and out[0]._format == "jpeg"
    meta = json.loads(out[-1])
    assert meta["format"] in ("mp4", "webm", "gif", "frames")
    assert meta["frames"] >= 2 and 0.5 <= meta["duration"] <= 3.0
    path = meta["path"]
    assert os.path.isfile(path) and os.path.getsize(path) > 0
    saved = manifest_of(home, os.path.basename(path))
    assert saved["requested"]["fps"] == 4 and saved["requested"]["quality"] == 55
    listed = await call(rt, "list_recordings")
    assert os.path.basename(path) in listed and "mp4" in listed
    # the whole thing can be re-read as a storyboard, and a sub-range only
    frames = await call(rt, "video_frames", filename=os.path.basename(path), start=0.2, end=0.8, count=3)
    note = json.loads(frames[-1])
    assert isinstance(frames[0], Image) and len(note["frames"]) == 3
    assert note["frames"][0] == 0.2 and note["frames"][-1] == 0.8
    # the no-encoder fallback keeps a frame folder that video_frames can also read
    raw = await call(rt, "record_video", seconds=0.4, fps=3, format="frames", name="sheet")
    rmeta = json.loads(raw[-1])
    assert rmeta["format"] == "frames" and os.path.isdir(rmeta["path"])
    assert manifest_of(home, "sheet.frames")["format"] == "frames"
    part = await call(rt, "video_frames", filename="sheet.frames", count=2)
    assert isinstance(part[0], Image) and len(json.loads(part[-1])["frames"]) == 2


async def test_start_stop_defaults_and_region_capture(env, home):
    rt, bm = env
    page = await bm.active_page()
    await page.set_content(PAGE)
    assert "Recording whole viewport" in await call(rt, "start_recording")
    await asyncio.sleep(0.7)
    out = await call(rt, "stop_recording")
    assert isinstance(out[0], Image)
    meta = json.loads(out[-1])
    assert meta["requested"]["fps"] == 5 and meta["requested"]["quality"] == 60
    assert meta["width"] == 1280 or meta["width"] > 0
    # a custom element/rectangle is honoured, and so is a custom fps + bitrate + scale
    ref = await page.get_attribute("#box", "data-mba-ref")
    if not ref:
        await call(rt, "snapshot")
        ref = await page.get_attribute("#box", "data-mba-ref")
    from mcp_browser_agent.tools.media import _ffmpeg
    fmt = "webm" if _ffmpeg() else "gif"
    clip = await call(rt, "record_video", seconds=0.6, fps=3, ref=ref, scale_width=160,
                      bitrate="200k" if fmt == "webm" else "", format=fmt, name="tiny")
    cmeta = json.loads(clip[-1])
    assert cmeta["format"] == fmt and cmeta["width"] == 160
    assert cmeta["region"]["width"] == 160 and cmeta["region"]["height"] == 90
    if fmt == "webm":
        assert cmeta["requested"]["bitrate"] == "200k"
    assert cmeta["requested"]["scale_width"] == 160


async def test_record_video_handles_odd_region_dimensions(env, home):
    """x264 rejects odd frame sizes (Termux/phone viewports and cropped regions are often odd)."""
    from mcp_browser_agent.tools.media import _ffmpeg
    if not _ffmpeg():
        pytest.skip("ffmpeg not installed")
    rt, bm = env
    page = await bm.active_page()
    await page.set_content(PAGE)
    out = await call(rt, "record_video", seconds=0.7, fps=4, quality=55, name="odd",
                     x=0, y=0, width=101, height=51, format="mp4")
    meta = json.loads(out[-1])
    assert meta["format"] == "mp4" and meta["width"] == 101 and meta["height"] == 51
    assert os.path.getsize(meta["path"]) > 0


async def test_recording_validation_and_stop_without_recording(env):
    rt, _ = env
    for kw, msg in [({"seconds": 999}, "seconds"), ({"fps": 99}, "fps"),
                    ({"fps": 10, "seconds": 60}, "frames"),
                    ({"quality": 5}, "quality"), ({"scale_width": 9}, "scale_width"),
                    ({"bitrate": "fast"}, "bitrate")]:
        with pytest.raises(ToolError, match=msg):
            await call(rt, "record_video", **kw)
    with pytest.raises(ToolError, match="no recording"):
        await call(rt, "stop_recording")
    assert await call(rt, "list_recordings") == "(none)"
