import argparse

from consortium.cli.main import format_argparse_epilog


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

    harness_parser.set_defaults(handler=handle)


def handle(arguments: argparse.Namespace) -> int:
    from consortium.harness import start_harness

    return start_harness.main(arguments=arguments)
