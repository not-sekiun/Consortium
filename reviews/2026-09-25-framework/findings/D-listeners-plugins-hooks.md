# D-listeners-plugins-hooks - Listener transports, listener templates/types, plugin base, event hooks

Reviewed at commit 0cf087c2ec6ec1c8d620e9c32a412d052c91aa1a on 2026-09-28. Effort: high. Files:

- `consortium/framework/listeners/base_listener.py`
- `consortium/framework/listeners/base_listener_template.py`
- `consortium/framework/listeners/base_listener_type.py`
- `consortium/framework/listeners/__init__.py`
- `consortium/framework/plugins/base_plugin.py`
- `consortium/framework/plugins/__init__.py`
- `consortium/framework/event_hooks/base_event_hook.py`
- `consortium/framework/event_hooks/event_type.py`
- `consortium/framework/event_hooks/_event.py`
- `consortium/framework/event_hooks/__init__.py`

## Findings

### [SEV: med] Listener and plugin hook contracts incorrectly promise repeated on_running calls
- **Status (2026-11-19, `166ea518`): implemented in `7db786e5`.** Both public hook docstrings now describe a single invocation that owns the main loop. Evidence below describes the original revision.
- **File:** `consortium/framework/listeners/base_listener.py:220-222`; `consortium/framework/plugins/base_plugin.py:145-147`. Confirmation: `consortium/framework/_core/components/component_life_cycle.py:350-365,159-164,209-214`.
- **Category:** error-handling
- **What:** Both public hook docstrings say `on_running` is called on each iteration of the main loop. The lifecycle awaits this hook exactly once and treats a normal return as completion. An implementation following that contract stops after its first unit of work.
- **Failure scenario:** A plugin implements `on_running` as one awaited poll, expecting the framework to invoke it again. Its first poll returns, the plugin becomes COMPLETED, and subsequent work is never polled. A listener that starts a separate accept task in `on_started` and performs one housekeeping pass in `on_running` likewise reports completion while that task remains active unless its `on_completed` explicitly cleans up; lifecycle stop/cancel reject the completed state.
- **Fix:** Document `on_running` as the single invocation that owns the run's main loop. Explain that normal return completes the component, and that long-lived implementations must remain inside that hook until work ends or shutdown is requested. Document cleanup on completion separately from stop/cancel cleanup.
- **Confidence:** high; the public contract and one-shot call/completion transition are explicit in source. The consequence depends on a component following the incorrect contract, not on an established defect in a shipped listener.

### [SEV: med] Documented direct listener construction produces an unserializable instance
- **Status (2026-11-19, `166ea518`): documentation clarified; runtime decision remains Q4.** `c864efe4` records the unbound direct-construction limitation, including the source docstring. Factory-created listeners remain the bound path. No new direct-construction binding or rejection mechanism was added; see `../TRIAGE.md`.
- **File:** `consortium/framework/listeners/base_listener.py:86,108-110,200-204,348-365,378-381`; `consortium/framework/listeners/base_listener_template.py:302-310`.
- **Category:** crash
- **What:** The constructor explicitly permits direct construction, but only the template factory sets `creating_listener_template`. `listener_type`, `to_json`, and `to_json_reference` unconditionally dereference it, so a directly constructed listener fails with `AttributeError` despite passing constructor validation.
- **Failure scenario:** A component constructs `MyListener(name="manual", endpoint="http://127.0.0.1:8080")`, then passes it to `ListenersService.add_listener`, whose documented purpose is accepting an already-instantiated listener. The event payload calls `listener.to_json()` at `consortium/server/services/listeners_service.py:174-178` and fails before registration. Calling either serialization method directly has the same outcome.
- **Fix:** Make the construction contract consistent: either provide an explicit way to bind a template for direct construction, or document that template binding is required before type access, serialization, and registration and raise a clear domain error for an unbound instance. Preserve the existing per-instance factory binding.
- **Confidence:** high; the attribute has no default, the constructor never assigns it, and all listed consumers dereference it. Normal template-created listeners are correctly bound and are not affected.

## Design notes

- The option-inheritance defect already counted in B also occurs at `base_listener_template.py:114-149`: a concrete parent replaces its options set with a dictionary, which a descendant feeds back into set-based validation and option iteration. Include this site in the existing B repair rather than count it again.
- The mutable-default aliasing already counted in C also occurs at `base_listener_template.py:263-265,302-306` and `base_listener.py:164`. Distinct listeners receive the same default list/dictionary objects. Include listener creation in that repair. The factory also fills the caller's dictionary in place; decide and document whether resolved parameters should be owned by the new instance.
- `event_type.py:95-97` marks the two runtime-error event types as TODO, although its public docstring describes them as normal events. No emitter for either identifier was found in the allowed framework/server trees; default listener/plugin error hooks only log. Mark these subscriptions as unimplemented until the corresponding event integration exists.
- `Event` retains and returns `data` by reference. Document that handlers share the event and should coordinate mutations or treat it as read-only. This is trusted in-process extension behavior, not an established remote security defect. Ordinary asyncio handlers do not interleave inside synchronous JSON encoding, so the prior draft's mid-serialization dictionary-mutation claim is not supported.
- `unsubscribe_from_event_type` deliberately swallows absent-registration errors, while subscribe validates enum values. An explicit validation contract would make mistakes easier to diagnose. Clarify that unsubscription affects future dispatch snapshots and cannot retract an already dispatched callback.

## Notes

- Static source review only; all ten listed files read. No source edits, tests, linting, runtime probes, network requests, dependency changes, or commits. This file replaces the interrupted draft wholesale.
- Read outside the chunk to confirm D behavior: relevant lifecycle start/stop/cancel/runtime-loop code, metadata normalization, listener creation/add/remove call sites, event dispatch and subscription code, and event-hook registry load/unload procedures. The latter registry's teardown ordering is service-owned and is not recast as an in-scope framework finding or inferred duplicate-subscription exploit.
- Cross-referenced framework B/C findings, relevant services SUMMARY/PLAN/TRIAGE/Q2-PLAN entries, and both range reviews. Per-instance template binding is already fixed; listener parameter logging/redaction is explicitly on hold; compatibility-index rebuilding and reload ordering belong to the existing service plan. None is counted again. The referenced `CLAUDE-SECURITY-20260819-074658` scan was not found among allowed repository files.
- The former draft's high-severity trust-boundary documentation finding is withdrawn: the absence of a base-class authentication primitive or transport cap does not demonstrate a defect in a concrete listener. Concrete transports are in excluded component code and were not read. Peer RBAC, boundary-owned policy, and unbounded framework defaults are intentional.
- Event-hook declaration freezing and the service-backed live subscription view are coherent. Package exports introduce no execution logic. No additional injection, path traversal, or verified remote-input parsing vulnerability was found in this chunk.
