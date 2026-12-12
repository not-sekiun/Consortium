import collections.abc
from typing import Any

# What the fake extensions written by `fake_extensions.py` report to the test that loaded
# them. It is a module of its own, imported by the extensions' code, so that every
# import of an extension (a reload makes a new one) reports to the same lists.

# Every hook that ran, as (hook, label), in order.
calls: list[tuple[str, str]] = []
# An exception to raise from a hook of an extension, by (hook, label).
failures: dict[tuple[str, str], BaseException] = {}
# A coroutine function to await in a hook of an extension, by (hook, label), before the
# failure is raised.
callbacks: dict[tuple[str, str], collections.abc.Callable[[], Any]] = {}


def reset() -> None:
    calls.clear()
    failures.clear()
    callbacks.clear()


async def run(hook: str, label: str) -> None:
    calls.append((hook, label))
    if (hook, label) in callbacks:
        await callbacks[(hook, label)]()
    if (hook, label) in failures:
        raise failures[(hook, label)]


def labels_of(hook: str) -> list[str]:
    return [label for called_hook, label in calls if called_hook == hook]
