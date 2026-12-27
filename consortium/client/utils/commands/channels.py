import asyncio
import codecs
import io
import json
from dataclasses import dataclass
from enum import Enum, auto
from typing import BinaryIO

from prompt_toolkit import PromptSession
from prompt_toolkit.patch_stdout import patch_stdout
from rich.table import Table
from rich.text import Text

from consortium.api.channels import WebsocketsChannelAPI
from consortium.api.exceptions import (
    InvalidServerWebsocketAPIResponseError,
    WebsocketsAPIConnectionError,
    WebsocketsChannelClosedError,
)
from consortium.api.models.channel_models import ChannelModel
from consortium.api.models.enums import ChannelDirection
from consortium.api.rest import RestAPI
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_dict_as_single_line_key_value_string,
)
from consortium.client.ui.messages import print_error, print_info, print_warning
from consortium.client.ui.tables import add_id_column, add_table_row, create_id_cell
from consortium.client.utils.lifecycle_utils import run_cleanup_steps
from consortium.terminal.text import escape_text

_TERMINAL_CONTENT_TYPE = "application/vnd.consortium.terminal"
# The server closes with this when no open channel has the ID.
_NOT_OPEN_CLOSE_CODE = 4404
_HEX_BYTES_PER_LINE = 16
# A prefixed stream that never sends a newline is written out in lines of this many
# characters, so that holding back a partial line cannot grow without bound.
_MAX_PARTIAL_LINE_CHARACTERS = 65536


def display_all_channels(channels: list[ChannelModel], full_id: bool) -> None:
    if not channels:
        print_info("No channels are open.")
        return
    table = Table(title=Text("Open Channels"), highlight=True)
    add_id_column(table=table)
    table.add_column("Direction")
    table.add_column("Content Type")
    table.add_column("Attached")
    table.add_column("Outbound")
    table.add_column("Inbound")
    table.add_column("Data")
    for channel in channels:
        add_table_row(
            table,
            create_id_cell(resource_id=channel.channel_id, full_id=full_id),
            channel.direction,
            channel.content_type,
            "Yes" if channel.is_attached else "No",
            _format_direction_state(
                state=channel.outbound_state,
                buffered_bytes=channel.outbound_buffered_bytes,
            ),
            _format_direction_state(
                state=channel.inbound_state,
                buffered_bytes=channel.inbound_buffered_bytes,
            ),
            format_dict_as_single_line_key_value_string(input_dict=channel.data),
        )
    console.print(table, "")


def _format_direction_state(state: str | None, buffered_bytes: int | None) -> str:
    if state is None:
        return "N/A"
    return f"{state} ({buffered_bytes} bytes buffered)"


# One channel of an attach session. `label` prefixes its output and names it in notices;
# a session with a single unlabelled channel writes its output as is.
@dataclass(frozen=True)
class ChannelAttachment:
    label: str | None
    channel_id: str
    direction: ChannelDirection
    content_type: str

    @property
    def name(self) -> str:
        return self.label if self.label is not None else self.channel_id


class _ContentKind(Enum):
    # Text whose messages concatenate.
    TEXT = auto()
    # Text as well, but written as is, so that the terminal acts on it.
    TERMINAL = auto()
    # One value per message.
    JSON = auto()
    BINARY = auto()


def _content_kind(content_type: str) -> _ContentKind:
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type == _TERMINAL_CONTENT_TYPE:
        return _ContentKind.TERMINAL
    if media_type.startswith("text/"):
        return _ContentKind.TEXT
    if media_type == "application/json" or media_type.endswith("+json"):
        return _ContentKind.JSON
    return _ContentKind.BINARY


def _format_hex_lines(message: bytes) -> list[str]:
    lines = []
    for offset in range(0, len(message), _HEX_BYTES_PER_LINE):
        chunk = message[offset : offset + _HEX_BYTES_PER_LINE]
        printable = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in chunk)
        lines.append(
            f"{offset:08x}  {chunk.hex(' '):<{_HEX_BYTES_PER_LINE * 3 - 1}}  |{printable}|"
        )
    return lines


# One JSON value on one line, or the message as text when it is not JSON.
def _format_json_lines(message: bytes) -> list[str]:
    try:
        lines = [json.dumps(json.loads(message), ensure_ascii=False)]
    except ValueError:
        lines = message.decode("utf-8", errors="replace").splitlines() or [""]
    return [escape_text(line) for line in lines]


def _write(text: str) -> None:
    # Written to the console's file, as the console itself would escape what is meant for
    # the terminal. The file is sys.stdout, looked up per write, which patch_stdout
    # replaces for the session.
    console.file.write(text)
    console.file.flush()


# Every text type is decoded as UTF-8. Anything else is shown as hex, unless it is saved
# to a file.
class _ChannelRenderer:
    def __init__(self, attachment: ChannelAttachment, save_file: BinaryIO | None):
        self._prefix = "" if attachment.label is None else f"[{attachment.label}] "
        self._kind = _content_kind(content_type=attachment.content_type)
        self._save_file = save_file
        # Carries a code point split across messages over to the next one.
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        if self._kind is _ContentKind.TEXT:
            # Turns the line ends of any system into \n, which is not escaped.
            self._decoder = io.IncrementalNewlineDecoder(self._decoder, translate=True)
        # The pieces of a prefixed stream's unfinished line, kept apart so that a long
        # line is not copied again with every message.
        self._partial_line: list[str] = []
        self._partial_line_length = 0
        self._ends_mid_line = False

    # Raises OSError if the save file cannot be written.
    def render(self, message: bytes) -> None:
        if self._save_file is not None:
            self._save_file.write(message)
            self._save_file.flush()
        elif self._kind is _ContentKind.BINARY:
            self._write_lines(lines=_format_hex_lines(message=message))
        elif self._kind is _ContentKind.JSON:
            self._write_lines(lines=_format_json_lines(message=message))
        else:
            self._render_stream(text=self._decode(message=message, final=False))

    def finish(self) -> None:
        if (
            self._kind not in (_ContentKind.TEXT, _ContentKind.TERMINAL)
            or self._save_file is not None
        ):
            return
        text = self._decode(message=b"", final=True)
        if self._prefix:
            self._partial_line.append(text)
            if any(self._partial_line):
                self._write_lines(lines=["".join(self._partial_line)])
            self._partial_line = []
            self._partial_line_length = 0
        elif text or self._ends_mid_line:
            # Leave the cursor at the start of a line for what is printed next.
            _write(text=text + "\n")

    def _decode(self, message: bytes, final: bool) -> str:
        text = self._decoder.decode(message, final=final)
        return text if self._kind is _ContentKind.TERMINAL else escape_text(text)

    def _render_stream(self, text: str) -> None:
        if not self._prefix:
            _write(text=text)
            if text:
                self._ends_mid_line = not text.endswith("\n")
            return
        # A prefixed stream is written a complete line at a time, so that lines from
        # several channels interleave rather than run into each other.
        *complete, rest = text.split("\n")
        if complete:
            self._partial_line.append(complete[0])
            complete[0] = "".join(self._partial_line)
            self._partial_line = []
            self._partial_line_length = 0
            self._write_lines(lines=complete)
        self._partial_line.append(rest)
        self._partial_line_length += len(rest)
        if self._partial_line_length >= _MAX_PARTIAL_LINE_CHARACTERS:
            self._write_lines(lines=["".join(self._partial_line)])
            self._partial_line = []
            self._partial_line_length = 0

    def _write_lines(self, lines: list[str]) -> None:
        _write(text="".join(f"{self._prefix}{line}\n" for line in lines))


# Attaches to every channel in `attachments` until they all end or the user leaves. Lines
# typed at the prompt go to `input_attachment`, one of `attachments`. Ctrl-D ends its
# input once every line typed is sent, then leaves; Ctrl-C leaves at once. `save_file`
# receives the raw messages instead of the terminal. A channel that cannot be attached to
# raises its `WebsocketsAPIConnectionError`, after what the channels already attached to
# had sent is shown.
async def attach_to_channels(
    rest_api: RestAPI,
    attachments: list[ChannelAttachment],
    input_attachment: ChannelAttachment | None,
    save_file: BinaryIO | None,
) -> None:
    with patch_stdout(raw=True):
        session = _AttachSession(
            input_attachment=input_attachment,
            save_file=save_file,
        )
        await session.run(rest_api=rest_api, attachments=attachments)


class _AttachSession:
    def __init__(
        self,
        input_attachment: ChannelAttachment | None,
        save_file: BinaryIO | None,
    ):
        self._input_attachment = input_attachment
        self._save_file = save_file
        self._connections: dict[ChannelAttachment, WebsocketsChannelAPI] = {}
        self._receivers: list[asyncio.Task[None]] = []
        # Set once the user leaves, after which a channel closing is not announced.
        self._leaving = False

    async def run(
        self, rest_api: RestAPI, attachments: list[ChannelAttachment]
    ) -> None:
        try:
            try:
                for attachment in attachments:
                    connection = WebsocketsChannelAPI(
                        rest_api=rest_api, channel_id=attachment.channel_id
                    )
                    await connection.connect()
                    self._connections[attachment] = connection
                    # Received from at once: the server hands out what it buffered as
                    # soon as the peer attaches, and a message left unread when the
                    # socket closes is lost.
                    self._receivers.append(
                        asyncio.create_task(
                            self._receive_until_closed(
                                attachment=attachment, connection=connection
                            )
                        )
                    )
            except WebsocketsAPIConnectionError:
                await self._leave()
                raise
            self._announce(attachments=attachments)
            await self._interact()
        finally:
            for receiver in self._receivers:
                receiver.cancel()
            await asyncio.gather(*self._receivers, return_exceptions=True)
            await run_cleanup_steps(
                *(connection.disconnect for connection in self._connections.values())
            )

    def _announce(self, attachments: list[ChannelAttachment]) -> None:
        print_info(
            "Attached to "
            + ", ".join(f"'{attachment.name}'" for attachment in attachments)
            + "."
        )
        if self._input_attachment is not None:
            print_info(
                f"Each line you enter is sent to '{self._input_attachment.name}'. "
                "Ctrl-D ends its input and detaches, Ctrl-C detaches and leaves it open."
            )
        else:
            print_info("Press Ctrl-C or Ctrl-D to detach.")

    # Detaches from every channel, then lets the receivers drain what was already sent.
    async def _leave(self) -> None:
        self._leaving = True
        await run_cleanup_steps(
            *(connection.disconnect for connection in self._connections.values())
        )
        await self._wait_for_receivers()

    async def _wait_for_receivers(self) -> None:
        if self._receivers:
            await asyncio.wait(self._receivers)
        for receiver in self._receivers:
            receiver.result()

    async def _interact(self) -> None:
        input_connection = (
            None
            if self._input_attachment is None
            else self._connections[self._input_attachment]
        )
        # Lines are sent by one task, in order, so that the prompt keeps reading keys
        # (Ctrl-C included) while a send waits for the server to take it.
        lines: asyncio.Queue[bytes | None] = asyncio.Queue()
        reader = asyncio.create_task(
            self._read_input(lines=lines, input_connection=input_connection)
        )
        sender = (
            None
            if input_connection is None
            else asyncio.create_task(
                self._send_input(lines=lines, input_connection=input_connection)
            )
        )
        all_received = asyncio.create_task(self._wait_for_receivers())
        waiting: set[asyncio.Task] = {reader, all_received}
        if sender is not None:
            waiting.add(sender)
        try:
            while True:
                done, _ = await asyncio.wait(
                    waiting, return_when=asyncio.FIRST_COMPLETED
                )
                # The user leaving is checked first: ending the input closes its socket,
                # which can end every receiver in the same turn.
                if reader in done:
                    reader.result()
                    break
                if sender in done:
                    if sender.result():
                        break
                    # The sender stops early only when the input channel closed, which
                    # its receiver reports: the outputs may still be running.
                    waiting.discard(sender)
                if all_received in done:
                    all_received.result()
                    print_info("Every channel has closed.")
                    return
            # The prompt stops before anything else, so a line typed ahead reaches the
            # REPL rather than the channel being left.
            for task in (reader, sender):
                if task is not None:
                    task.cancel()
            await asyncio.gather(
                *(task for task in (reader, sender) if task is not None),
                return_exceptions=True,
            )
            await self._leave()
            print_info("Detached.")
        finally:
            for task in (reader, sender, all_received):
                if task is not None:
                    task.cancel()
            await asyncio.gather(
                *(task for task in (reader, sender, all_received) if task is not None),
                return_exceptions=True,
            )

    # Returns on Ctrl-C, or on Ctrl-D when there is no input channel. With one, Ctrl-D
    # queues the end of input and keeps prompting, so Ctrl-C can still leave while lines
    # wait to be sent.
    async def _read_input(
        self,
        lines: asyncio.Queue[bytes | None],
        input_connection: WebsocketsChannelAPI | None,
    ) -> None:
        prompt_session = PromptSession()
        input_attachment = self._input_attachment
        prompt = "> " if input_attachment is None else f"{input_attachment.name}> "
        input_ended = False
        while True:
            try:
                line = await prompt_session.prompt_async(message=prompt)
            except KeyboardInterrupt:
                return
            except EOFError:
                if input_connection is None:
                    return
                if not input_ended:
                    input_ended = True
                    lines.put_nowait(None)
                continue
            if input_attachment is None or input_connection is None:
                print_warning("None of the attached channels takes input.")
            elif input_ended or not input_connection.connected:
                print_warning(f"'{input_attachment.name}' no longer takes input.")
            else:
                lines.put_nowait((line + "\n").encode())

    # Returns True once the input was ended, False if the input channel closed first.
    async def _send_input(
        self,
        lines: asyncio.Queue[bytes | None],
        input_connection: WebsocketsChannelAPI,
    ) -> bool:
        while (line := await lines.get()) is not None:
            try:
                await input_connection.send(message=line)
            except WebsocketsChannelClosedError:
                return False
        # Set before the socket closes, so its receiver does not announce the close as
        # the server's.
        self._leaving = True
        await input_connection.end()
        return True

    async def _receive_until_closed(
        self, attachment: ChannelAttachment, connection: WebsocketsChannelAPI
    ) -> None:
        renderer = _ChannelRenderer(attachment=attachment, save_file=self._save_file)
        try:
            while (message := await connection.receive()) is not None:
                renderer.render(message=message)
        except WebsocketsChannelClosedError as exc:
            renderer.finish()
            # What a finished task's channels look like once they have been read.
            if exc.close_code == _NOT_OPEN_CLOSE_CODE:
                print_info(f"'{attachment.name}' is no longer open.")
            else:
                print_warning(str(exc))
            return
        except InvalidServerWebsocketAPIResponseError as exc:
            renderer.finish()
            print_error(f"Detaching from '{attachment.name}'.", exc=exc)
            await connection.disconnect()
            return
        except OSError as exc:
            print_error(
                f"Failed to save what '{attachment.name}' sent. Detaching from it.",
                exc=exc,
            )
            await connection.disconnect()
            return
        renderer.finish()
        if self._leaving:
            return
        if (
            attachment == self._input_attachment
            and attachment.direction is ChannelDirection.BIDIRECTIONAL
        ):
            print_info(
                f"The server ended the output of '{attachment.name}'. If it still takes "
                "input, attach again to keep sending."
            )
        else:
            print_info(f"'{attachment.name}' has nothing more to send.")
