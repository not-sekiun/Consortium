import codecs
import fnmatch
import os

_SEARCH_BOMS = {
    codecs.BOM_UTF8: "utf-8-sig",
    codecs.BOM_UTF16_LE: "utf-16",
    codecs.BOM_UTF16_BE: "utf-16",
}


def _is_real_dir(entry):
    is_junction = getattr(entry, "is_junction", lambda: False)
    return entry.is_dir(follow_symlinks=False) and not is_junction()


def _walk_entries(root, max_depth=None, exclude_dirs=(), warnings=None):
    stack = [(root, 1)]
    while stack:
        directory, depth = stack.pop()
        if max_depth is not None and depth > max_depth:
            continue
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            if warnings is not None:
                warnings.append(str(exc))
            continue

        subdirs = []
        for entry in entries:
            if _is_real_dir(entry):
                if any(fnmatch.fnmatch(entry.name, pat) for pat in exclude_dirs):
                    continue
                subdirs.append((entry.path, depth + 1))
            yield entry
        stack.extend(reversed(subdirs))


def _entry_type(entry):
    if entry.is_symlink():
        return "l"
    if entry.is_dir(follow_symlinks=False):
        return "d"
    return "f" if entry.is_file(follow_symlinks=False) else "?"


def _read_grep_lines(stream):
    head = stream.peek(8192)[:8192]
    encoding = next(
        (enc for bom, enc in _SEARCH_BOMS.items() if head.startswith(bom)),
        None,
    )
    if encoding is None:
        if b"\0" in head:
            return
        encoding = "utf-8"
    if encoding == "utf-16":
        reader = codecs.getreader(encoding)(stream, errors="replace")
        for line in reader:
            yield line.rstrip("\r\n")
    else:
        for raw in stream:
            yield raw.decode(encoding, errors="replace").rstrip("\r\n")


def _format_search_message(output_lines, warnings):
    parts = list(output_lines)
    if warnings:
        parts.extend(f"warning: {w}" for w in warnings)
    return "\n".join(parts)
