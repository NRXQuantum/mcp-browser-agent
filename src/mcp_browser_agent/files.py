"""Download/upload sandbox helpers: safe names, executable blocking, magic-byte sniffing."""
from __future__ import annotations

import os
import re
import secrets
from pathlib import Path

BLOCKED_EXT = {
    "exe", "msi", "bat", "cmd", "com", "scr", "pif", "ps1", "psm1", "vbs", "vbe", "js", "jse", "wsf", "wsh", "hta",
    "jar", "apk", "aab", "app", "dmg", "pkg", "deb", "rpm", "sh", "bash", "zsh", "csh", "run", "bin", "lnk", "reg",
    "cpl", "dll", "so", "dylib", "appimage", "py", "pyc", "pl", "rb", "php", "command", "inf", "gadget", "msp", "mst",
    "scf", "url", "desktop", "workflow", "ipa", "xpi", "crx", "ocx", "sys", "drv", "elf",
}
WARN_EXT = {"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "iso", "img", "docm", "xlsm", "pptm", "html",
            "htm", "svg", "xhtml", "swf", "chm", "ps", "eps"}
_MAGIC = [(b"MZ", "Windows executable"), (b"\x7fELF", "ELF executable"), (b"#!", "script with shebang"),
          (b"\xcf\xfa\xed\xfe", "Mach-O executable"), (b"\xca\xfe\xba\xbe", "Mach-O/Java class"),
          (b"\xfe\xed\xfa", "Mach-O executable"), (b"dex\n", "Android DEX")]


def safe_filename(name: str, default: str = "download") -> str:
    name = os.path.basename((name or "").replace("\\", "/"))
    name = re.sub(r"[^\w.\- ]", "_", name, flags=re.UNICODE).strip(" .")
    name = re.sub(r"\.{2,}", ".", name)
    return (name or default)[:120]


def ext_of(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def classify(name: str, head: bytes = b"", allow_risky: bool = False) -> tuple[bool, str | None]:
    """Return (blocked, reason_or_warning). Also catches double extensions like invoice.pdf.exe."""
    parts = name.lower().split(".")[1:]
    if not allow_risky:
        for e in parts:
            if e in BLOCKED_EXT:
                return True, f"executable/script file type .{e} is blocked"
        for sig, label in _MAGIC:
            if head.startswith(sig):
                return True, f"content looks like a {label}"
    e = ext_of(name)
    if e in WARN_EXT:
        return False, f"file type .{e} can carry active or archived content; open with care"
    return False, None


def unique_path(directory: Path, name: str) -> Path:
    name = safe_filename(name)
    p = directory / name
    if p.exists():
        stem, dot, ext = name.rpartition(".")
        p = directory / (f"{stem}-{secrets.token_hex(3)}.{ext}" if dot else f"{name}-{secrets.token_hex(3)}")
    return p


def write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # no exec bit, never overwrite
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def inside(base: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False
