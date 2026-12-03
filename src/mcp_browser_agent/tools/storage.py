import json

from ..plugins import tool
from ..runtime import ToolError

_KINDS = ("localStorage", "sessionStorage")


def _kind(k):
    if k not in _KINDS:
        raise ToolError("kind must be localStorage or sessionStorage")
    return k


@tool(group="storage", scope="storage.read", risk="medium", security="Keys only by default; values may contain tokens, so they need include_values (approval in SAFE mode).")
async def storage_get(ctx, kind: str = "localStorage", key: str = "", include_values: bool = False) -> str:
    """Read web storage of the current origin."""
    if include_values:
        await ctx.confirm("Reveal web-storage VALUES (may contain tokens)", risk="high")
    page = await ctx.page()
    d = await page.evaluate(f"() => Object.fromEntries(Object.entries({_kind(kind)}))")
    if key:
        d = {key: d.get(key)}
    if not include_values:
        d = {k: "***" for k in d}
    return ctx.wrap(json.dumps(d, indent=1)[:8000], page.url)


@tool(group="storage", scope="storage.write", risk="high", security="Writes page storage (can alter app/login state). Approval in SAFE mode.")
async def storage_set(ctx, key: str, value: str, kind: str = "localStorage") -> str:
    """Set a web-storage item."""
    ctx.mark_secret("value")
    await (await ctx.page()).evaluate(f"([k,v]) => {_kind(kind)}.setItem(k,v)", [key, value])
    return "Set."


@tool(group="storage", scope="storage.write", risk="high", security="Deletes a storage item. Approval in SAFE mode.")
async def storage_remove(ctx, key: str, kind: str = "localStorage") -> str:
    """Remove a web-storage item."""
    await (await ctx.page()).evaluate(f"k => {_kind(kind)}.removeItem(k)", key)
    return "Removed."


@tool(group="storage", scope="storage.write", risk="high", security="Clears a storage area for this origin. Approval in SAFE mode.")
async def storage_clear(ctx, kind: str = "localStorage") -> str:
    """Clear localStorage or sessionStorage for the current origin."""
    await (await ctx.page()).evaluate(f"() => {_kind(kind)}.clear()")
    return "Cleared."


@tool(group="storage", scope="storage.read", security="Database names only.")
async def indexeddb_list(ctx) -> str:
    """List IndexedDB database names of the current origin."""
    page = await ctx.page()
    names = await page.evaluate("async () => (await indexedDB.databases()).map(d => d.name + ' v' + d.version)")
    return ctx.wrap("\n".join(names) or "(none)", page.url)


@tool(group="storage", scope="storage.write", risk="high", security="Deletes an IndexedDB database. Approval in SAFE mode.")
async def indexeddb_delete(ctx, name: str) -> str:
    """Delete an IndexedDB database."""
    await (await ctx.page()).evaluate("n => new Promise((res, rej) => { const r = indexedDB.deleteDatabase(n); r.onsuccess = res; r.onerror = rej; })", name)
    return "Deleted."
