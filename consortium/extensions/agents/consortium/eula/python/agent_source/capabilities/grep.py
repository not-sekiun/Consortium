import fnmatch
import os
import re

from ._search_helpers import _format_search_message, _read_grep_lines, _walk_entries


def grep_capability(context):
    pattern = context.arguments["pattern"]
    paths = context.arguments.get("paths") or ["."]
    recursive = context.arguments.get("recursive", False)
    ignore_case = context.arguments.get("ignore_case", False)
    show_line_number = context.arguments.get("line_number", False)
    files_with_matches = context.arguments.get("files_with_matches", False)
    count_only = context.arguments.get("count", False)
    invert_match = context.arguments.get("invert_match", False)
    fixed_strings = context.arguments.get("fixed_strings", False)
    include = context.arguments.get("include") or []
    exclude_dirs = context.arguments.get("exclude_dirs") or []
    expand = context.arguments.get("expand", True)

    if expand:
        paths = [os.path.expandvars(p) for p in paths]

    compiled_pattern = re.escape(pattern) if fixed_strings else pattern
    flags = re.IGNORECASE if ignore_case else 0
    try:
        regex = re.compile(compiled_pattern, flags)
    except re.error as exc:
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=False,
            message=f"Invalid regular expression '{pattern}': {exc}",
        )
        return

    show_name = recursive or len(paths) > 1
    warnings = []
    targets = []
    for path in paths:
        if not os.path.isdir(path):
            targets.append(path)
        elif not recursive:
            warnings.append(f"{path}: is a directory (use recursive)")
        else:
            for entry in _walk_entries(
                path,
                exclude_dirs=exclude_dirs,
                warnings=warnings,
            ):
                if entry.is_file(follow_symlinks=False) and (
                    not include
                    or any(fnmatch.fnmatch(entry.name, pat) for pat in include)
                ):
                    targets.append(entry.path)

    output_lines = []
    matches = []
    for target in targets:
        try:
            with open(target, "rb") as stream:
                prefix = f"{target}:" if show_name else ""
                count = 0
                file_matched = False
                for number, line in enumerate(_read_grep_lines(stream), start=1):
                    if bool(regex.search(line)) == invert_match:
                        continue
                    count += 1
                    if files_with_matches:
                        output_lines.append(target)
                        matches.append({"path": target})
                        file_matched = True
                        break
                    if not count_only:
                        line_num = f"{number}:" if show_line_number else ""
                        output_lines.append(f"{prefix}{line_num}{line}")
                        matches.append(
                            {
                                "path": target,
                                "line_number": number,
                                "line": line,
                            }
                        )
                if count_only and not files_with_matches and not file_matched:
                    output_lines.append(f"{prefix}{count}")
                    matches.append({"path": target, "count": count})
        except OSError as exc:
            warnings.append(str(exc))

    if warnings and not output_lines:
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
        message=_format_search_message(output_lines, warnings),
        data={"matches": matches, "warnings": warnings},
    )
