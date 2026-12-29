from consortium.framework.agents import BaseAgentCapability, OpSec
from consortium.framework.options import (
    ChoiceValueOption,
    ListValueOption,
    SingleValueOption,
)


class FindCapability(BaseAgentCapability):
    name = "find"
    description = "Search for files and directories by name, path regex, or type"
    authors = {"Sekiun (github.com/not-sekiun)"}
    options = {
        ListValueOption(
            name="paths",
            description=(
                "Root directory paths to search. Defaults to the current working "
                "directory."
            ),
            required=False,
            default_value=["."],
            value_type=str,
            minimum_elements=1,
        ),
        SingleValueOption(
            name="name",
            description="Glob pattern to match against each entry's file name.",
            required=False,
            value_type=str,
            minimum_length=1,
        ),
        SingleValueOption(
            name="regex",
            description=(
                "Regular expression to match anywhere in each entry's path "
                "(using '/' separators)."
            ),
            required=False,
            value_type=str,
            minimum_length=1,
        ),
        SingleValueOption(
            name="ignore_case",
            description=(
                "Perform case-insensitive matching for name and regex filters."
            ),
            required=False,
            value_type=bool,
            default_value=False,
        ),
        ChoiceValueOption(
            name="type",
            description=(
                "Filter results by entry type: 'f' (file), 'd' (directory), "
                "or 'l' (symlink)."
            ),
            required=False,
            available_values={"f", "d", "l"},
        ),
        SingleValueOption(
            name="max_depth",
            description=("Maximum directory traversal depth below each root path."),
            required=False,
            value_type=int,
            greater_than_or_equal_to=1,
        ),
        ListValueOption(
            name="exclude_dirs",
            description="Glob patterns for directory names to skip while traversing.",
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
    mitre_attack_techniques = {"T1083"}
    opsec_level = OpSec.LOW(
        reason=(
            "Enumerates files and directories in-process via native filesystem APIs "
            "without spawning a subprocess."
        )
    )
