import argparse

from consortium.cli.commands.common import (
    add_config_section,
    add_logging_options,
    add_symbols_option,
    add_terminal_options,
    or_none,
    path_option,
)
from consortium.cli.main import format_argparse_epilog
from consortium.cli.output import CLIOperationError

# The harness's own dependencies: they are in the optional `harness` dependency group,
# not the core install.
_HARNESS_MODULES = frozenset({"langchain", "langgraph"})

# The values of `consortium.harness.permissions.policy.Mode`, kept here because parsing
# arguments must not import the harness. A test checks that the two agree.
PERMISSION_MODES = ("allow_all", "ask_risky", "ask_all")
# Likewise for the providers in `consortium.harness.config.LLMConfig`.
PROVIDERS = ("openai", "anthropic", "ollama")


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    harness_parser = subparsers.add_parser(
        name="harness",
        help="Start the Consortium agentic harness",
        description=(
            "Open the interactive harness UI, or with --prompt send one prompt to "
            "the model and print its reply."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=format_argparse_epilog(
            epilog_str="""
            Examples:
                consortium harness
                consortium harness -c data/harness/harness_config.yaml -p "Say hello world."
                consortium harness --server production
                consortium harness --permission-mode ask_all
                consortium harness --provider ollama --model qwen3
            """,
        ),
    )
    harness_parser.add_argument(
        "-c",
        "--harness-config",
        help=(
            "Filepath of the harness YAML configuration file to use. By default "
            "`data/harness/harness_config.yaml` is used."
        ),
        nargs="?",
        default=None,
    )
    harness_parser.add_argument(
        "-p",
        "--prompt",
        help=(
            "Send this one prompt to the harness agent, print the reply and exit, "
            "instead of opening the interactive UI."
        ),
        default=None,
    )
    harness_parser.add_argument(
        "--server",
        metavar="NAME",
        help=(
            "Name of the server in the configuration file to connect to at startup. By "
            "default the first one."
        ),
        default=None,
    )
    harness_parser.add_argument(
        "--dangerously-skip-permissions",
        help=(
            "Run every tool call without asking, forbidden ones included. Only for "
            "a sandbox you can throw away."
        ),
        action="store_true",
    )

    _add_config_options(parser=harness_parser)

    harness_parser.set_defaults(handler=handle)


def _add_config_options(parser: argparse.ArgumentParser) -> None:
    llm = add_config_section(parser=parser, section="llm")
    llm.add_argument(
        "--provider",
        dest="llm.provider",
        choices=PROVIDERS,
        help="Model provider to use. `llm.options` in the file is still passed to it.",
    )
    llm.add_argument("--model", dest="llm.model", metavar="NAME", help="Model to use.")
    llm.add_argument(
        "--system-prompt",
        dest="llm.system_prompt",
        type=or_none(str),
        metavar="TEXT",
        help=(
            "What to tell the model before every conversation. `none` uses the built-in "
            "prompt."
        ),
    )

    permissions = add_config_section(parser=parser, section="permissions")
    permissions.add_argument(
        "--permission-mode",
        dest="permissions.mode",
        help=(
            "How much to ask before the agent's tool calls run: allow_all runs safe "
            "and risky calls without asking, ask_risky asks before risky ones, "
            "ask_all before every call. Forbidden calls never run. The /permissions "
            "command changes it in the UI. With --prompt, a call that needs approval "
            "is rejected."
        ),
        choices=PERMISSION_MODES,
    )
    permissions.add_argument(
        "--audit-log",
        dest="permissions.audit_log",
        type=or_none(path_option),
        metavar="FOLDER",
        help="Folder to write the permission audit log to. `none` turns it off.",
    )
    permissions.add_argument(
        "--max-tool-calls",
        dest="permissions.max_tool_calls_per_turn",
        type=int,
        metavar="COUNT",
        help="End a turn that makes more tool calls than this.",
    )

    workspace = add_config_section(parser=parser, section="workspace")
    workspace.add_argument(
        "--workspace",
        dest="workspace.root",
        type=path_option,
        metavar="FOLDER",
        help="Folder the agent's file tools are kept to; created if missing.",
    )
    workspace.add_argument(
        "--command-timeout",
        dest="workspace.command_timeout_seconds",
        type=int,
        metavar="SECONDS",
        help="Stop a shell command that runs for longer.",
    )

    history = add_config_section(parser=parser, section="history")
    history.add_argument(
        "--summarize-at-tokens",
        dest="history.summarize_at_tokens",
        type=or_none(int),
        metavar="TOKENS",
        help=(
            "Summarize the older part of a conversation this long. `none` keeps "
            "every message."
        ),
    )
    history.add_argument(
        "--keep-tokens",
        dest="history.keep_tokens",
        type=int,
        metavar="TOKENS",
        help="How much of the latest conversation a summary leaves word for word.",
    )

    terminal = add_terminal_options(parser=parser)
    add_symbols_option(terminal=terminal)

    add_logging_options(parser=parser)


def handle(arguments: argparse.Namespace) -> int:
    # Run inside the guard too: the interactive UI imports LangGraph only once it starts.
    try:
        from consortium.harness import start_harness

        return start_harness.main(arguments=arguments)
    except ModuleNotFoundError as error:
        if (error.name or "").partition(".")[0] not in _HARNESS_MODULES:
            raise
        raise CLIOperationError(
            f"The harness needs the '{error.name}' package, which is not installed. "
            "Install the harness dependencies with "
            "`uv sync --all-packages --group harness`."
        ) from error
