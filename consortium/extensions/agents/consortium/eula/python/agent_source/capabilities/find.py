import fnmatch
import os
import re

from ._search_helpers import _entry_type, _format_search_message, _walk_entries


def find_capability(context):
    paths = context.arguments.get("paths") or ["."]
    name_pat = context.arguments.get("name")
    regex_pat = context.arguments.get("regex")
    ignore_case = context.arguments.get("ignore_case", False)
    type_filter = context.arguments.get("type")
    max_depth = context.arguments.get("max_depth")
    exclude_dirs = context.arguments.get("exclude_dirs") or []
    expand = context.arguments.get("expand", True)

    if expand:
        paths = [os.path.expandvars(p) for p in paths]

    regex = None
    if regex_pat is not None:
        flags = re.IGNORECASE if ignore_case else 0
        try:
            regex = re.compile(regex_pat, flags)
        except re.error as exc:
            context.connection.post_task_message_to_listener(
                task_id=context.task_id,
                success=False,
                message=f"Invalid regular expression '{regex_pat}': {exc}",
            )
            return

    matches = []
    warnings = []
    for root in paths:
        for entry in _walk_entries(
            root,
            max_depth=max_depth,
            exclude_dirs=exclude_dirs,
            warnings=warnings,
        ):
            if type_filter and _entry_type(entry) != type_filter:
                continue
            if name_pat is not None:
                entry_name, pat = entry.name, name_pat
                if ignore_case:
                    entry_name, pat = entry_name.lower(), pat.lower()
                if not fnmatch.fnmatch(entry_name, pat):
                    continue
            if regex is not None and not regex.search(entry.path.replace(os.sep, "/")):
                continue
            matches.append(entry.path)

    if warnings and not matches:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message="\n".join(warnings),
            data={"matches": [], "warnings": warnings},
        )
        return

    context.connection.post_task_message_to_listener(
        task_id=context.task_id,
        success=True,
        message=_format_search_message(matches, warnings),
        data={"matches": matches, "warnings": warnings},
    )
