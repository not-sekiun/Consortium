import sys

from prompt_toolkit import HTML, PromptSession
from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.patch_stdout import patch_stdout

from consortium.client.ui.console import console


# The prompt of an interpreter. `location` is HTML, and can have fields to `format`.
def create_prompt(location: str | None) -> HTML:
    title = "Consortium" if location is None else f"Consortium ({location})"
    return HTML(f"<b>{title}\n{console.symbols.prompt} </b>")


# Whether a command may open an editor that reads keys. A resource file and a client
# that is not on a terminal have nobody to answer it.
def can_prompt(from_resource_file: bool) -> bool:
    return not from_resource_file and sys.stdin.isatty() and sys.stdout.isatty()


async def confirm_yes_no(prompt: AnyFormattedText) -> bool:
    # Let CancelledError propagate so task or session cancellation is not swallowed.
    try:
        with patch_stdout(raw=True):
            response = await PromptSession().prompt_async(message=prompt)
    except KeyboardInterrupt, EOFError:
        return False
    return response.strip().lower() in ("y", "yes")
