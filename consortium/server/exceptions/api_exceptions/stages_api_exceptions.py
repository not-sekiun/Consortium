from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ConflictError,
    NotFoundError,
    UnprocessableEntityError,
)


class StageNotFoundError(NotFoundError): ...


class DuplicateStageKeyError(ConflictError): ...


class InvalidStageKeyError(UnprocessableEntityError): ...


class InvalidStageMaxDownloadsError(UnprocessableEntityError): ...


class InvalidStageAllowedListenersError(UnprocessableEntityError): ...
