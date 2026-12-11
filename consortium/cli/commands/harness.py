import argparse

from consortium.cli.main import format_argparse_epilog
from consortium.cli.output import CLIOperationError

# The harness's own dependencies: they are in the optional `harness` dependency group,
# not the core install.
_HARNESS_MODULES = frozenset({"langchain", "langgraph", "yaml"})

# The values of `consortium.harness.permissions.policy.Mode`, kept here because parsing
# arguments must not import the harness. A test checks that the two agree.
PERMISSION_MODES = ("allow_all", "ask_risky", "ask_all")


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
                consortium harness --permission-mode ask_all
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
        "--permission-mode",
        help=(
            "How much to ask before the agent's tool calls run: allow_all runs safe "
            "and risky calls without asking, ask_risky asks before risky ones, "
            "ask_all before every call. Forbidden calls never run. It overrides "
            "`permissions.mode` in the harness config, which defaults to ask_risky. "
            "The /permissions command changes it in the UI. With --prompt, a call "
            "that needs approval is rejected."
        ),
        choices=PERMISSION_MODES,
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

    harness_parser.set_defaults(handler=handle)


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
