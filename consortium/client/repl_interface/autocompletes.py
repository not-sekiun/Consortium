from collections.abc import Iterable, Mapping, Sequence
from enum import Enum, auto

from prompt_toolkit.completion import Completer


# Sentinels standing in for values that are only known at runtime. Commands declare
# them like any other completion token and the completer resolves only the active branch
# on demand when completions are requested.
class Autocomplete(Enum):
    COMMANDS = auto()
    CLIENT_SESSION_ID = auto()
    # A server of the client configuration
    SERVER_NAME = auto()
    LISTENER_ID = auto()
    # Every listener ID carrying the parameter names of that specific listener
    LISTENER_ID_WITH_PARAMETERS = auto()
    LISTENER_TEMPLATE_ID = auto()
    AGENT_ID = auto()
    AGENT_TASK_ID = auto()
    CHANNEL_ID = auto()
    AGENT_GENERATOR_ID = auto()
    # Every agent generator ID carrying the parameter names of that specific generator
    AGENT_GENERATOR_ID_WITH_PARAMETERS = auto()
    AGENT_TEMPLATE_ID = auto()
    REMOTE_PROVIDER_ID = auto()
    ASSET_ID = auto()
    ARTIFACT_ID = auto()
    PAYLOAD_ID = auto()
    STAGE_ID = auto()
    USER_ID = auto()
    USER_ACCOUNT_ID = auto()
    ROLE_ID = auto()
    # The options of whichever template the current interpreter is scoped to
    TEMPLATE_OPTION = auto()
    # The same options, each completing the values it accepts and showing its type and
    # value in the menu
    TEMPLATE_OPTION_WITH_VALUES = auto()


# A completer for what follows one token, which also says what that token is, so that
# the menu that offers the token can show it.
class DescribedCompleter(Completer):
    description: str
    # Without values of its own to offer, what follows the token completes as a path.
    offers_values: bool


# The normalized form: a completion tree whose branches terminate in `None` (or in a
# `Completer` that takes over from that point onwards)
type AutocompleteDict = dict[str | Autocomplete, AutocompleteDict | Completer | None]

# The declarative form a command may use for its `autocompletes` class attribute. A
# bare value completes a single token, a list completes a linear chain of tokens (each
# element being the only completion offered after the previous one) and a dictionary
# describes a full tree with any of the above nested inside it.
type AutocompleteSpec = (
    str
    | Autocomplete
    | list[str | Autocomplete | AutocompleteSpec]
    | dict[str | Autocomplete, AutocompleteSpec]
    | Completer
    | None
)

# Runtime values a single sentinel resolves into: either plain tokens sharing the
# declared subtree, or a mapping from token to a per-token dependent subtree.
type AutocompleteResolutionValue = Iterable[str] | Mapping[str, AutocompleteSpec]
type AutocompleteResolutions = Mapping[Autocomplete, AutocompleteResolutionValue]


# Expand the shorthand a command declares into the nested dictionary form the completer
# expects. Idempotent, so re-normalizing an already normalized tree is a no-op (which
# matters because subclasses inherit an already normalized attribute).
def normalize_autocompletes(
    autocompletes: AutocompleteSpec,
) -> AutocompleteDict | Completer | None:
    match autocompletes:
        case None | Completer():
            return autocompletes
        case str() | Autocomplete():
            return {autocompletes: None}
        case dict():
            return {
                key: normalize_autocompletes(subtree)
                for key, subtree in autocompletes.items()
            }
        case list() | tuple():
            return _normalize_chain(chain=autocompletes)
        case _:
            raise TypeError(
                f"Unsupported autocomplete declaration '{autocompletes!r}' of type "
                f"'{type(autocompletes).__name__}'",
            )


def _normalize_chain(
    chain: Sequence[AutocompleteSpec],
) -> AutocompleteDict | Completer | None:
    normalized = None
    # Built from the tail backwards so that each token in the chain points at the
    # remainder of the chain
    for element in reversed(chain):
        if isinstance(element, str | Autocomplete):
            normalized = {element: normalized}
        elif normalized is None:
            # Anything that isn't a plain token can only be the tail of the chain,
            # there is nothing meaningful to nest underneath it
            normalized = normalize_autocompletes(element)
        else:
            raise TypeError(
                f"Nested autocomplete declaration '{element!r}' is only allowed as the "
                "last element of an autocomplete chain",
            )
    return normalized


# Expand only the top-level keys of a single node without recursing into child branches.
def expand_autocomplete_node(
    node: AutocompleteDict,
    resolutions: AutocompleteResolutions,
) -> AutocompleteDict:
    expanded: AutocompleteDict = {}
    for key, declared_subtree in node.items():
        if not isinstance(key, Autocomplete):
            expanded[key] = declared_subtree
            continue
        for value, dependent_subtree in _as_value_map(resolutions.get(key)).items():
            expanded[value] = _merge_subtrees(
                dependent_subtree=normalize_autocompletes(dependent_subtree),
                declared_subtree=declared_subtree,
            )
    return expanded


def _as_value_map(
    values: AutocompleteResolutionValue | None,
) -> Mapping[str, AutocompleteSpec]:
    if values is None:
        return {}
    if isinstance(values, Mapping):
        return values
    return dict.fromkeys(values)


# Completions that a single runtime value brings with it (eg the parameter names of one
# specific listener) are merged underneath that value alongside whatever the command
# declared underneath the sentinel itself
def _merge_subtrees(
    dependent_subtree: AutocompleteDict | Completer | None,
    declared_subtree: AutocompleteDict | Completer | None,
) -> AutocompleteDict | Completer | None:
    if dependent_subtree is None:
        return declared_subtree
    if declared_subtree is None:
        return dependent_subtree
    if not isinstance(dependent_subtree, dict) or not isinstance(
        declared_subtree, dict
    ):
        raise TypeError(
            "Cannot merge a resolved autocomplete subtree with a declared one when "
            "either of them terminates in a completer",
        )
    return dependent_subtree | declared_subtree
