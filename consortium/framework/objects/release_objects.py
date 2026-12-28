from datetime import datetime

from pydantic import BaseModel


# The schema of the release.json file, loaded by the release service. Served to clients
# as `consortium.api.models.server_models.ReleaseModel`.
class ReleaseFileModel(BaseModel):
    """A release of Consortium, as described by its `release.json` file.

    Attributes:
        version: The version, in the form PEP 440 defines.
        codename: The code name. Code names are reserved for every feature release.
        datetime_released: When it was released, or `None` if that is not known, such as
            for development versions, release candidates and nightly builds.
    """

    version: str
    codename: str
    datetime_released: datetime | None
