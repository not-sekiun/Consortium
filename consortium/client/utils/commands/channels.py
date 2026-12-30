import asyncio
import codecs
import io
import json
import re
import sys
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from typing import BinaryIO, cast

from prompt_toolkit import PromptSession
from prompt_toolkit.application.current import get_app_session
from prompt_toolkit.key_binding import KeyPress
from prompt_toolkit.keys import Keys
from prompt_toolkit.patch_stdout import StdoutProxy, patch_stdout
from rich.table import Table
from rich.text import Text

from consortium.api.channels import WebsocketsChannelAPI
from consortium.api.exceptions import (
    InvalidServerWebsocketAPIResponseError,
    WebsocketsAPIConnectionError,
    WebsocketsChannelClosedError,
    WebsocketsChannelInputNotAcceptedError,
)
from consortium.api.models.channel_models import ChannelModel
from consortium.api.models.enums import ChannelContentType, ChannelDirection
from consortium.api.rest import RestAPI
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_dict_as_single_line_key_value_string,
)
from consortium.client.ui.messages import print_error, print_info, print_warning
from consortium.client.ui.tables import add_id_column, add_table_row, create_id_cell
from consortium.client.utils.lifecycle_utils import run_cleanup_steps
from consortium.terminal.text import escape_text

# The server closes with this when no open channel has the ID.
_NOT_OPEN_CLOSE_CODE = 4404
_HEX_BYTES_PER_LINE = 16
# Undoes what a terminal program may have left on: application keys, mouse reporting,
# bracketed paste, a hidden cursor, extended key reporting (two kinds), colors and no line
# wrapping.
_TERMINAL_RESET = (
    "\x1b[?1l\x1b>\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?2004l\x1b[?25h"
    "\x1b[<u\x1b[>4;0m\x1b[?9001l\x1b[0m\x1b[?7h"
)
_ENTER_ALTERNATE_SCREEN = "\x1b[?1049h"
_LEAVE_ALTERNATE_SCREEN = "\x1b[?1049l"
# How long Escape waits for the rest of a sequence, as the arrow keys start with it too.
_SECONDS_BEFORE_LONE_ESCAPE = 0.05
# How long output is gathered before it is written above the prompt, which is redrawn
# every time. The default of 0.2 makes anything animated stutter.
_SECONDS_BETWEEN_WRITES = 0.03
# A stream that never sends a newline is written out in lines of this many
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


# One channel of an attach session. `name` is what notices call it.
@dataclass(frozen=True)
class ChannelAttachment:
    name: str
    channel_id: str
    direction: ChannelDirection
    content_type: ChannelContentType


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
    # Nested too deeply is a RecursionError.
    except ValueError, RecursionError:
        lines = message.decode("utf-8", errors="replace").splitlines() or [""]
    return [escape_text(line) for line in lines]


# What was typed, as UTF-8. Windows hands over an emoji as two surrogates, and on other
# systems a surrogate stands for a byte that is not UTF-8. Deleting half an emoji at the
# prompt leaves one that stands for nothing.
def _encode_typed(text: str) -> bytes:
    paired = text.encode("utf-16-le", "surrogatepass").decode(
        "utf-16-le", "surrogatepass"
    )
    return re.sub("[\ud800-\udc7f\udd00-\udfff]", "\ufffd", paired).encode(
        errors="surrogateescape"
    )


def _write(text: str) -> None:
    # Written to the console's file, as the console itself would escape what is meant for
    # the terminal. The file is sys.stdout, looked up per write, which patch_stdout
    # replaces for the session.
    console.file.write(text)
    console.file.flush()


# Writes one channel's messages to the terminal, or to `save_file` as they are. A `prefix`
# starts every line.
class _ChannelRenderer:
    def __init__(
        self,
        content_type: ChannelContentType,
        prefix: str,
        save_file: BinaryIO | None,
    ):
        self._prefix = prefix
        self._content_type = content_type
        self._save_file = save_file
        # An unfinished line is held back, as the prompt would be drawn over it. A terminal
        # program's output cannot wait: it may never end its line.
        self._writes_whole_lines = (
            prefix != "" or content_type is not ChannelContentType.TERMINAL
        )
        # Carries a code point split across messages over to the next one.
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        if self._content_type is ChannelContentType.TEXT:
            # Turns the line ends of any system into \n, which is not escaped.
            self._decoder = io.IncrementalNewlineDecoder(self._decoder, translate=True)
        # The pieces of the unfinished line held back, kept apart so that a long
        # line is not copied again with every message.
        self._partial_line: list[str] = []
        self._partial_line_length = 0
        self._ends_mid_line = False
        # For a TERMINAL channel: the end of what was written, as a sequence may be split
        # across messages, and whether the program is on the alternate screen.
        self._terminal_tail = ""
        self._on_alternate_screen = False

    # Raises OSError if the save file cannot be written.
    def render(self, message: bytes) -> None:
        if self._save_file is not None:
            self._save_file.write(message)
            self._save_file.flush()
        elif self._content_type is ChannelContentType.BINARY:
            self._write_lines(lines=_format_hex_lines(message=message))
        elif self._content_type is ChannelContentType.JSON:
            self._write_lines(lines=_format_json_lines(message=message))
        else:
            text = self._decode(message=message, final=False)
            if self._content_type is ChannelContentType.TERMINAL:
                self._follow_screen(text=text)
            self._render_stream(text=text)

    def _follow_screen(self, text: str) -> None:
        text = self._terminal_tail + text
        entered = text.rfind(_ENTER_ALTERNATE_SCREEN)
        left = text.rfind(_LEAVE_ALTERNATE_SCREEN)
        if entered != left:
            self._on_alternate_screen = entered > left
        self._terminal_tail = text[-len(_ENTER_ALTERNATE_SCREEN) :]

    # Writes what was held back and leaves the terminal as it was. Calling it again does
    # nothing.
    def finish(self) -> None:
        if (
            self._content_type
            not in (ChannelContentType.TEXT, ChannelContentType.TERMINAL)
            or self._save_file is not None
        ):
            return
        text = self._decode(message=b"", final=True)
        if self._writes_whole_lines:
            self._partial_line.append(text)
            if any(self._partial_line):
                self._write_lines(lines=["".join(self._partial_line)])
            self._partial_line = []
            self._partial_line_length = 0
        elif text or self._ends_mid_line:
            # Leave the cursor at the start of a line for what is printed next.
            _write(text=text + "\n")
            self._ends_mid_line = False
        if self._terminal_tail:
            # Leaving a screen that was never entered would move the cursor.
            leave = _LEAVE_ALTERNATE_SCREEN if self._on_alternate_screen else ""
            _write(text=leave + _TERMINAL_RESET)
            self._terminal_tail = ""
            self._on_alternate_screen = False

    def _decode(self, message: bytes, final: bool) -> str:
        text = self._decoder.decode(message, final=final)
        return (
            text
            if self._content_type is ChannelContentType.TERMINAL
            else escape_text(text)
        )

    def _render_stream(self, text: str) -> None:
        if not self._writes_whole_lines:
            _write(text=text)
            if text:
                self._ends_mid_line = not text.endswith("\n")
            return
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


# Attaches to every channel in `attachments` until they all end or the user leaves. What is
# typed goes to `input_attachment`, one of `attachments`. If that is a TERMINAL channel,
# every key is sent as it is pressed and Ctrl-] leaves. Otherwise each line typed at a
# prompt is sent, Ctrl-D ends the input once they all are, which leaves only if there is no
# other channel to show, and Ctrl-C leaves at once. `save_file`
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
        cast(StdoutProxy, sys.stdout).sleep_between_writes = _SECONDS_BETWEEN_WRITES
        session = _AttachSession(
            input_attachment=input_attachment,
            save_file=save_file,
        )
        await session.run(rest_api=rest_api, attachments=attachments)


# The characters the terminal sent for a key. Those around a paste are not kept in it.
def _key_text(key_press: KeyPress) -> str:
    if key_press.key == Keys.BracketedPaste:
        return f"\x1b[200~{key_press.data}\x1b[201~"
    return key_press.data


# Where the first of the Ctrl keys for `characters` is in what was typed, or None. A
# program may have turned on extended key reporting, which spells them out, together with
# Caps Lock and Num Lock. What was pasted is not a key.
def _find_control_key(text: str, characters: str) -> int | None:
    keys = "|".join(
        rf"\x{ord(character) & 0x1F:02x}"
        rf"|\x1b\[{ord(character)};(?:5|69|133|197)(?::1)?u"
        rf"|\x1b\[27;5;{ord(character)}~"
        # Windows: the character the key stands for, and that it went down.
        rf"|\x1b\[\d+;\d+;{ord(character) & 0x1F};1;\d+;\d+_"
        for character in characters
    )
    for match in re.finditer(rf"\x1b\[200~.*?\x1b\[201~|({keys})", text, re.DOTALL):
        if match[1] is not None:
            return match.start()
    return None


# Yields what the terminal sends as keys are pressed, without a prompt, until the terminal
# is gone.
async def _typed_text() -> AsyncGenerator[str]:
    terminal = get_app_session().input
    ready = asyncio.Event()
    may_hold_escape = False
    with terminal.raw_mode(), terminal.attach(ready.set):
        while not terminal.closed:
            try:
                async with asyncio.timeout(
                    _SECONDS_BEFORE_LONE_ESCAPE if may_hold_escape else None
                ):
                    await ready.wait()
            except TimeoutError:
                key_presses = terminal.flush_keys()
                may_hold_escape = False
            else:
                ready.clear()
                key_presses = terminal.read_keys()
                may_hold_escape = True
            yield "".join(_key_text(key_press=key_press) for key_press in key_presses)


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
        self._prefixes_output = False
        # Set once the user leaves, after which a channel closing is not announced.
        self._leaving = False
        # Set once the user ends the input, after which its closing is not announced.
        self._input_ended = False

    async def run(
        self, rest_api: RestAPI, attachments: list[ChannelAttachment]
    ) -> None:
        # Only needed to tell several outputs apart, and it would garble the output of a
        # terminal program.
        self._prefixes_output = (
            sum(attachment.direction.has_outbound for attachment in attachments) > 1
        )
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
        if self._input_attachment is None:
            print_info("Press Ctrl-C or Ctrl-D to detach.")
        elif self._input_attachment.content_type is ChannelContentType.TERMINAL:
            print_info(
                f"Every key you press is sent to '{self._input_attachment.name}'. "
                "Ctrl-] detaches and leaves it open."
            )
        else:
            shows_output = any(
                attachment.direction.has_outbound for attachment in attachments
            )
            print_info(
                f"Each line you enter is sent to '{self._input_attachment.name}'. "
                f"Ctrl-D ends its input{'' if shows_output else ' and detaches'}"
                ", Ctrl-C detaches and leaves it open."
            )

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
        # Messages are sent by one task, in order, so that keys are still read (Ctrl-C and
        # Ctrl-] included) while a send waits for the server to take it.
        messages: asyncio.Queue[bytes | None] = asyncio.Queue()
        reader = asyncio.create_task(
            self._read_input(messages=messages, input_connection=input_connection)
        )
        sender = (
            None
            if input_connection is None
            else asyncio.create_task(
                self._send_input(messages=messages, input_connection=input_connection)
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
                # The input ended or its channel closed, but the outputs may still be
                # running.
                if sender in done:
                    sender.result()
                    waiting.discard(sender)
                if all_received in done:
                    all_received.result()
                    # Only the input was attached to, and the user ended it.
                    if self._input_ended and not any(
                        attachment.direction.has_outbound
                        for attachment in self._connections
                    ):
                        break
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

    # Returns once the user leaves, or once the terminal is gone.
    async def _read_input(
        self,
        messages: asyncio.Queue[bytes | None],
        input_connection: WebsocketsChannelAPI | None,
    ) -> None:
        # Without input there is no prompt, which would be drawn over the output.
        if self._input_attachment is None or input_connection is None:
            await self._wait_for_control_key(characters="cd")
        elif self._input_attachment.content_type is ChannelContentType.TERMINAL:
            await self._read_keys(messages=messages, input_connection=input_connection)
        elif await self._read_lines(
            name=self._input_attachment.name,
            messages=messages,
            input_connection=input_connection,
        ):
            # Lines may still wait to be sent, so a second Ctrl-D does not leave.
            await self._wait_for_control_key(characters="c")

    async def _wait_for_control_key(self, characters: str) -> None:
        async with aclosing(_typed_text()) as batches:
            async for typed in batches:
                if _find_control_key(text=typed, characters=characters) is not None:
                    return

    # Returns True on Ctrl-D, once the end of the input is queued. False on Ctrl-C, or once
    # the terminal is gone.
    async def _read_lines(
        self,
        name: str,
        messages: asyncio.Queue[bytes | None],
        input_connection: WebsocketsChannelAPI,
    ) -> bool:
        prompt_session = PromptSession()
        while True:
            try:
                line = await prompt_session.prompt_async(message=f"{name}> ")
            except KeyboardInterrupt:
                return False
            except EOFError:
                # Without a terminal, every prompt would end like this.
                if prompt_session.input.closed:
                    return False
                messages.put_nowait(None)
                return True
            if input_connection.connected:
                messages.put_nowait(_encode_typed(text=line + "\n"))
            else:
                print_warning(f"'{name}' no longer takes input.")

    # Returns on Ctrl-], or once the terminal is gone.
    async def _read_keys(
        self,
        messages: asyncio.Queue[bytes | None],
        input_connection: WebsocketsChannelAPI,
    ) -> None:
        # The first half of an emoji, which Windows may hand over before the second.
        held = ""
        async with aclosing(_typed_text()) as batches:
            async for typed in batches:
                detach_key = _find_control_key(text=typed, characters="]")
                text = held + typed[:detach_key]
                held = ""
                if detach_key is None and "\ud800" <= text[-1:] <= "\udbff":
                    text, held = text[:-1], text[-1]
                if text and input_connection.connected:
                    messages.put_nowait(_encode_typed(text=text))
                if detach_key is not None:
                    return

    # Returns once the input was ended, or if its channel closed first, which its receiver
    # reports.
    async def _send_input(
        self,
        messages: asyncio.Queue[bytes | None],
        input_connection: WebsocketsChannelAPI,
    ) -> None:
        try:
            while (message := await messages.get()) is not None:
                await input_connection.send(message=message)
            # Set before the server closes an INPUT channel in answer, so that its receiver
            # does not announce that.
            self._input_ended = True
            await input_connection.end()
        except WebsocketsChannelClosedError:
            return
        except WebsocketsChannelInputNotAcceptedError as exc:
            print_warning(str(exc))

    async def _receive_until_closed(
        self, attachment: ChannelAttachment, connection: WebsocketsChannelAPI
    ) -> None:
        renderer = _ChannelRenderer(
            content_type=attachment.content_type,
            prefix=f"[{attachment.name}] " if self._prefixes_output else "",
            save_file=self._save_file,
        )
        try:
            try:
                async for message in connection:
                    renderer.render(message=message)
            # Before any notice, and also if the session is cancelled.
            finally:
                renderer.finish()
        except WebsocketsChannelClosedError as exc:
            # What a finished task's channels look like once they have been read.
            if exc.close_code == _NOT_OPEN_CLOSE_CODE:
                print_info(f"'{attachment.name}' is no longer open.")
            else:
                print_warning(str(exc))
            return
        except InvalidServerWebsocketAPIResponseError as exc:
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
        ended_by_user = self._input_ended and attachment == self._input_attachment
        if self._leaving or (
            ended_by_user and attachment.direction is ChannelDirection.INPUT
        ):
            return
        if (
            attachment == self._input_attachment
            and attachment.direction is ChannelDirection.BIDIRECTIONAL
            and not ended_by_user
        ):
            print_info(
                f"The server ended the output of '{attachment.name}'. If it still takes "
                "input, attach again to keep sending."
            )
        else:
            print_info(f"'{attachment.name}' has nothing more to send.")
