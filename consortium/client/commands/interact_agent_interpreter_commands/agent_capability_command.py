import re
from argparse import ArgumentParser
from collections.abc import Iterable
from copy import deepcopy
from typing import Any

from prompt_toolkit.completion import (
    CompleteEvent,
    Completer,
    Completion,
    WordCompleter,
)
from prompt_toolkit.document import Document

from consortium.api.models.agent_capability_models import AgentCapabilityModel
from consortium.api.models.enums import OptionType
from consortium.api.models.option_models import OptionModel
from consortium.client.models.context_models import InteractAgentContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.argparse_actions import ExtendedHelpAction
from consortium.client.repl_interface.base_command import (
    BaseConnectedCommand,
)
from consortium.client.repl_interface.custom_completer import CustomCompleter
from consortium.client.repl_interface.lexer import Token, scan_tokens
from consortium.client.ui.formatters import (
    format_object_as_rich_ansi_highlight_str,
    format_opsec_level_epilog,
    format_rich_text_as_ansi,
    format_value_type_specification_epilog,
    format_value_type_specification_with_examples_epilog,
)
from consortium.client.ui.messages import print_error, print_info
from consortium.client.utils.commands.options import (
    convert_option_value_strings_to_option_value,
)

_RESERVED_OPTION_NAMES = frozenset({"help", "value_type", "help_full"})
_VALUE_TYPE_CHOICES = ("str", "int", "float", "bool")
_UNSET = sentinel("_UNSET")


def _escape_percent_signs(text: str) -> str:
    # Escape percent signs for argparse help text, internally argparse uses
    # percent signs for string formatting. Add a double percent sign to escape.
    return text.replace("%", "%%")


def _construct_help_default_str(value: Any) -> str:
    # Construct a string representation of a default value for help text.
    return (
        format_rich_text_as_ansi("[yellow] (Default: [/]")
        + format_object_as_rich_ansi_highlight_str(value=value)
        + format_rich_text_as_ansi("[yellow])[/]")
    )


def _normalize_option_name(name: str) -> str:
    # Normalize an option name to be compatible with argparse.
    # Converts to lowercase, replaces any non-alphanumeric characters (except
    # underscores) with underscores, and ensures it doesn't start with a digit.
    # Convert to lowercase
    normalized = name.lower()
    # Replace any non-alphanumeric characters (except underscores) with underscores
    normalized = re.sub(r"[^a-z0-9_]", "_", normalized)
    # Collapse multiple underscores into one
    normalized = re.sub(r"_+", "_", normalized)
    # Strip leading/trailing underscores
    normalized = normalized.strip("_")
    # If it starts with a digit, prefix with underscore
    if normalized and normalized[0].isdigit():
        normalized = f"_{normalized}"
    # If empty after normalization, use a placeholder
    if not normalized:
        normalized = "option"
    return normalized


def _generate_abbreviated_flags_from_option_name_list(
    option_name_list: list[str],
    reserved_flags: set[str] | None = None,
) -> dict[str, str | None]:
    if reserved_flags is None:
        reserved_flags = set()

    flags: dict[str, str | None] = {}
    conflicts: list[str] = []

    # Assign single-letter flags where possible on the first pass.
    for name in option_name_list:
        if not name:
            flags[name] = None
            continue
        candidate_flag = f"-{name[0].lower()}"
        if (
            candidate_flag not in flags.values()
            and candidate_flag not in reserved_flags
        ):
            flags[name] = candidate_flag
        else:
            conflicts.append(name)

    # Resolve conflicts on the second pass by finding the next available flag.
    for name in conflicts:
        assigned = False
        for length in range(1, len(name) + 1):
            candidate_flag = f"-{name[:length].lower()}"
            if (
                candidate_flag not in flags.values()
                and candidate_flag not in reserved_flags
            ):
                flags[name] = candidate_flag
                assigned = True
                break
        if not assigned:
            # Leave unflagged when every prefix collides with existing/reserved flags.
            flags[name] = None

    return flags


def _is_single_value_option(option: OptionModel) -> bool:
    # Check if an option accepts a single value
    return option.option_type in (
        OptionType.SINGLE_VALUE_OPTION,
        OptionType.CHOICE_VALUE_OPTION,
    )


def _is_multi_value_option(option: OptionModel) -> bool:
    # Check if an option accepts multiple values
    return option.option_type in (
        OptionType.LIST_VALUE_OPTION,
        OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
        OptionType.DICTIONARY_VALUE_OPTION,
    )


def _determine_positional_options(
    options: dict[str, OptionModel],
) -> list[str]:
    # Returns a list of original option names that should be positional, in order by
    # determining if they accept single or multiple values and if they are required
    # with no default value.
    #
    # Rules:
    # 1. Only arguments that are required AND have no default value can be positional.
    # 2. All required single-value options with NO default value can unconditionally be
    # positional.
    # 3. There can only ever be one required multi-value option with NO default value
    # as a positional, and it must always come last. This option can be bounded or
    # unbounded, and have variable or exact length.

    required_single_value_options: list[str] = []
    required_multi_value_options: list[str] = []

    for original_name, option in options.items():
        if not option.required or option.default_value is not None:
            continue
        if _is_single_value_option(option):
            required_single_value_options.append(original_name)
        elif _is_multi_value_option(option):
            required_multi_value_options.append(original_name)

    # Multiple required multi-value options, omit all from positional list only return
    # single-value options
    if len(required_multi_value_options) > 1:
        return required_single_value_options

    # Build positional list with single values first, then the single multi-value
    # option last. Due to the earlier checks, there can only be one or no multi-value
    # options here.
    positional_options = required_single_value_options.copy()
    positional_options.extend(required_multi_value_options)

    return positional_options


class _AgentCapabilityCompleter(Completer):
    def __init__(
        self,
        flag_names: list[str],
        single_value_flags: set[str],
        multi_value_flags: set[str],
        flag_choices: dict[str, tuple[str, ...]],
        positional_choices: list[tuple[str, ...]],
        last_positional_is_multi: bool,
    ) -> None:
        self._flag_names = tuple(flag_names)
        self._single_value_flags = frozenset(single_value_flags)
        self._multi_value_flags = frozenset(multi_value_flags)
        self._flag_choices = flag_choices
        self._positional_choices = positional_choices
        self._last_positional_is_multi = last_positional_is_multi

    def _candidates_for_document(
        self, document: Document
    ) -> tuple[Token, tuple[str, ...]]:
        text_before_cursor = document.text_before_cursor
        tokens = scan_tokens(text_before_cursor)
        if tokens and tokens[-1].end == len(text_before_cursor):
            active_token = tokens.pop()
        else:
            active_token = Token(
                "",
                len(text_before_cursor),
                len(text_before_cursor),
            )

        current_flag: str | None = None
        remaining_flag_values: int | None = None
        positional_index = 0
        after_double_dash = False

        for token in tokens:
            value = token.value
            if not after_double_dash and value == "--":
                after_double_dash = True
                current_flag = None
                remaining_flag_values = None
            elif not after_double_dash and value.startswith("-"):
                flag_key = value.split("=", 1)[0]
                if "=" in value:
                    current_flag = None
                    remaining_flag_values = None
                elif flag_key in self._single_value_flags:
                    current_flag = flag_key
                    remaining_flag_values = 1
                elif flag_key in self._multi_value_flags:
                    current_flag = flag_key
                    remaining_flag_values = None
                else:
                    current_flag = None
                    remaining_flag_values = None
            elif current_flag is not None:
                if remaining_flag_values is not None:
                    remaining_flag_values -= 1
                    if remaining_flag_values == 0:
                        current_flag = None
                        remaining_flag_values = None
            else:
                positional_index += 1

        if not after_double_dash and active_token.value.startswith("-"):
            return active_token, self._flag_names

        if current_flag is not None:
            return active_token, self._flag_choices.get(current_flag, ())

        if positional_index < len(self._positional_choices):
            return active_token, self._positional_choices[positional_index]

        if (
            self._last_positional_is_multi
            and self._positional_choices
            and self._positional_choices[-1]
        ):
            return active_token, self._positional_choices[-1]

        return active_token, self._flag_names

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        active_token, candidates = self._candidates_for_document(document)
        if not candidates:
            return
        word_completer = WordCompleter(
            list(candidates), ignore_case=True, sentence=True
        )
        token_document = Document(active_token.value)
        for completion in word_completer.get_completions(
            token_document, complete_event
        ):
            yield CustomCompleter._encode_completion(completion, active_token, document)


# Command objects need to be constructed dynamically based on the agent capabilities
# that are present.
def construct_agent_capability_command(
    agent_capability: AgentCapabilityModel,
    invocation_name: str | None = None,
) -> BaseConnectedCommand[InteractAgentContext]:
    capability_name = agent_capability.name
    opsec_epilog = (
        format_opsec_level_epilog(opsec_level=agent_capability.opsec_level)
        if agent_capability.opsec_level is not None
        else ""
    )

    class AgentCapabilityCommand(BaseConnectedCommand[InteractAgentContext]):
        name = invocation_name if invocation_name is not None else capability_name
        description = agent_capability.description
        epilog = opsec_epilog + format_value_type_specification_epilog()
        group = "Agent Capability Commands"
        opsec_level = agent_capability.opsec_level

        def configure_parser(self, parser: ArgumentParser) -> None:
            # Store per-instance parsing state so instances never share containers.
            self._original_to_normalized_name_map: dict[str, str] = {}
            self._positional_option_names: set[str] = set()
            self._flag_toggle_option_names: set[str] = set()

            options = dict(sorted(agent_capability.options.items()))

            # Build the normalized name mapping and handle potential collisions
            normalized_names: dict[str, str] = {}  # normalized -> original
            for original_name in options.keys():
                normalized = _normalize_option_name(original_name)
                # Handle collisions against existing names and built-in argparse dests.
                base_normalized = normalized
                counter = 1
                while (
                    normalized in normalized_names
                    or normalized in _RESERVED_OPTION_NAMES
                ):
                    normalized = f"{base_normalized}_{counter}"
                    counter += 1
                normalized_names[normalized] = original_name

            # Store the mapping: original -> normalized (for use in run())
            self._original_to_normalized_name_map = {
                v: k for k, v in normalized_names.items()
            }

            # Determine which options should be positional
            positional_option_names = _determine_positional_options(options)

            # Store positional option names for use in run()
            self._positional_option_names = set(positional_option_names)

            # Generate abbreviated flags for non-positional options only
            non_positional_normalized_names = [
                norm_name
                for norm_name, orig_name in normalized_names.items()
                if orig_name not in positional_option_names
            ]
            abbreviated_flags = _generate_abbreviated_flags_from_option_name_list(
                non_positional_normalized_names,
                reserved_flags={"-h", "-t"},
            )

            positional_choices: list[tuple[str, ...]] = []
            flag_names: list[str] = []
            single_value_flags: set[str] = {"--value-type", "-t"}
            multi_value_flags: set[str] = set()
            flag_choices: dict[str, tuple[str, ...]] = {
                "--value-type": _VALUE_TYPE_CHOICES,
                "-t": _VALUE_TYPE_CHOICES,
            }

            # First, add positional arguments in order
            for original_name in positional_option_names:
                normalized_name = self._original_to_normalized_name_map[original_name]
                option = options[original_name]

                # Configure nargs based on option type
                if _is_single_value_option(option):
                    nargs = 1
                else:
                    # Multi-value option (list/toggleable/dictionary)
                    # When a multi-value option is required and has no default value, it
                    # is reasonable to send an empty list or dictionary as the value.
                    # Hence we allow nargs="*" here for 0 or more values. Range
                    # specifications are not supported by argparse so this is as much
                    # as we can reasonably do, we let the server handle more validation.
                    nargs = "*"

                # Always parse as str so inline :type and -t reach the conversion.
                parser.add_argument(
                    normalized_name,
                    help=_escape_percent_signs(text=option.description),
                    nargs=nargs,
                    type=str,
                    metavar=original_name.upper(),
                )

                if option.option_type in (
                    OptionType.CHOICE_VALUE_OPTION,
                    OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
                ):
                    positional_choices.append(
                        tuple(str(v) for v in option.available_values)
                    )
                else:
                    positional_choices.append(())

            # Then, add non-positional arguments as flags
            for normalized_name, original_name in normalized_names.items():
                if original_name in positional_option_names:
                    continue  # Already added as positional

                option = options[original_name]
                short_flag = abbreviated_flags[normalized_name]
                long_flag = f"--{normalized_name}"
                option_flags = (
                    (short_flag, long_flag) if short_flag is not None else (long_flag,)
                )
                flag_names.append(long_flag)
                if short_flag is not None:
                    flag_names.append(short_flag)

                # Check for special case single value option non-positional arguments
                # that accept a boolean and have a default value. For convenience these
                # can be `store_true`/`store_false` parameters to avoid needing to pass
                # in True or False values
                if (
                    _is_single_value_option(option)
                    and getattr(option, "value_type", None) == "bool"
                    and not option.required
                ):
                    default = option.default_value
                    store_action = "store_false" if default else "store_true"

                    parser.add_argument(
                        *option_flags,
                        help=_escape_percent_signs(text=option.description)
                        + _construct_help_default_str(value=default),
                        action=store_action,
                        default=_UNSET if default is None else default,
                    )
                    self._flag_toggle_option_names.add(original_name)
                    continue

                # Configure nargs based on option type
                if _is_single_value_option(option):
                    nargs = "?"
                    default = option.default_value
                    help_default = (
                        ""
                        if default is None and option.required
                        else _construct_help_default_str(value=default)
                    )
                    single_value_flags.update(option_flags)
                    if option.option_type == OptionType.CHOICE_VALUE_OPTION:
                        choices = tuple(str(v) for v in option.available_values)
                        for flag in option_flags:
                            flag_choices[flag] = choices
                else:
                    nargs = "*"
                    help_default = ""
                    multi_value_flags.update(option_flags)
                    if option.option_type == OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION:
                        choices = tuple(str(v) for v in option.available_values)
                        for flag in option_flags:
                            flag_choices[flag] = choices

                # Always parse as str and use _UNSET so unpassed defaults bypass -t.
                parser.add_argument(
                    *option_flags,
                    help=_escape_percent_signs(text=option.description + help_default),
                    nargs=nargs,
                    type=str,
                    required=option.required and option.default_value is None,
                    default=_UNSET,
                    metavar=original_name.upper(),
                )

            # Add the value-type flag for explicit type specification
            parser.add_argument(
                "--value-type",
                "-t",
                help="Value type to use for an option value. Applies to all values",
                choices={"str", "int", "float", "bool"},
                nargs="?",
                default=None,
                metavar="VALUE_TYPE",
            )
            parser.add_argument(
                "--help-full",
                help=(
                    "Show this help message and include detailed examples "
                    "for specifying option value types."
                ),
                action=ExtendedHelpAction,
                epilog=opsec_epilog
                + format_value_type_specification_with_examples_epilog(
                    example_prefix=f"{self.name} --<option>",
                ),
            )

            flag_names.extend(["--value-type", "-t", "--help-full"])
            last_positional_is_multi = bool(
                positional_option_names
            ) and _is_multi_value_option(options[positional_option_names[-1]])
            self.autocompletes = _AgentCapabilityCompleter(
                flag_names=flag_names,
                single_value_flags=single_value_flags,
                multi_value_flags=multi_value_flags,
                flag_choices=flag_choices,
                positional_choices=positional_choices,
                last_positional_is_multi=last_positional_is_multi,
            )

        async def run(
            self,
            context: InteractAgentContext,
        ) -> InterpreterSignal:
            parsed_args = context.parsed_args
            client_rest_api_connection = context.client_session.rest_api

            options = agent_capability.options
            arguments = {}
            value_type_flag = getattr(parsed_args, "value_type", None)

            for original_name, option in options.items():
                # Get the normalized name for this option
                normalized_name = self._original_to_normalized_name_map.get(
                    original_name
                )
                if normalized_name is None:
                    continue

                # Get the value(s) from parsed args using normalized (`parsed_args`
                # attribute) name
                option_value = getattr(parsed_args, normalized_name, _UNSET)

                # Check if the option is a toggleable flag
                if (
                    original_name in self._flag_toggle_option_names
                    and option_value is not _UNSET
                ):
                    arguments[original_name] = bool(option_value)
                    continue

                # Unpassed flag: keep the default directly without -t override. The server
                # needs every required option, also one that has a default.
                if option_value is _UNSET:
                    if option.default_value is not None:
                        arguments[original_name] = deepcopy(option.default_value)
                    continue

                # Flag passed with no value (nargs="?"); fall back to default if any.
                if option_value is None:
                    if option.default_value is not None:
                        arguments[original_name] = deepcopy(option.default_value)
                    continue

                # Handle empty list case
                if isinstance(option_value, list) and len(option_value) == 0:
                    # For positional multi-value arguments, no values are valid
                    # (it means no values were provided, which is allowed for nargs="*")
                    if original_name in self._positional_option_names:
                        if option.option_type == OptionType.LIST_VALUE_OPTION:
                            arguments[original_name] = []
                        elif option.option_type == OptionType.DICTIONARY_VALUE_OPTION:
                            arguments[original_name] = {}
                        else:
                            arguments[original_name] = dict.fromkeys(
                                option.available_values, False
                            )
                        continue
                    else:
                        # For flagged arguments with empty list, use default if available
                        if option.default_value is not None:
                            arguments[original_name] = deepcopy(option.default_value)
                        continue

                # Convert to list of strings for the conversion
                if isinstance(option_value, list):
                    value_strings = [str(v) for v in option_value]
                else:
                    value_strings = [str(option_value)]

                try:
                    _parameter_name, parameter_value = (
                        convert_option_value_strings_to_option_value(
                            option=option,
                            value_strings=value_strings,
                            value_type_flag=value_type_flag,
                        )
                    )
                    # Use original name for the arguments dict
                    arguments[original_name] = parameter_value
                except ValueError as exc:
                    print_error(str(exc))
                    return ContinueSignal()

            task = await client_rest_api_connection.task_agent_by_agent_id(
                agent_id=context.agent.agent_id,
                command=capability_name,
                arguments=arguments,
            )
            print_info(
                f"Tasked agent '{context.agent.name}' "
                f"({context.agent.agent_id}) with task "
                f"'{task.command}' ({task.task_id}).",
            )
            if task.channels:
                channels = ", ".join(
                    f"'{name}' ({channel.direction})"
                    for name, channel in sorted(task.channels.items())
                )
                print_info(
                    f"Opened channels: {channels}. Attach to them with: "
                    f"task attach {task.task_id}"
                )

            return ContinueSignal()

    return AgentCapabilityCommand()
