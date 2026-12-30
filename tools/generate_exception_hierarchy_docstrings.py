#!/usr/bin/env python3
"""
generate_exception_hierarchy_docstrings.py

Writes the exception hierarchy into the docstring of every module of service or
infrastructure exceptions. pre-commit runs it when such a module changes. By hand:

    uv run tools/generate_exception_hierarchy_docstrings.py

Only the list under "Exception hierarchy:" is replaced, so notes can be written above and
below it. A module without a docstring gets one, and a module that defines no exceptions is
left alone.
"""

import ast
import pathlib
import re
import sys

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
_DIRECTORIES = (
    "consortium/framework/service_exceptions",
    "consortium/server/exceptions/infrastructure_exceptions",
    "consortium/server/exceptions/service_exceptions",
)
_HEADING = "Exception hierarchy:"
# The heading, and the list under it if there is one already.
_HIERARCHY = re.compile(rf"^{_HEADING}\n(?:\n(?: *- \[`.*\n)+)?", flags=re.MULTILINE)


def _list_entry(module: str, name: str, depth: int) -> str:
    return f"{'    ' * depth}- [`{name}`][{module}.{name}]\n"


def _build_hierarchy(tree: ast.Module, module: str) -> str:
    classes = [
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.bases
    ]
    names = {node.name for node in classes}
    imported_from = {
        alias.asname or alias.name: node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    # By parent, in the order of the file. A class with several bases is listed once, under
    # the first.
    children: dict[str, list[str]] = {}
    for node in classes:
        children.setdefault(ast.unparse(node.bases[0]), []).append(node.name)

    def list_children(parent: str, depth: int) -> str:
        return "".join(
            _list_entry(module=module, name=name, depth=depth)
            + list_children(parent=name, depth=depth + 1)
            for name in children.get(parent, [])
        )

    hierarchy = ""
    for root in children:
        if root in names:
            continue
        if root == "Exception":
            hierarchy += list_children(parent=root, depth=0)
        else:
            hierarchy += _list_entry(module=imported_from[root], name=root, depth=0)
            hierarchy += list_children(parent=root, depth=1)
    return hierarchy


def _update(path: pathlib.Path) -> bool:
    with path.open(encoding="utf-8", newline="") as file:
        original = file.read()
    source = original.replace("\r\n", "\n")
    tree = ast.parse(source)
    module = ".".join(path.relative_to(_REPO_ROOT).with_suffix("").parts)
    hierarchy = _build_hierarchy(tree=tree, module=module)
    if not hierarchy:
        return False

    section = f"{_HEADING}\n\n{hierarchy}"
    if ast.get_docstring(tree) is None:
        source = f'"""\n{section}"""\n\n{source}'
    else:
        lines = source.splitlines(keepends=True)
        docstring_end = tree.body[0].end_lineno
        docstring, replaced = _HIERARCHY.subn(
            lambda _: section, "".join(lines[:docstring_end]), count=1
        )
        if not replaced:
            sys.exit(
                f"{path}: the docstring has no line '{_HEADING}'. Add it where the "
                "hierarchy belongs."
            )
        source = docstring + "".join(lines[docstring_end:])

    if "\r\n" in original:
        source = source.replace("\n", "\r\n")
    if source == original:
        return False
    with path.open("w", encoding="utf-8", newline="") as file:
        file.write(source)
    return True


def main() -> None:
    for directory in _DIRECTORIES:
        for path in sorted((_REPO_ROOT / directory).glob("*.py")):
            if _update(path=path):
                print(f"Updated {path.relative_to(_REPO_ROOT)}")


if __name__ == "__main__":
    main()
