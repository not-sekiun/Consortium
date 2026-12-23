import asyncio
import time

import pytest
from argon2 import PasswordHasher

from consortium.server.utils import password_utils

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def test_round_trip_verifies():
    password_hash = await password_utils.hash_password("s3cret")
    assert await password_utils.verify_password(password_hash, "s3cret") is True


async def test_wrong_password_returns_false():
    password_hash = await password_utils.hash_password("s3cret")
    assert await password_utils.verify_password(password_hash, "other") is False


async def test_malformed_hash_returns_false_without_logging_secrets():
    from loguru import logger

    messages: list[str] = []
    sink_id = logger.add(lambda m: messages.append(str(m)), level="DEBUG")
    try:
        assert await password_utils.verify_password("not-a-hash", "hunter2") is False
    finally:
        logger.remove(sink_id)
    assert messages
    joined = "\n".join(messages)
    assert "hunter2" not in joined
    assert "not-a-hash" not in joined


async def test_hashes_of_same_password_differ():
    first = await password_utils.hash_password("same")
    second = await password_utils.hash_password("same")
    assert first != second


async def test_hash_is_argon2id_phc_string():
    assert (await password_utils.hash_password("x")).startswith("$argon2id$")


async def test_needs_rehash_for_weaker_parameters():
    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash("x")
    assert password_utils.needs_rehash(weak) is False
    password_utils._hasher = PasswordHasher(time_cost=2, memory_cost=16, parallelism=1)
    assert password_utils.needs_rehash(weak) is True


async def test_verify_dummy_discards_result_and_caches_hash():
    assert password_utils._dummy_hash is None
    assert await password_utils.verify_dummy("anything") is None
    cached = password_utils._dummy_hash
    assert cached is not None and cached.startswith("$argon2id$")
    await password_utils.verify_dummy("anything")
    assert password_utils._dummy_hash == cached


async def test_concurrency_never_exceeds_semaphore_bound(monkeypatch):
    active = 0
    peak = 0

    class SlowHasher:
        def hash(self, password: str) -> str:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            time.sleep(0.02)
            active -= 1
            return "hash"

    monkeypatch.setattr(password_utils, "_hasher", SlowHasher())
    monkeypatch.setattr(password_utils, "_semaphore", None)
    await asyncio.gather(*(password_utils.hash_password("x") for _ in range(12)))
    assert 1 <= peak <= password_utils._MAX_CONCURRENT_HASHES


async def test_default_production_parameters_round_trip(monkeypatch):
    monkeypatch.setattr(password_utils, "_hasher", PasswordHasher())
    password_hash = await password_utils.hash_password("production")
    assert password_hash.startswith("$argon2id$")
    assert await password_utils.verify_password(password_hash, "production") is True
    assert await password_utils.verify_password(password_hash, "wrong") is False
    assert password_utils.needs_rehash(password_hash) is False
