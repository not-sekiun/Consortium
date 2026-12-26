from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.patch_stdout import patch_stdout


async def confirm_yes_no(prompt: AnyFormattedText) -> bool:
    # Let CancelledError propagate so task or session cancellation is not swallowed.
    try:
        with patch_stdout(raw=True):
            response = await PromptSession().prompt_async(message=prompt)
    except KeyboardInterrupt, EOFError:
        return False
    return response.strip().lower() in ("y", "yes")
