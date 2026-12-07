from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ConflictError,
    NotFoundError,
    UnprocessableEntityError,
)


class RoleNotFoundError(NotFoundError):
    code = "ROLE_NOT_FOUND_ERROR"

    def __init__(self, role_id: str):
        super().__init__(
            f"Failed to find the requested role. No role was found with the provided "
            f"role ID '{role_id}'.",
        )


class EmptyRoleNameError(UnprocessableEntityError): ...


class RoleNameAlreadyExistsError(ConflictError): ...


class RoleInUseError(ConflictError): ...
