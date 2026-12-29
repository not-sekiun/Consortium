from consortium.framework.agents import BaseAgentCapability, OpSec
from consortium.framework.options import ListValueOption, SingleValueOption


class GrepCapability(BaseAgentCapability):
    name = "grep"
    description = "Search for matching text inside files"
    authors = {"Sekiun (github.com/not-sekiun)"}
    options = {
        SingleValueOption(
            name="pattern",
            description=(
                "Regular expression (or literal string when fixed_strings is true) "
                "to search for."
            ),
            required=True,
            value_type=str,
        ),
        ListValueOption(
            name="paths",
            description=(
                "File or directory paths to search. Defaults to the current working "
                "directory."
            ),
            required=False,
            default_value=["."],
            value_type=str,
            minimum_elements=1,
        ),
        SingleValueOption(
            name="recursive",
            description="Recursively search directories.",
            required=False,
            value_type=bool,
            default_value=False,
        ),
        SingleValueOption(
            name="ignore_case",
            description="Perform case-insensitive matching.",
            required=False,
            value_type=bool,
            default_value=False,
        ),
        SingleValueOption(
            name="line_number",
            description="Prefix each output line with its 1-based line number.",
            required=False,
            value_type=bool,
            default_value=False,
        ),
        SingleValueOption(
            name="files_with_matches",
            description="Only report paths of files containing at least one match.",
            required=False,
            value_type=bool,
            default_value=False,
        ),
        SingleValueOption(
            name="count",
            description="Only report the count of matching lines per file.",
            required=False,
            value_type=bool,
            default_value=False,
        ),
        SingleValueOption(
            name="invert_match",
            description="Select lines that do not match the pattern.",
            required=False,
            value_type=bool,
            default_value=False,
        ),
        SingleValueOption(
            name="fixed_strings",
            description=(
                "Treat pattern as a literal substring rather than a regular expression."
            ),
            required=False,
            value_type=bool,
            default_value=False,
        ),
        ListValueOption(
            name="include",
            description=(
                "Glob patterns for file names to include when searching recursively."
            ),
            required=False,
            default_value=[],
            value_type=str,
        ),
        ListValueOption(
            name="exclude_dirs",
            description=(
                "Glob patterns for directory names to skip when searching recursively."
            ),
            required=False,
            default_value=[],
            value_type=str,
        ),
        SingleValueOption(
            name="expand",
            description=(
                "Whether to expand environment variables in the provided paths."
            ),
            required=False,
            value_type=bool,
            default_value=True,
        ),
    }
    mitre_attack_techniques = {"T1005", "T1083"}
    opsec_level = OpSec.LOW(
        reason=(
            "Reads and searches file contents in-process via native filesystem APIs "
            "without spawning a subprocess; reading sensitive paths may attract "
            "additional scrutiny."
        )
    )
