from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document


# The completions an interpreter offers for `text`, as typed, or on Tab with
# `completion_requested` (which also opens the path fallback).
async def completions_for(
    interpreter, text: str, completion_requested: bool = False
) -> set[str]:
    return {
        completion.text
        async for completion in interpreter.completer.get_completions_async(
            Document(text), CompleteEvent(completion_requested=completion_requested)
        )
    }
