import base64
import mimetypes
import os
import pathlib
import re
import struct
import tarfile
import zipfile
from datetime import UTC, datetime
from typing import Any

MAX_TEXT_PREVIEW_BYTES = 512 * 1024
MAX_HEX_CHUNK_BYTES = 16 * 1024
MAX_STRINGS_SCAN_BYTES = 128 * 1024
MAX_STRINGS_COUNT = 250
MAX_ARCHIVE_ENTRIES = 1000
MAX_ARCHIVE_MEMBER_BYTES = 10 * 1024 * 1024

_CUSTOM_MIME_TYPES: dict[str, str] = {
    ".avif": "image/avif",
    ".bash": "text/x-shellscript",
    ".bat": "text/plain",
    ".c": "text/x-c",
    ".cfg": "text/plain",
    ".cmd": "text/plain",
    ".conf": "text/plain",
    ".cpp": "text/x-c++",
    ".cs": "text/x-csharp",
    ".css": "text/css",
    ".csv": "text/csv",
    ".dockerfile": "text/plain",
    ".env": "text/plain",
    ".flac": "audio/flac",
    ".go": "text/x-go",
    ".h": "text/x-c",
    ".hpp": "text/x-c++",
    ".htm": "text/html",
    ".html": "text/html",
    ".ini": "text/plain",
    ".java": "text/x-java",
    ".js": "text/javascript",
    ".json": "application/json",
    ".jsonl": "application/x-ndjson",
    ".jsx": "text/javascript",
    ".log": "text/plain",
    ".m4a": "audio/mp4",
    ".markdown": "text/markdown",
    ".md": "text/markdown",
    ".mjs": "text/javascript",
    ".mkv": "video/x-matroska",
    ".mov": "video/quicktime",
    ".mp3": "audio/mpeg",
    ".mp4": "video/mp4",
    ".ogg": "audio/ogg",
    ".ogv": "video/ogg",
    ".pdf": "application/pdf",
    ".php": "text/x-php",
    ".ps1": "text/x-powershell",
    ".py": "text/x-python",
    ".rb": "text/x-ruby",
    ".rs": "text/x-rust",
    ".scss": "text/x-scss",
    ".sh": "text/x-shellscript",
    ".sql": "text/x-sql",
    ".svg": "image/svg+xml",
    ".tar": "application/x-tar",
    ".tgz": "application/gzip",
    ".toml": "application/toml",
    ".ts": "text/typescript",
    ".tsv": "text/tab-separated-values",
    ".tsx": "text/typescript",
    ".txt": "text/plain",
    ".wav": "audio/wav",
    ".webm": "video/webm",
    ".webp": "image/webp",
    ".xml": "application/xml",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".zip": "application/zip",
}

_EXTENSION_TO_LANGUAGE: dict[str, str] = {
    ".bash": "bash",
    ".bat": "batch",
    ".c": "c",
    ".cfg": "ini",
    ".cmd": "batch",
    ".conf": "ini",
    ".cpp": "cpp",
    ".cs": "csharp",
    ".css": "css",
    ".csv": "csv",
    ".dockerfile": "dockerfile",
    ".env": "ini",
    ".go": "go",
    ".h": "c",
    ".hpp": "cpp",
    ".htm": "html",
    ".html": "html",
    ".ini": "ini",
    ".java": "java",
    ".js": "javascript",
    ".json": "json",
    ".jsonl": "json",
    ".jsx": "javascript",
    ".log": "plaintext",
    ".markdown": "markdown",
    ".md": "markdown",
    ".mjs": "javascript",
    ".php": "php",
    ".ps1": "powershell",
    ".py": "python",
    ".rb": "ruby",
    ".rs": "rust",
    ".scss": "css",
    ".sh": "bash",
    ".sql": "sql",
    ".svg": "xml",
    ".toml": "toml",
    ".ts": "typescript",
    ".tsv": "csv",
    ".tsx": "typescript",
    ".txt": "plaintext",
    ".xml": "xml",
    ".yaml": "yaml",
    ".yml": "yaml",
}

_SPECIAL_TEXT_FILENAMES = {
    "dockerfile",
    "makefile",
    "readme",
    "license",
    "changelog",
    ".gitignore",
    ".dockerignore",
    ".env",
    ".editorconfig",
}

_IMAGE_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".ico",
    ".avif",
    ".svg",
}
_AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac", ".opus"}
_VIDEO_EXTENSIONS = {".mp4", ".webm", ".ogv", ".mov", ".m4v", ".mkv"}
_ARCHIVE_SUFFIXES = (
    ".zip",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tbz2",
    ".tar.xz",
    ".txz",
)

_ELF_MACHINES = {
    0x03: "x86",
    0x28: "ARM",
    0x3E: "x86_64",
    0xB7: "ARM64",
    0xF3: "RISC-V",
}
_PE_MACHINES = {
    0x014C: "x86 (i386)",
    0x8664: "x86_64 (AMD64)",
    0xAA64: "ARM64",
    0x01C0: "ARM",
}

_ASCII_STRINGS_RE = re.compile(rb"[\x20-\x7e]{4,}")


class InvalidSubpathError(ValueError):
    """Raised when a requested directory subpath is invalid or escapes the root."""


class ArchiveInspectionError(ValueError):
    """Raised when a file cannot be inspected as a supported archive."""


def sanitize_filename(name: str, fallback: str = "resource") -> str:
    cleaned = pathlib.PureWindowsPath(name).name
    if cleaned in ("", ".", ".."):
        return fallback
    return cleaned


def resolve_subpath(root: pathlib.Path, subpath: str) -> pathlib.Path:
    """Resolve a relative subpath within a repository directory, blocking escapes."""
    if "\x00" in subpath:
        raise InvalidSubpathError("Path contains null bytes.")

    normalized = subpath.replace("\\", "/").strip("/")
    if not normalized:
        return root.resolve(strict=True)

    parts = normalized.split("/")
    for part in parts:
        if part in ("", ".", "..") or ":" in part:
            raise InvalidSubpathError(f"Invalid path segment: {part!r}")

    root_resolved = root.resolve(strict=True)
    current = root_resolved
    for part in parts:
        candidate = current / part
        if candidate.is_symlink():
            resolved_target = candidate.resolve(strict=True)
            if not resolved_target.is_relative_to(root_resolved):
                raise InvalidSubpathError("Path escapes the repository directory.")
        current = candidate

    target_resolved = current.resolve(strict=True)
    if not target_resolved.is_relative_to(root_resolved):
        raise InvalidSubpathError("Path escapes the repository directory.")
    return target_resolved


def _parse_pe_signature(header: bytes) -> str | None:
    if len(header) < 64 or not header.startswith(b"MZ"):
        return None
    pe_offset = struct.unpack_from("<I", header, 0x3C)[0]
    if pe_offset + 24 > len(header):
        return "DOS / PE executable (MZ)"
    if header[pe_offset : pe_offset + 4] != b"PE\x00\x00":
        return "DOS executable (MZ)"
    machine, num_sections = struct.unpack_from("<HH", header, pe_offset + 4)
    characteristics = struct.unpack_from("<H", header, pe_offset + 22)[0]
    arch = _PE_MACHINES.get(machine, f"0x{machine:04x}")
    kind = "DLL" if (characteristics & 0x2000) else "EXE"
    return f"Windows PE {kind} ({arch}, {num_sections} sections)"


def _parse_elf_signature(header: bytes) -> str | None:
    if len(header) < 20 or not header.startswith(b"\x7fELF"):
        return None
    ei_class = (
        "64-bit" if header[4] == 2 else "32-bit" if header[4] == 1 else "unknown-bit"
    )
    endian = "<" if header[5] == 1 else ">"
    e_type, e_machine = struct.unpack_from(f"{endian}HH", header, 16)
    type_name = {
        1: "relocatable",
        2: "executable",
        3: "shared object / PIE",
        4: "core",
    }.get(e_type, f"type {e_type}")
    arch = _ELF_MACHINES.get(e_machine, f"machine 0x{e_machine:x}")
    return f"ELF {ei_class} {type_name} ({arch})"


def sniff_magic(header: bytes) -> tuple[str | None, str | None]:
    """Return (human_signature, inferred_mime) from the leading bytes of a file."""
    if not header:
        return ("Empty file", None)

    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        dims = ""
        if len(header) >= 24 and header[12:16] == b"IHDR":
            width, height = struct.unpack_from(">II", header, 16)
            dims = f" ({width}x{height})"
        return (f"PNG image{dims}", "image/png")

    if header.startswith(b"\xff\xd8\xff"):
        return ("JPEG image", "image/jpeg")

    if header.startswith((b"GIF87a", b"GIF89a")):
        dims = ""
        if len(header) >= 10:
            width, height = struct.unpack_from("<HH", header, 6)
            dims = f" ({width}x{height})"
        return (f"GIF image{dims}", "image/gif")

    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return ("WebP image", "image/webp")

    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return ("WAV audio", "audio/wav")

    if header.startswith(b"BM") and len(header) >= 26:
        return ("BMP image", "image/bmp")

    if header.startswith(b"%PDF-"):
        version = header[5:8].decode("ascii", errors="ignore")
        return (f"PDF document (v{version})", "application/pdf")

    if header.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return ("ZIP archive", "application/zip")

    if header.startswith(b"\x1f\x8b"):
        return ("GZIP compressed data", "application/gzip")

    if header.startswith(b"BZh"):
        return ("BZIP2 compressed data", "application/x-bzip2")

    if header.startswith(b"\xfd7zXZ\x00"):
        return ("XZ compressed data", "application/x-xz")

    if len(header) >= 265 and header[257:262] == b"ustar":
        return ("POSIX tar archive", "application/x-tar")

    if header.startswith(b"SQLite format 3\x00"):
        return ("SQLite 3 database", "application/vnd.sqlite3")

    if elf := _parse_elf_signature(header):
        return (elf, "application/x-elf")

    if pe := _parse_pe_signature(header):
        return (pe, "application/vnd.microsoft.portable-executable")

    if header[:4] in (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe"):
        return ("Mach-O 32-bit binary", "application/x-mach-binary")
    if header[:4] in (b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe"):
        return ("Mach-O 64-bit binary", "application/x-mach-binary")
    if header[:4] == b"\xca\xfe\xba\xbe":
        return ("Mach-O Universal / Java class", "application/octet-stream")

    if header.startswith(b"OggS"):
        return ("Ogg media container", "audio/ogg")
    if header.startswith(b"fLaC"):
        return ("FLAC audio", "audio/flac")
    if header.startswith(b"ID3") or header[:2] in (
        b"\xff\xfb",
        b"\xff\xf3",
        b"\xff\xf2",
    ):
        return ("MP3 audio", "audio/mpeg")
    if len(header) >= 12 and header[4:8] == b"ftyp":
        return ("ISO BMFF / MP4 media", "video/mp4")
    if header.startswith(b"\x1a\x45\xdf\xa3"):
        return ("Matroska / WebM media", "video/webm")

    stripped = header.lstrip()
    if stripped.startswith(b"<svg") or (
        stripped.startswith(b"<?xml") and b"<svg" in header[:1024]
    ):
        return ("SVG vector image", "image/svg+xml")

    return (None, None)


def _looks_like_text(sample: bytes) -> bool:
    if not sample:
        return True
    if b"\x00" in sample:
        return False
    try:
        decoded = sample.decode("utf-8")
    except UnicodeDecodeError:
        # Handle a multi-byte UTF-8 sequence split right at the sample boundary.
        try:
            decoded = sample[:-4].decode("utf-8")
        except UnicodeDecodeError:
            return False
    control_count = sum(
        1 for ch in decoded if ord(ch) < 32 and ch not in ("\n", "\r", "\t", "\f", "\b")
    )
    return (control_count / max(len(decoded), 1)) < 0.05


def _archive_format_for_name(display_name: str, header: bytes) -> str | None:
    lower = display_name.lower()
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith((".tar.gz", ".tgz")):
        return "gztar"
    if lower.endswith((".tar.bz2", ".tbz2")):
        return "bztar"
    if lower.endswith((".tar.xz", ".txz")):
        return "xztar"
    if lower.endswith(".tar"):
        return "tar"
    if header.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "zip"
    if len(header) >= 265 and header[257:262] == b"ustar":
        return "tar"
    return None


def detect_file_info(path: pathlib.Path, display_name: str) -> dict[str, Any]:
    """Detect MIME type, preview kind, language, and magic signature for a file."""
    lower_name = display_name.lower()
    ext = pathlib.PureWindowsPath(lower_name).suffix
    base_name = pathlib.PureWindowsPath(lower_name).name

    header = b""
    try:
        with path.open("rb") as file:
            header = file.read(8192)
    except OSError:
        pass

    signature, sniffed_mime = sniff_magic(header)
    guessed_mime = _CUSTOM_MIME_TYPES.get(ext) or mimetypes.guess_type(display_name)[0]
    mime_type = guessed_mime or sniffed_mime or "application/octet-stream"
    language = _EXTENSION_TO_LANGUAGE.get(ext)

    archive_format = _archive_format_for_name(display_name, header)

    if ext in _IMAGE_EXTENSIONS or (
        mime_type.startswith("image/") and ext not in (".psd",)
    ):
        preview_kind = "image"
        category = "image"
    elif ext == ".pdf" or mime_type == "application/pdf":
        preview_kind = "pdf"
        category = "document"
    elif ext in _VIDEO_EXTENSIONS or mime_type.startswith("video/"):
        preview_kind = "video"
        category = "media"
    elif ext in _AUDIO_EXTENSIONS or mime_type.startswith("audio/"):
        preview_kind = "audio"
        category = "media"
    elif ext in (".md", ".markdown"):
        preview_kind = "markdown"
        category = "document"
        language = "markdown"
    elif ext in (".csv", ".tsv"):
        preview_kind = "csv"
        category = "document"
        language = "csv"
    elif ext in (".json", ".jsonl"):
        preview_kind = "json"
        category = "code"
        language = "json"
    elif ext in (".html", ".htm"):
        preview_kind = "html"
        category = "code"
        language = "html"
    elif archive_format is not None or lower_name.endswith(_ARCHIVE_SUFFIXES):
        preview_kind = "archive"
        category = "archive"
    elif (
        ext in _EXTENSION_TO_LANGUAGE
        or base_name in _SPECIAL_TEXT_FILENAMES
        or mime_type.startswith("text/")
        or _looks_like_text(header)
    ):
        preview_kind = "code" if language else "text"
        category = "code" if language and language != "plaintext" else "document"
        if mime_type == "application/octet-stream":
            mime_type = "text/plain"
        if not signature and header:
            signature = "UTF-8 text"
    else:
        preview_kind = "binary"
        category = "binary"

    return {
        "mime_type": mime_type,
        "preview_kind": preview_kind,
        "category": category,
        "language": language or ("plaintext" if preview_kind == "text" else None),
        "signature": signature or mime_type,
        "archive_format": archive_format,
    }


def list_directory_entries(root: pathlib.Path, subpath: str = "") -> dict[str, Any]:
    """List immediate children of a directory (or subdirectory) within a resource."""
    target = resolve_subpath(root, subpath)
    if not target.is_dir():
        raise InvalidSubpathError("Requested path is not a directory.")

    root_resolved = root.resolve(strict=True)
    normalized_subpath = (
        "" if target == root_resolved else target.relative_to(root_resolved).as_posix()
    )

    entries: list[dict[str, Any]] = []
    with os.scandir(target) as iterator:
        for entry in iterator:
            entry_path = pathlib.Path(entry.path)
            try:
                resolved = entry_path.resolve(strict=True)
                if not resolved.is_relative_to(root_resolved):
                    continue
                stat_result = resolved.stat()
            except OSError:
                continue

            rel_path = resolved.relative_to(root_resolved).as_posix()
            is_dir = resolved.is_dir()
            if is_dir:
                try:
                    child_count = sum(1 for _ in os.scandir(resolved))
                except OSError:
                    child_count = 0
                entries.append(
                    {
                        "name": entry.name,
                        "rel_path": rel_path,
                        "is_directory": True,
                        "size": None,
                        "item_count": child_count,
                        "datetime_modified": datetime.fromtimestamp(
                            stat_result.st_mtime, UTC
                        ).isoformat(),
                        "mime_type": "inode/directory",
                        "preview_kind": "directory",
                        "category": "directory",
                        "language": None,
                        "signature": f"Directory ({child_count} item{'s' if child_count != 1 else ''})",
                    }
                )
            else:
                info = detect_file_info(resolved, entry.name)
                entries.append(
                    {
                        "name": entry.name,
                        "rel_path": rel_path,
                        "is_directory": False,
                        "size": stat_result.st_size,
                        "item_count": None,
                        "datetime_modified": datetime.fromtimestamp(
                            stat_result.st_mtime, UTC
                        ).isoformat(),
                        **info,
                    }
                )

    entries.sort(key=lambda item: (not item["is_directory"], item["name"].lower()))
    return {
        "subpath": normalized_subpath,
        "entries": entries,
    }


def read_text_preview(
    path: pathlib.Path,
    max_bytes: int = MAX_TEXT_PREVIEW_BYTES,
) -> dict[str, Any]:
    total_size = path.stat().st_size
    with path.open("rb") as file:
        raw = file.read(max_bytes)

    truncated = total_size > len(raw)
    try:
        text = raw.decode("utf-8")
        encoding = "utf-8"
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
        encoding = "utf-8 (lossy)"

    return {
        "text": text,
        "encoding": encoding,
        "total_size": total_size,
        "preview_size": len(raw),
        "truncated": truncated,
        "line_count": text.count("\n") + (1 if text else 0),
    }


def read_hex_preview(
    path: pathlib.Path,
    offset: int = 0,
    length: int = 4096,
    include_strings: bool = False,
) -> dict[str, Any]:
    total_size = path.stat().st_size
    clamped_offset = max(0, min(offset, total_size))
    clamped_length = max(1, min(length, MAX_HEX_CHUNK_BYTES))

    with path.open("rb") as file:
        file.seek(clamped_offset)
        chunk = file.read(clamped_length)

        strings: list[str] | None = None
        if include_strings:
            file.seek(0)
            scan_bytes = file.read(MAX_STRINGS_SCAN_BYTES)
            strings = [
                match.group(0).decode("ascii")
                for match in _ASCII_STRINGS_RE.finditer(scan_bytes)
            ][:MAX_STRINGS_COUNT]

    return {
        "offset": clamped_offset,
        "length": len(chunk),
        "total_size": total_size,
        "data_b64": base64.b64encode(chunk).decode("ascii"),
        "strings": strings,
    }


def list_archive_entries(
    path: pathlib.Path,
    display_name: str,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
) -> dict[str, Any]:
    with path.open("rb") as file:
        header = file.read(512)
    archive_format = _archive_format_for_name(display_name, header)
    if archive_format is None:
        raise ArchiveInspectionError("Unsupported archive format.")

    entries: list[dict[str, Any]] = []
    truncated = False
    total_entries = 0

    if archive_format == "zip":
        try:
            with zipfile.ZipFile(path, "r") as zf:
                infos = zf.infolist()
                total_entries = len(infos)
                for info in infos[:max_entries]:
                    dt = datetime(*info.date_time, tzinfo=UTC).isoformat()
                    entries.append(
                        {
                            "name": info.filename,
                            "is_directory": info.is_dir(),
                            "size": info.file_size,
                            "compressed_size": info.compress_size,
                            "datetime_modified": dt,
                        }
                    )
                truncated = total_entries > max_entries
        except (zipfile.BadZipFile, OSError, ValueError) as exc:
            raise ArchiveInspectionError(f"Could not read ZIP archive: {exc}") from exc
    else:
        try:
            with tarfile.open(path, "r:*") as tf:
                members = tf.getmembers()
                total_entries = len(members)
                for member in members[:max_entries]:
                    entries.append(
                        {
                            "name": member.name,
                            "is_directory": member.isdir(),
                            "size": member.size,
                            "compressed_size": None,
                            "datetime_modified": datetime.fromtimestamp(
                                member.mtime, UTC
                            ).isoformat(),
                        }
                    )
                truncated = total_entries > max_entries
        except (tarfile.TarError, OSError, ValueError) as exc:
            raise ArchiveInspectionError(f"Could not read TAR archive: {exc}") from exc

    return {
        "archive_format": archive_format,
        "total_entries": total_entries,
        "truncated": truncated,
        "entries": entries,
    }


def read_archive_entry_bytes(
    path: pathlib.Path,
    display_name: str,
    member_name: str,
    max_bytes: int = MAX_ARCHIVE_MEMBER_BYTES,
) -> tuple[bytes, str]:
    with path.open("rb") as file:
        header = file.read(512)
    archive_format = _archive_format_for_name(display_name, header)
    if archive_format is None:
        raise ArchiveInspectionError("Unsupported archive format.")

    if archive_format == "zip":
        try:
            with zipfile.ZipFile(path, "r") as zf:
                try:
                    info = zf.getinfo(member_name)
                except KeyError:
                    raise FileNotFoundError(member_name) from None
                if info.is_dir():
                    raise ArchiveInspectionError("Cannot read directory entry bytes.")
                with zf.open(info, "r") as stream:
                    data = stream.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise ArchiveInspectionError(
                        f"Archive member exceeds the {max_bytes // (1024 * 1024)} MB limit."
                    )
                return data, sanitize_filename(member_name, fallback="entry")
        except (zipfile.BadZipFile, OSError, ValueError) as exc:
            raise ArchiveInspectionError(f"Could not read ZIP entry: {exc}") from exc
    else:
        try:
            with tarfile.open(path, "r:*") as tf:
                try:
                    member = tf.getmember(member_name)
                except KeyError:
                    raise FileNotFoundError(member_name) from None
                if not member.isfile():
                    raise ArchiveInspectionError("Entry is not a regular file.")
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise FileNotFoundError(member_name)
                with extracted:
                    data = extracted.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise ArchiveInspectionError(
                        f"Archive member exceeds the {max_bytes // (1024 * 1024)} MB limit."
                    )
                return data, sanitize_filename(member_name, fallback="entry")
        except (tarfile.TarError, OSError, ValueError) as exc:
            raise ArchiveInspectionError(f"Could not read TAR entry: {exc}") from exc
