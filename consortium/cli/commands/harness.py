import argparse

from consortium.cli.main import format_argparse_epilog


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    harness_parser = subparsers.add_parser(
        name="harness",
        help="Start the Consortium agentic harness",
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
        help="Prompt to send to the harness agent. Defaults to 'Say hello world.'.",
        default="Say hello world.",
    )

    harness_parser.set_defaults(handler=handle)


def handle(arguments: argparse.Namespace) -> int:
    from consortium.harness import start_harness

    return start_harness.main(arguments=arguments)
