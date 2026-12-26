from unittest.mock import Mock

import pytest

from consortium.harness import start_harness


# Starting the harness removes every log sink, the test run's included, and opens the log
# file of the shipped config.
@pytest.fixture(autouse=True)
def harness_logger(monkeypatch):
    logger = Mock()
    monkeypatch.setattr(start_harness, "logger", logger)
    return logger


@pytest.fixture
def anyio_backend():
    return "asyncio"
