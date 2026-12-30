from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter
from pathlib import Path

from consortium.api.exceptions import WebsocketsAPIConnectionError
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.formatters import format_argparse_epilog
from consortium.client.ui.messages import print_error
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
)
from consortium.client.utils.commands.channels import (
    ChannelAttachment,
    attach_to_channels,
    display_all_channels,
)
from consortium.client.utils.commands.resource_ids import resolve_id


class ChannelCommand(BaseConnectedCommand):
    name = "channel"
    description = "Inspect and attach to open channels through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          channel list
          channel attach 123e4567-e89b-12d3-a456-426614174000
          channel attach 123e4567-e89b-12d3-a456-426614174000 --save output.bin

        Notes:
          Every sub-command carries its own help, for example:
            channel attach --help
        """,
    )
    autocompletes = {
        "list": None,
        "attach": Autocomplete.CHANNEL_ID,
    }

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        parser_list = subparsers.add_parser(
            "list",
            help="List every open channel with its metadata.",
        )
        add_full_id_argument(parser=parser_list)
        add_limit_argument(parser=parser_list)

        parser_attach = subparsers.add_parser(
            "attach",
            help="Attach to an open channel, printing what it sends and sending what "
            "you type.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  channel attach 123e4567-e89b-12d3-a456-426614174000
                  channel attach 123e4567-e89b-12d3-a456-426614174000 --save output.bin

                Notes:
                  TEXT, TERMINAL and JSON channels are printed as text, BINARY
                  ones as hex.
                  On a channel that takes input, each line you enter is sent as one
                  message ending in a newline. Ctrl-D ends the channel's input and
                  detaches, Ctrl-C detaches and leaves it open for the next peer.
                  On a TERMINAL channel that takes input, every key is sent as you press
                  it, Ctrl-C and Ctrl-D included, and Ctrl-] detaches.
                """,
            ),
        )
        parser_attach.add_argument("channel_id", help="ID of the channel.")
        parser_attach.add_argument(
            "-s",
            "--save",
            help="Append the raw messages the channel sends to this file instead of "
            "printing them.",
            type=Path,
            default=None,
        )

    @staticmethod
    async def _handle_list_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        display_all_channels(
            channels=await context.client_session.rest_api.get_all_channels(
                limit=parsed_args.limit
            ),
            full_id=parsed_args.full_id,
        )
        return ContinueSignal()

    @staticmethod
    async def _handle_attach_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        channel_id = await resolve_id(
            typed_id=parsed_args.channel_id,
            list_method=rest_api.get_all_channels,
            id_field="channel_id",
            kind="channel",
        )
        if channel_id is None:
            return ContinueSignal()
        channel = await rest_api.get_channel(channel_id=channel_id)
        attachment = ChannelAttachment(
            name=str(channel.channel_id),
            channel_id=str(channel.channel_id),
            direction=channel.direction,
            content_type=channel.content_type,
        )
        input_attachment = attachment if channel.direction.has_inbound else None

        save_file = None
        if parsed_args.save is not None:
            try:
                save_file = parsed_args.save.open("ab")
            except OSError as exc:
                print_error(f"Failed to open '{parsed_args.save}'.", exc=exc)
                return ContinueSignal()
        try:
            await attach_to_channels(
                rest_api=rest_api,
                attachments=[attachment],
                input_attachment=input_attachment,
                save_file=save_file,
            )
        # Raised out of a command, a connection error would be taken for the session's
        # events websocket failing and end the session.
        except WebsocketsAPIConnectionError as exc:
            print_error(str(exc))
        finally:
            if save_file is not None:
                try:
                    save_file.close()
                except OSError as exc:
                    print_error(f"Failed to save '{parsed_args.save}'.", exc=exc)
        return ContinueSignal()

    async def run(
        self,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        parsed_args = context.parsed_args

        match parsed_args.sub_command:
            case "list":
                return await self._handle_list_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "attach":
                return await self._handle_attach_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case _:
                raise AssertionError(
                    f"Unknown channel sub-command '{parsed_args.sub_command}'",
                )
