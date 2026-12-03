from ..plugins import tool
from ..runtime import ToolError


@tool(group="ocr", scope="browser.read", risk="medium",
      security="Optional: needs `pip install mcp-browser-agent[ocr]` plus the tesseract binary. Runs locally; OCR text is page-derived so it is fenced as untrusted.")
async def ocr_screenshot(ctx, ref: str = "", lang: str = "eng") -> str:
    """OCR the viewport (or an element) and return the text."""
    try:
        import io
        import pytesseract
        from PIL import Image as PI
    except ImportError:
        raise ToolError("OCR not installed: pip install 'mcp-browser-agent[ocr]' and install tesseract")
    page = await ctx.page()
    data = await (await ctx.browser.locator(page, ref=ref)).screenshot() if ref else await page.screenshot()
    try:
        text = pytesseract.image_to_string(PI.open(io.BytesIO(data)), lang=lang[:20])
    except pytesseract.TesseractNotFoundError:
        raise ToolError("tesseract binary not found")
    return ctx.wrap(text, page.url)
