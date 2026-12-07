import pytest

from consortium.server.exceptions.infrastructure_exceptions.base_infrastructure_exception import (
    BaseInfrastructureError,
)
from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    BaseConfigLoadError,
    LoggingConfigLoadError,
    ServerConfigLoadError,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)


@pytest.mark.parametrize(
    ("error_type", "parent", "code"),
    [
        (BaseInfrastructureError, Exception, "BASE_INFRASTRUCTURE_ERROR"),
        (BaseConfigLoadError, BaseInfrastructureError, "BASE_CONFIG_LOAD_ERROR"),
        (ServerConfigLoadError, BaseConfigLoadError, "SERVER_CONFIG_LOAD_ERROR"),
        (LoggingConfigLoadError, BaseConfigLoadError, "LOGGING_CONFIG_LOAD_ERROR"),
        (BaseDatabaseError, BaseInfrastructureError, "BASE_DATABASE_ERROR"),
        (DatabaseIntegrityError, BaseDatabaseError, "DATABASE_INTEGRITY_ERROR"),
    ],
)
def test_exception_hierarchy_and_contract(error_type, parent, code):
    detail = {"path": "config.json", "context": [1, True, None, {"key": "value"}]}
    error = error_type(message="Something failed", detail=detail)

    assert error_type.__bases__ == (parent,)
    assert isinstance(error, BaseInfrastructureError)
    assert error_type.code == code
    assert error.code == code
    assert error.message == "Something failed"
    assert error.detail == detail
    assert error.args == ("Something failed",)
    assert str(error) == "Something failed"

    default_error = error_type()
    assert default_error.code == code
    assert default_error.message == ""
    assert default_error.detail is None
    assert default_error.args == ("",)
    assert str(default_error) == ""
