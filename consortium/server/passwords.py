"""Password hashing for user accounts (Argon2id via argon2-cffi).

Hashes are self-describing PHC strings, so the parameters can be raised later and
``needs_rehash`` reports which stored hashes should be upgraded.

Every hash and verify runs in a worker thread so it never blocks the event loop, and
behind a semaphore so concurrent logins cannot exhaust CPU or memory. Neither passwords
nor hashes are ever logged.
"""

import asyncio
import os
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from loguru import logger

# Argon2 pre-hashes long input, so this limit mainly bounds request bodies.
MAX_PASSWORD_LENGTH = 1024

_hasher = PasswordHasher()
_dummy_hash: str | None = None

_MAX_CONCURRENT_HASHES = min(4, os.cpu_count() or 1)
_semaphore: asyncio.Semaphore | None = None
_semaphore_loop: asyncio.AbstractEventLoop | None = None


def _get_semaphore() -> asyncio.Semaphore:
    """Return the hashing semaphore, bound to the running event loop."""
    global _semaphore, _semaphore_loop
    loop = asyncio.get_running_loop()
    if _semaphore is None or _semaphore_loop is not loop:
        _semaphore = asyncio.Semaphore(_MAX_CONCURRENT_HASHES)
        _semaphore_loop = loop
    return _semaphore


async def _run_bounded(func, *args):
    async with _get_semaphore():
        return await asyncio.to_thread(func, *args)


async def hash_password(password: str) -> str:
    """Hash a plaintext password into an Argon2id PHC string."""
    return await _run_bounded(_hasher.hash, password)


async def verify_password(password_hash: str, password: str) -> bool:
    """Return True when the password matches the hash.

    Never raises: a mismatch or an unusable hash both return False. The error log for
    an unusable hash names only the exception type.
    """
    try:
        await _run_bounded(_hasher.verify, password_hash, password)
    except VerifyMismatchError:
        return False
    except (InvalidHashError, VerificationError) as exc:
        logger.error("Password verification failed: {}", type(exc).__name__)
        return False
    except Exception as exc:  # noqa: BLE001 - verification must never raise to callers
        logger.error("Password verification failed: {}", type(exc).__name__)
        return False
    return True


def needs_rehash(password_hash: str) -> bool:
    """Return True when the hash was made with parameters weaker than the current ones."""
    try:
        return _hasher.check_needs_rehash(password_hash)
    except Exception:  # noqa: BLE001 - an unparsable hash is handled by verify_password
        return False


async def verify_dummy(password: str) -> None:
    """Spend the same time as a real verify, so unknown usernames are not distinguishable."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = await hash_password(secrets.token_urlsafe(16))
    await verify_password(_dummy_hash, password)
