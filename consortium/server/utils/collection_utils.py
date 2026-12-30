from consortium.framework.service_exceptions.collection_service_exceptions import (
    InvalidPageError,
)


def check_page(limit: int | None, offset: int | None) -> None:
    if limit is not None and limit < 1:
        raise InvalidPageError(parameter="limit", minimum=1)
    if offset is not None and offset < 0:
        raise InvalidPageError(parameter="offset", minimum=0)
