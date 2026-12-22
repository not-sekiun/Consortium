import pytest
from argon2 import PasswordHasher

from consortium.server import passwords


@pytest.fixture(autouse=True)
def fast_password_hasher(monkeypatch):
    """Use cheap Argon2 parameters so tests that create accounts stay fast."""
    monkeypatch.setattr(
        passwords,
        "_hasher",
        PasswordHasher(time_cost=1, memory_cost=8, parallelism=1),
    )
    monkeypatch.setattr(passwords, "_dummy_hash", None)
