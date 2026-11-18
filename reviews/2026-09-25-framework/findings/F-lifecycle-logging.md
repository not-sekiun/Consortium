# F-lifecycle-logging - Component lifecycle, metadata/status, event logging, signals

Reviewed at commit `0cf087c2ec6ec1c8d620e9c32a412d052c91aa1a` on 2026-09-28. Effort: high. Files:

- `consortium/framework/_core/components/component_life_cycle.py`
- `consortium/framework/_core/components/component_metadata.py`
- `consortium/framework/_core/components/component_status.py`
- `consortium/framework/_core/components/__init__.py`
- `consortium/framework/_core/event_logging/event_logger.py`
- `consortium/framework/_core/event_logging/event_log.py`
- `consortium/framework/_core/event_logging/event_log_models.py`
- `consortium/framework/_core/utils.py`
- All nine files in `consortium/framework/signal_exceptions/`: `__init__.py`, `_component_signal_exceptions.py`, `base_signal_exception.py`, `agent_capabilties_signal_exception.py`, `agent_generators_signal_exceptions.py`, `event_hooks_signal_exceptions.py`, `listeners_signal_exceptions.py`, `options_signal_exceptions.py`, `plugins_signal_exceptions.py`.

## Findings

### [SEV: med] Cancelling a start or stop operation strands the lifecycle in a transitional state
- **File:** `consortium/framework/_core/components/component_life_cycle.py:124-156,169-207,248-256,277-285`.
- **Category:** error-handling
- **What:** `start()` and `stop()` change state before awaiting their hooks, but handle only signal exceptions and `Exception`. `asyncio.CancelledError` bypasses both handlers, leaving STARTED or STOPPING without completing or rolling back the operation.
- **Failure scenario:** A framework caller cancels a task awaiting an asynchronous `on_started()`. The instance remains STARTED with no runtime task and an unset `_start_concluded`; start, stop, cancel and reset cannot recover it, and `wait_until_started()` hangs. Cancellation during `on_stopped()` similarly leaves STOPPING with an unset stop event and potentially a still-running runtime task. These hooks are awaited directly by the normal service lifecycle methods, without an intervening cancellation cleanup mechanism.
- **Fix:** Define cancellation cleanup for each transitional phase, settle status and the start notification consistently, and re-raise cancellation. Cleanup must account for partially acquired component resources rather than merely making the status look reusable.
- **Confidence:** high; the state changes, await points and exception boundaries are explicit. This concerns cancellation of the operation caller, separate from C's uncancelled generator build-step task.

### [SEV: med] Restart and reset can detach a prior run that has not finished
- **File:** `consortium/framework/_core/components/component_life_cycle.py:114-126,156-157,206-207,277-288,363-365,376-378,392-393`.
- **Category:** error-handling
- **What:** Restart/reset eligibility uses terminal status alone, although STOPPED can precede runtime-loop drainage and COMPLETED/ERRORED precede awaited terminal hooks. A new run can overwrite the task handle while the old run still executes; the old task's unconditional done callback then clears the new handle.
- **Failure scenario:** Run A reaches COMPLETED and blocks in `on_completed()`. Another caller starts run B, which reaches RUNNING. When A's hook returns, A's done callback sets `_runtime_loop_task=None` even though B is active. `wait_until_stopped()` now returns immediately, and `cancel()` takes its missing-task shortcut, marks B CANCELLED and returns without cancelling B or invoking its cancellation hook. Reset during A's terminal hook likewise drops its handle. Immediate stop-then-start without joining the old run exposes the same generation overlap; ordinary listener/plugin stop services default to `blocking=False`.
- **Fix:** Keep run ownership until its task and terminal hooks finish; prevent or join an unfinished previous run before start/reset. Clear the task handle only when the callback's task is still the stored task. Do not let an older run's callbacks or error handling mutate a newer run's state.
- **Confidence:** high; terminal-before-hook ordering and unconditional handle clearing establish the interleaving directly. The explicit plugin restart service already waits for stop and avoids the simple sequential stop/start variant.

### [SEV: med] A pending stop guard cannot safely reconcile independent runtime completion or failure
- **File:** `consortium/framework/_core/components/component_life_cycle.py:169-207,355-389`; `consortium/framework/_core/components/component_status.py:52-58,107-111`.
- **Category:** error-handling
- **What:** While `on_stopped()` awaits, the runtime loop continues outside the lifecycle lock. The rollback assumes that withholding `stop_event` keeps the runtime alive, but `on_running()` can finish or fail independently; the two paths then commit incompatible outcomes.
- **Failure scenario:** `on_running()` awaits a finite operation that finishes while an asynchronous stop guard is pending. The loop sees STOPPING, skips completion and exits; the guard then raises `ComponentStopError`, restoring RUNNING with no live task. If the runtime instead raises `ComponentRuntimeError` during that wait, its STOPPING-to-ERRORED transition raises an uncaught `AssertionError`. An ordinary runtime exception can move to FATAL, after which the guard's successful STOPPED transition also asserts.
- **Fix:** Coordinate the runtime outcome with the pending stop decision. Preserve completion/failure until the guard settles, and only restore RUNNING if a live run remains. Ensure concurrent terminal outcomes are handled through the framework error contract rather than invalid state transitions.
- **Confidence:** high; the independent await paths and transition table are explicit. Existing tests cover refusal while parked specifically on `stop_event` and natural completion with an accepted stop; neither settles these cases.

### [SEV: med] Metadata validation treats ordinary annotated instance fields as required class configuration
- **Status (2026-11-19, `166ea518`): implemented in `ae5b13ef`.** Presence/type checks use the declared metadata-model fields, with an annotated-instance-state regression in `test_components.py`. The other lifecycle findings remain open. No tests were run during this status update; evidence below is historical.
- **File:** `consortium/framework/_core/components/component_metadata.py:93-98,115-123`. Confirmation: `consortium/framework/plugins/base_plugin.py:112-120`.
- **Category:** error-handling
- **What:** The missing-field check iterates every annotation returned by `get_type_hints(cls)`, rather than the metadata model's fields. A subclass's own instance-state annotations are therefore required to have class-level values before an instance can be constructed.
- **Failure scenario:** A plugin subclass declares `label = "worker"` and `connection: object`, assigning `self.connection` in `__init__()`. Defining the class invokes `_validate_metadata()`, which raises the missing-configuration exception for `connection`; construction never reaches its initializer. Removing the type annotation changes whether the otherwise identical component can load.
- **Fix:** Restrict metadata presence/type introspection to the selected metadata model's fields, including intentional domain extensions such as plugin `autostart`. Leave unrelated component instance annotations alone.
- **Confidence:** high; the unrestricted annotation loop and automatic subclass validation are explicit. No component implementations were inspected or executed.

### [SEV: low] Reset leaves the previous start-completion notification set
- **File:** `consortium/framework/_core/components/component_life_cycle.py:248-256,277-288`.
- **Category:** error-handling
- **What:** `reset()` restores INITIALIZED but does not clear `_start_concluded`. After any completed start attempt, an initialized instance therefore retains the previous attempt's notification.
- **Failure scenario:** A caller waits for a run to stop, resets it, then launches `wait_until_started()` before scheduling the next start. The waiter returns immediately although the component is still INITIALIZED and has not begun starting. The same ordering on a newly constructed instance correctly waits.
- **Fix:** Clear the start-completion notification when resetting to a fresh initialized lifecycle, together with the existing stop-event reset.
- **Confidence:** high; event lifetime and the initialized-state wait path are directly visible.

## Design notes

- `EventLog.get_events()` scans the whole history to construct sequence bounds and scans it again to select even the last ten entries (`event_log.py:29-69`). The log is append-only with contiguous sequence numbers; indexing/slicing can make bounded reads proportional to the requested window without imposing retention caps.
- Metadata validation constructs and discards a Pydantic model, then uses original declarations for semantic parsing (`component_metadata.py:129-179`). Align accepted input types with those actually stored, either through strict validation or explicit normalized-field assignment. No finding here relies on an unverified coercion behavior.
- A signal runtime exception from `on_completed()` reaches the runtime signal handler after state has already become COMPLETED (`component_life_cycle.py:364-376`), where COMPLETED-to-ERRORED is invalid. Clarify which signal exceptions terminal hooks may raise, and isolate phase-specific handling so an unexpected signal still becomes a coherent fatal error.
- The start-error comments promise exception chaining while the actual raise uses `from None` (`component_life_cycle.py:133-143`). Existing tests explicitly require suppression; update the comments to describe that decision.

## Notes

- Static source review only; every assigned file was read. No source edits, tests, linting, runtime probes, imports, network requests, dependency changes, or commits. Only this findings file was written.
- Read outside the chunk to confirm behavior: listener/plugin lifecycle hooks and wrappers, generator lifecycle call references, listener/plugin/generator service lifecycle calls, and relevant existing component-test source. Findings remain about framework behavior; no shipped component or protected directory was read.
- Cross-referenced framework A-E reports, the services SUMMARY/TRIAGE/PLAN/Q2-PLAN and related listener/plugin findings, and both range reviews. The known C build-step cancellation and D `on_running` documentation findings are not counted again. Previously fixed state transitions and parked stop-event refusal behavior are distinguished from the remaining interleavings above.
- The manifest's `CLAUDE-SECURITY-20260819-074658` scan was not found by filename in the permitted project tree and was unavailable for duplicate checking.
- No additional verified injection, path traversal, remote-agent trust-boundary defect, or ownership restriction is reported. Signal messages/details and event data are explicit caller inputs; absent framework caps and automatic secret classification are not treated as defects. Existing parameter-redaction policy decisions remain with their prior service review.
