# A-utils - Framework utilities

Reviewed at commit `0cf087c2ec6ec1c8d620e9c32a412d052c91aa1a` on 2026-09-28. Effort: high.

Files: `consortium/framework/utils/random_utils.py`, `container_utils.py`,
`network_utils.py`, `shell_utils.py`, `path_utils.py`, `collection_utils.py`,
`string_utils.py`, `__init__.py` (all under the same utils directory), and
`consortium/framework/framework_types.py`.

## Findings

### [SEV: med] Cancelled subprocess calls leave their child running without an accessible handle
- **File:** `consortium/framework/utils/shell_utils.py:39-49,65-86`; `consortium/framework/utils/container_utils.py:125,184-199`
- **Category:** error-handling
- **What:** Neither execution mode has process cleanup around its awaits or yields. Cancelling buffered execution, explicitly closing a suspended streaming generator, or raising while reading its output exits the wrapper without terminating/reaping the child; the process handle is only a local variable, so callers cannot recover it.
- **Failure scenario:** A component awaits `build_container_image()` and its task is cancelled while `docker build` is running. Cancellation unwinds `run_command()` but the Docker CLI continues running. Similarly, explicitly closing `run_and_stream_command()` after a yielded line leaves a long-running compiler alive, potentially blocked on an undrained output pipe. Container-artifact builds attempt container removal, but that does not clean up the local CLI process and its pipes.
- **Fix:** Give subprocess lifetime an explicit cleanup path and await child termination on abnormal exit. If callers need detached execution, make that an explicit option or expose a managed process handle. Docker engine-side build cancellation may require additional handling beyond terminating the CLI.
- **Confidence:** high for the missing child-lifetime handling; whether a particular Docker engine continues its build after CLI termination depends on that runtime and was not tested.

### [SEV: med] Failed container builds can delete another build's named output
- **File:** `consortium/framework/utils/container_utils.py:169-175,183-194`; `consortium/framework/utils/path_utils.py:40-52`
- **Category:** error-handling
- **What:** The exception path removes the selected output even if this invocation never started copying. `unique_path()` checks availability but does not reserve the result, so concurrent calls using the same explicit `output_name` can select the same destination. The defect is failure cleanup deleting another invocation's file, not the caller's choice to share a name by itself.
- **Failure scenario:** Two builds request `output_name="agent.bin"` in the same directory while that file is absent. Both select `agent.bin`, then await separate container runs. The first succeeds and copies its artifact; the second's container command fails before its copy starts. The second build's `unlink()` deletes the first build's successful artifact. Sequential calls are suffixed by `unique_path()` and avoid this case; default UUID names also avoid ordinary collisions.
- **Fix:** Copy each build into a privately reserved staging location and publish to a destination reserved atomically, or use an atomic filename reservation protocol. Cleanup must only remove output owned by that invocation. The default UUID-based name already avoids ordinary collisions; preserve that behavior.
- **Confidence:** high; the interleaving follows directly from selection before the first await. No runtime reproduction was performed.

### [SEV: low] Subprocess output has a hard-coded UTF-8 decoding contract
- **File:** `consortium/framework/utils/shell_utils.py:49,79-83`
- **Category:** crash
- **What:** Both modes call `bytes.decode()` with strict UTF-8 and expose no text-decoding option. Valid output from programs using a Windows code page, or commands producing arbitrary bytes, therefore raises `UnicodeDecodeError` instead of yielding/returning their result.
- **Failure scenario:** A successful native build tool emits a non-UTF-8 diagnostic byte such as `0xe9`. Buffered execution raises after the command succeeds; streaming execution raises immediately and also hits the child-lifetime issue above. The caller loses the normal exit-status/output result.
- **Fix:** Expose explicit `encoding` and `errors` options, or a bytes-returning mode, and document the default. These options must be consumed by this wrapper rather than forwarded as text-mode arguments to asyncio's subprocess API.
- **Confidence:** high from the unconditional decoding; affected component implementations were not inspected.

### [SEV: low] Best-effort artifact cleanup can replace the original build error
- **File:** `consortium/framework/utils/container_utils.py:191-199`
- **Category:** error-handling
- **What:** Neither the partial-output `unlink()` nor the awaited `docker rm` call is protected against exceptions. A nonzero removal exit code is ignored as intended, but spawn, decode, or filesystem exceptions replace the build failure or cancellation already being propagated, contradicting the cleanup comment.
- **Failure scenario:** A copy fails and the partially written destination remains locked on Windows, causing `unlink()` to raise `PermissionError`; the caller receives that exception instead of the `ContainerBuildError` carrying the actual build/copy diagnostics. A failure spawning the final cleanup command can similarly turn a successfully copied artifact into a failed call.
- **Fix:** Keep secondary cleanup errors separate from the primary exception/result and report them without masking it. Preserve cancellation while completing the chosen cleanup protocol.
- **Confidence:** high.

### [SEV: low] Linux interface discovery mistakes address flags for interface names
- **File:** `consortium/framework/utils/network_utils.py:124-130`
- **Category:** error-handling
- **What:** The parser assumes token 6 of every `inet` line is the interface name, but normal `ip addr` output places optional address flags there. The returned interface/address association is wrong on common dynamic-address configurations.
- **Failure scenario:** For `inet 192.0.2.2/24 brd 192.0.2.255 scope global dynamic eth0`, the helper returns `("dynamic", "192.0.2.2")` rather than `("eth0", "192.0.2.2")`. Additional flags cause the same positional error.
- **Fix:** Associate addresses with the preceding interface header or consume a structured interface listing instead of a fixed token position.
- **Confidence:** high; checked statically against the parser's token positions, without running system/network commands.

## Design notes
- Streaming uses `readline()`, so asyncio's reader limit also becomes a maximum line size. A sufficiently long newline-free line raises rather than streaming. The existing `**kwargs` can pass `limit`; document that contract or provide a chunk-streaming mechanism. Do not add a mandatory framework output quota.
- `stream()` documents removing newline characters, but `rstrip()` also removes trailing spaces and tabs. Narrow it to newline stripping or document the loss if whitespace preservation matters.
- `unique_path()` and `ensure_within_root()` are point-in-time checks, not atomic reservations or protection against a concurrent symlink swap. Their current mechanisms are useful; document the distinction at callers that need stronger guarantees.
- `_run_or_raise()` includes the complete Docker command and command output in error text/detail, including `--env KEY=value`. This is an additional secret-bearing surface to consider with the existing, explicitly held build/listener parameter-redaction decision, not a new claim that peer operators need ownership restrictions.
- The `JSON` alias omits `None` despite its claim to cover any JSON value. This is a typing/documentation mismatch, not a runtime validation boundary. `random_hex(-1)` also returns an empty string, unlike the negative-length rejection in `random_string`; aligning/documenting length contracts is minor cleanup.

## Notes
- Static review only. No tests, lint, imports, runtime reproductions, network calls, package installs, or source changes.
- Read all nine chunk files. Checked secure token helpers use `secrets`; insecure randomness is confined to helpers documented as such and display names. Shell calls use argument vectors; no shell-string injection was established. Collection/string helpers match their documented iteration/replacement semantics.
- Searched allowed framework/server/test paths for callers of subprocess, container, and path helpers. Read `consortium/server/utils.py:527-548` only to confirm a `run_command()` caller. No component implementations or protected directories were read; no remote-agent reachability claim is made for these utility findings.
- Cross-referenced the prior services summary/triage/plans and the September 24/25 range-review findings. No duplicate of the five findings was found. Existing fixed template binding, loader containment, repository atomic writes/locking, and log redaction were not reopened.
- The manifest's `CLAUDE-SECURITY-20260819-074658` scan could not be located by filename in the permitted project tree, so its contents were unavailable for duplicate checking.
