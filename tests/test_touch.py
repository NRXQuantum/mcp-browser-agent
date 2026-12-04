"""Live View with real touch emulation: tap, auto-takeover, mobile keyboard, long-press hold, drag, tap-to-hold toggle."""
import asyncio

from playwright.async_api import async_playwright

from conftest import call
from test_web import TOKEN, live, until  # noqa: F401  (live is a fixture)


def js(expr):
    return "() => " + expr


async def test_touch_tap_keyboard_longpress(live, site):
    rt, bm = live.rt, live.bm
    rt.allowed_once.add("127.0.0.1")
    await call(rt, "navigate", url=site)
    page = await bm.active_page()
    async with async_playwright() as pw:
        b = await pw.chromium.launch(args=["--no-sandbox"])
        ctx = await b.new_context(viewport={"width": 390, "height": 800}, has_touch=True, is_mobile=True, device_scale_factor=2)
        pg = await ctx.new_page()
        await pg.goto(f"{live.base}/#token={TOKEN}")
        await pg.wait_for_selector("#app:not(.hidden)")
        await until(pg, js("document.getElementById('screen').src.startsWith('data:image/jpeg')"))
        vp = bm.pages[bm.active].viewport_size
        target = await page.locator("#name").bounding_box()

        async def stage_xy(x, y):
            box = await pg.locator("#screen").bounding_box()
            return box["x"] + x / vp["width"] * box["width"], box["y"] + y / vp["height"] * box["height"]

        # 1) the first touch while the agent drives takes over (and is not forwarded)
        sx, sy = await stage_xy(target["x"] + 5, target["y"] + 5)
        await pg.touchscreen.tap(sx, sy)
        await until(pg, js("document.getElementById('status').innerText.includes('YOU')"))
        assert rt.takeover
        # 2) tapping a text field clicks it AND opens the on-screen keyboard (hidden textarea gets focus)
        await pg.touchscreen.tap(sx, sy)
        await until(pg, js("document.activeElement && document.activeElement.id === 'kbd'"))
        assert await page.evaluate("document.activeElement && document.activeElement.id") == "name"
        # 3) soft-keyboard typing is forwarded
        await pg.keyboard.type("Hi")
        await asyncio.sleep(0.5)
        assert await page.input_value("#name") == "Hi"
        await pg.keyboard.press("Backspace")
        await asyncio.sleep(0.4)
        assert await page.input_value("#name") == "H"
        # 4) long-press = real mouse-down that stays down until the finger lifts
        cdp = await ctx.new_cdp_session(pg)
        lx, ly = await stage_xy(5, 5)
        await cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": lx, "y": ly}]})
        await asyncio.sleep(0.8)
        await until(pg, js("!document.getElementById('holdBadge').classList.contains('hidden')"))
        assert "left" in bm.buttons
        mx, my = await stage_xy(200, 150)
        await cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": mx, "y": my}]})
        await cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        await until(pg, js("document.getElementById('holdBadge').classList.contains('hidden')"))
        assert not bm.buttons
        await b.close()


async def test_hold_toggle_and_release_on_takeover_end(live, site):
    rt, bm = live.rt, live.bm
    rt.allowed_once.add("127.0.0.1")
    await call(rt, "navigate", url=site)
    async with async_playwright() as pw:
        b = await pw.chromium.launch(args=["--no-sandbox"])
        ctx = await b.new_context(viewport={"width": 390, "height": 800}, has_touch=True, is_mobile=True)
        pg = await ctx.new_page()
        await pg.goto(f"{live.base}/#token={TOKEN}")
        await pg.wait_for_selector("#app:not(.hidden)")
        await pg.tap("#btnTake")
        await until(pg, js("document.getElementById('status').innerText.includes('YOU')"))
        await pg.tap("#btnHold")
        box = await pg.locator("#screen").bounding_box()
        await pg.touchscreen.tap(box["x"] + 20, box["y"] + 20)
        await until(pg, js("!document.getElementById('holdBadge').classList.contains('hidden')"))
        assert "left" in bm.buttons
        await pg.tap("#btnTake")                                   # leaving takeover must never leave a button stuck down
        await until(pg, js("document.getElementById('holdBadge').classList.contains('hidden')"))
        assert not bm.buttons
        await b.close()
