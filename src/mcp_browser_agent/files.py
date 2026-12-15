"""Download/upload sandbox helpers: safe names, executable blocking, magic-byte sniffing."""
from __future__ import annotations

import io
import os
import re
import secrets
import stat as statmod
import zipfile
from pathlib import Path, PurePosixPath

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


UPLOAD_IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp", "bmp"}
UPLOAD_VIDEO_EXT = {"mp4", "m4v", "mov", "webm", "mkv"}
UPLOAD_AUDIO_EXT = {"mp3", "wav", "m4a", "ogg", "oga"}
UPLOAD_TEXT_EXT = {"txt", "csv", "md", "json"}
UPLOAD_ARCHIVE_EXT = {"zip"}
UPLOAD_EXT = UPLOAD_IMAGE_EXT | UPLOAD_VIDEO_EXT | UPLOAD_AUDIO_EXT | UPLOAD_TEXT_EXT | {"pdf"} | UPLOAD_ARCHIVE_EXT
# A .zip is attached as-is (never extracted here), but its index is checked so it cannot carry
# active content or a decompression bomb to wherever it is uploaded.
MAX_ZIP_ENTRIES = 2000
MAX_ZIP_UNCOMPRESSED = 200 * 1024 * 1024
_MIME = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
    "webp": "image/webp", "bmp": "image/bmp", "mp4": "video/mp4", "m4v": "video/mp4",
    "mov": "video/quicktime", "webm": "video/webm", "mkv": "video/x-matroska",
    "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4", "ogg": "audio/ogg",
    "oga": "audio/ogg", "pdf": "application/pdf", "txt": "text/plain", "csv": "text/csv",
    "md": "text/markdown", "json": "application/json", "zip": "application/zip",
}


def check_zip(source) -> None:
    """Refuse a .zip that could smuggle active content or bomb an extractor.

    The archive is inspected, never extracted: every entry must be a plain file/folder with a safe
    relative path, no executables/scripts, macros, HTML/SVG or nested archives, no symlinks, and no
    encryption (an encrypted entry cannot be inspected). This covers the common "attach a zip"
    case without letting the upload sandbox park malware in the browser.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError) as e:
        raise ValueError(f"not a valid zip archive ({e})") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError(f"zip has more than {MAX_ZIP_ENTRIES} entries")
        total = 0
        for i in infos:
            if i.flag_bits & 0x1:
                raise ValueError(f"encrypted zip entry cannot be checked: {i.filename[:80]}")
            name = i.filename.replace("\\", "/")
            parts = PurePosixPath(name).parts
            if not parts or name.startswith("/") or (parts and ":" in parts[0]) or ".." in parts:
                raise ValueError(f"zip entry has an unsafe path: {i.filename[:80]}")
            if statmod.S_ISLNK(i.external_attr >> 16):
                raise ValueError(f"zip entry is a symlink: {i.filename[:80]}")
            for e in name.lower().split(".")[1:]:
                if e in BLOCKED_EXT:
                    raise ValueError(f"zip contains a blocked file type .{e}")
            e = ext_of(name)
            if e in WARN_EXT:
                raise ValueError(f"zip contains .{e}, which can carry active or archived content")
            total += i.file_size
            if total > MAX_ZIP_UNCOMPRESSED:
                raise ValueError(f"zip expands to more than {MAX_ZIP_UNCOMPRESSED // (1024 * 1024)} MB")
            if i.file_size > 10 * 1024 * 1024 and i.compress_size and i.file_size / i.compress_size > 200:
                raise ValueError(f"zip entry looks like a decompression bomb: {i.filename[:80]}")


def sniff_upload(name: str, head: bytes, data: bytes | None = None, path: Path | None = None) -> tuple[str, str]:
    """Validate an uploaded file by extension *and* magic bytes; return (kind, mime).

    Images, video, audio, PDF, plain text and checked .zip archives are accepted. HTML/SVG/scripts,
    unknown or mismatched content, and unsafe archives raise ValueError, so the live view cannot be
    used to park active content in the sandbox. A .zip needs its full contents (`data` or `path`).
    """
    ext = ext_of(name)
    if ext in BLOCKED_EXT:
        raise ValueError(f"executable/script file type .{ext} is blocked")
    if ext not in UPLOAD_EXT:
        raise ValueError("unsupported file type; use an image, video, audio, PDF, text file or .zip archive")
    for sig, label in _MAGIC:
        if head.startswith(sig):
            raise ValueError(f"content looks like a {label}")
    if ext in UPLOAD_ARCHIVE_EXT:
        if head[:4] not in (b"PK\x03\x04", b"PK\x05\x06"):
            raise ValueError("content does not look like a zip archive")
        source = path if path is not None else data
        if source is None:
            raise ValueError("a zip archive is checked from its full contents")
        check_zip(source)
        return "archive", _MIME["zip"]
    kind = ""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        kind = "image"
    elif head.startswith(b"\xff\xd8\xff") or head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        kind = "image"
    elif head.startswith(b"BM"):
        kind = "image"
    elif head.startswith(b"RIFF") and head[8:12] in (b"WEBP", b"WAVE"):
        kind = "image" if head[8:12] == b"WEBP" else "audio"
    elif head[4:8] == b"ftyp":
        kind = "audio" if ext in UPLOAD_AUDIO_EXT else "video"
    elif head.startswith(b"\x1a\x45\xdf\xa3"):           # EBML: WebM / Matroska
        kind = "video"
    elif head.startswith(b"OggS"):
        kind = "audio"
    elif head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and head[1] in (0xFB, 0xF3, 0xF2)):
        kind = "audio"
    elif head.startswith(b"%PDF"):
        kind = "pdf"
    elif ext in UPLOAD_TEXT_EXT and b"\0" not in head[:4096]:
        probe = head[:4096].lstrip().lower()
        if probe.startswith((b"<!doctype html", b"<html", b"<svg", b"<?xml", b"<script")):
            raise ValueError("content looks like active markup (HTML/SVG/XML/script)")
        kind = "text"
    else:
        raise ValueError("content does not look like a supported image, video, audio, PDF or text file")
    allowed = {"image": UPLOAD_IMAGE_EXT, "video": UPLOAD_VIDEO_EXT,
               "audio": UPLOAD_AUDIO_EXT, "text": UPLOAD_TEXT_EXT, "pdf": {"pdf"}}[kind]
    if ext not in allowed:
        raise ValueError(f"the file extension .{ext} does not match its {kind} content")
    return kind, _MIME.get(ext, "application/octet-stream")


def image_size(path: Path) -> tuple[int, int] | None:
    """(width, height) from an image header, without decoding pixels; None if unknown."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception:
        return None


def upload_meta(path: Path) -> dict:
    """Metadata for one file in the uploads dir (kind/mime from a small head read)."""
    with path.open("rb") as fh:
        head = fh.read(4096)
    try:
        kind, mime = sniff_upload(path.name, head, path=path)
    except ValueError as e:
        kind, mime = "blocked", str(e)
    meta = {"name": path.name, "size": path.stat().st_size, "kind": kind, "mime": mime}
    if kind == "image":
        meta["width"], meta["height"] = image_size(path) or (None, None)
    return meta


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
