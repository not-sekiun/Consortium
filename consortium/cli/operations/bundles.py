import json
import pathlib

from pydantic import BaseModel, ConfigDict, ValidationError

from consortium.cli.output import CLIOperationError
from consortium.server.utils.error_utils import format_validation_error

# The file that marks a folder as an extension bundle: every extension below the folder
# belongs to the bundle. Only the CLI knows about bundles. To the server a bundle is one
# more folder that groups extensions.
BUNDLE_FILE_NAME = "bundle.json"

# The folder that `extension install` puts bundles in. A convention, like the category
# folders of the extension types.
BUNDLES_DIRECTORY = "bundles"


class ExtensionBundleModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    # The name of the folder the bundle is installed in.
    name: str
    description: str = ""


def read_bundle(bundle_directory: pathlib.Path) -> ExtensionBundleModel:
    bundle_path = bundle_directory / BUNDLE_FILE_NAME
    try:
        return ExtensionBundleModel.model_validate(
            json.loads(bundle_path.read_text(encoding="utf-8"))
        )
    except (OSError, UnicodeError, ValueError) as error:
        message = (
            format_validation_error(exc=error)
            if isinstance(error, ValidationError)
            else str(error)
        )
        raise CLIOperationError(f"Invalid {BUNDLE_FILE_NAME}: {message}") from error


def find_bundle_directory(
    directory: pathlib.Path, root: pathlib.Path
) -> pathlib.Path | None:
    """Finds the bundle that a folder is in.

    Args:
        directory: The folder, at or below `root`. It is not checked itself.
        root: The folder to stop at, which is checked too.

    Returns:
        The closest folder above `directory` that holds a bundle file, or `None`.
    """
    for parent in directory.relative_to(root).parents:
        if (root / parent / BUNDLE_FILE_NAME).is_file():
            return root / parent
    return None
