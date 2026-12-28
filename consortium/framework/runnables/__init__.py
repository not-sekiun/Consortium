"""The types that listeners, agent generators and plugins share as runnables.

A runnable reports its state as a [`Status`][consortium.framework.runnables.Status], and
its `on_fatal()` hook receives the
[`RunnableLifeCyclePhase`][consortium.framework.runnables.RunnableLifeCyclePhase] that
failed.
"""

from consortium.framework._core.runnables import RunnableLifeCyclePhase
from consortium.framework._core.runnables.runnable_status import Status

__all__ = ["RunnableLifeCyclePhase", "Status"]
