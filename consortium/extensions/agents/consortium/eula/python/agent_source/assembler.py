"""Stitches Eula Python agent core and selected capability files into one script."""

from collections.abc import Iterable
from pathlib import Path

ALL_CAPABILITIES: tuple[str, ...] = (
    "ping",
    "sleep",
    "disconnect",
    "kill",
    "delay",
    "shell",
    "download",
    "upload",
    "open",
    "cd",
    "pwd",
    "ls",
    "cat",
    "head",
    "tail",
    "find",
    "grep",
    "rm",
    "mv",
    "cp",
    "ps",
    "pkill",
)

_CAPABILITY_SHARED_HELPERS: dict[str, tuple[str, ...]] = {
    "find": ("_search_helpers",),
    "grep": ("_search_helpers",),
    "ps": ("_process_helpers",),
    "pkill": ("_process_helpers",),
}


def _split_imports_and_body(source: str) -> tuple[list[str], str]:
    """Separate top-level import lines from the rest of a Python source file."""
    imports: list[str] = []
    body_lines: list[str] = []
    in_header = True
    in_multiline_import = False
    for line in source.splitlines():
        stripped = line.strip()
        if in_multiline_import:
            if ")" in stripped:
                in_multiline_import = False
            continue
        if in_header and (
            not stripped
            or stripped.startswith("import ")
            or stripped.startswith("from ")
        ):
            if stripped.startswith("from ."):
                if "(" in stripped and ")" not in stripped:
                    in_multiline_import = True
                continue
            if stripped:
                imports.append(line)
        else:
            in_header = False
            body_lines.append(line)
    return imports, "\n".join(body_lines).strip()


def _merge_imports(import_lists: list[list[str]]) -> str:
    """Deduplicate and sort top-level import statements while keeping `# DEBUG` tags."""
    plain_imports: dict[str, str] = {}
    from_imports: dict[str, str] = {}
    for items in import_lists:
        for line in items:
            code_part = line.split("#", 1)[0].strip()
            target = from_imports if code_part.startswith("from ") else plain_imports
            # Prefer a non-DEBUG import if another module genuinely needs it.
            if code_part not in target or target[code_part].rstrip().endswith(
                "# DEBUG"
            ):
                target[code_part] = line
    ordered = [plain_imports[k] for k in sorted(plain_imports)] + [
        from_imports[k] for k in sorted(from_imports)
    ]
    return "\n".join(ordered)


def assemble_agent_source(
    agent_source_dir: Path | None = None,
    enabled_capabilities: Iterable[str] | None = None,
) -> str:
    """Assemble a standalone Python Eula agent script containing only enabled capabilities.

    Args:
        agent_source_dir: Path to the ``agent_source`` directory. Defaults to this
            file's parent directory.
        enabled_capabilities: Capability names to include. When ``None``, all
            capabilities in ``ALL_CAPABILITIES`` are included.
    """
    base = agent_source_dir or Path(__file__).resolve().parent
    cap_dir = base / "capabilities"

    if enabled_capabilities is None:
        selected = list(ALL_CAPABILITIES)
    else:
        enabled_set = set(enabled_capabilities)
        selected = [cap for cap in ALL_CAPABILITIES if cap in enabled_set]

    core_imports, core_body = _split_imports_and_body(
        (base / "core.py").read_text(encoding="utf-8")
    )

    import_lists: list[list[str]] = [core_imports]
    sections: list[str] = []
    included_helpers: set[str] = set()

    for cap in selected:
        for helper_name in _CAPABILITY_SHARED_HELPERS.get(cap, ()):
            if helper_name not in included_helpers:
                included_helpers.add(helper_name)
                h_imports, h_body = _split_imports_and_body(
                    (cap_dir / f"{helper_name}.py").read_text(encoding="utf-8")
                )
                import_lists.append(h_imports)
                if h_body:
                    sections.append(h_body)

        c_imports, c_body = _split_imports_and_body(
            (cap_dir / f"{cap}.py").read_text(encoding="utf-8")
        )
        import_lists.append(c_imports)
        if c_body:
            sections.append(c_body)

    if selected:
        dispatch_entries = "\n".join(
            f'    "{cap}": {cap}_capability,' for cap in selected
        )
        dispatch_block = f"CAPABILITY_DISPATCH = {{\n{dispatch_entries}\n}}"
    else:
        dispatch_block = "CAPABILITY_DISPATCH = {}"

    sections.append(dispatch_block)
    capabilities_code = "\n\n\n".join(sections)

    merged_imports = _merge_imports(import_lists)
    stitched_body = core_body.replace("CAPABILITY_DISPATCH = {}", capabilities_code, 1)
    return f"{merged_imports}\n\n{stitched_body}\n"
