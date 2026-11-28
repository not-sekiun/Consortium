import argparse
import asyncio
import contextlib
import os
import shlex
import subprocess

from consortium.client.models.context_models import AnyContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import (
    BaseCommand,
)
from consortium.client.repl_interface.lexer import scan_tokens
from consortium.client.utils.formatter_utils import format_argparse_epilog
from consortium.client.utils.lifecycle_utils import complete_cleanup


def _build_shell_command(context: AnyContext) -> str:
    shell_tokens = context.parsed_args.shell_command
    raw_tokens = scan_tokens(context.raw_input)
    if raw_tokens and raw_tokens[0].value == context.command:
        if [token.value for token in raw_tokens[1:]] == shell_tokens:
            # Preserve raw shell quotes, pipes, redirects, and spacing verbatim.
            return context.raw_input[raw_tokens[0].end :].strip()
        if (
            len(raw_tokens) > 1
            and raw_tokens[1].value == "--"
            and [token.value for token in raw_tokens[2:]] == shell_tokens
        ):
            return context.raw_input[raw_tokens[1].end :].strip()

    if os.name == "nt":
        return subprocess.list2cmdline(shell_tokens)
    return shlex.join(shell_tokens)


class ExecCommand(BaseCommand[AnyContext]):
    name = "exec"
    description = "Execute a command in the system shell"
    epilog = format_argparse_epilog(
        """
        Examples:
          exec echo Hello, world!
          exec python --version

        Note:
          Everything after 'exec' is passed directly to the system shell, so the
          command does not need to be enclosed in quotes.
        """,
    )

    def configure_parser(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "shell_command",
            nargs=argparse.REMAINDER,
            help="The command to execute in the system shell.",
        )

    def parse_arguments(self, arguments: list[str]) -> argparse.Namespace:
        parsed_args = super().parse_arguments(arguments)
        if parsed_args.shell_command and parsed_args.shell_command[0] == "--":
            parsed_args.shell_command = parsed_args.shell_command[1:]
        if not parsed_args.shell_command:
            self.parser.error("the following arguments are required: shell_command")
        return parsed_args

    async def run(
        self,
        context: AnyContext,
    ) -> InterpreterSignal:
        command_str = _build_shell_command(context)
        process = await asyncio.create_subprocess_shell(command_str)
        try:
            await process.wait()
        except BaseException:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()
                await complete_cleanup(process.wait())
            raise

        return ContinueSignal()
