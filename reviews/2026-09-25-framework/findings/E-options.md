# E-options - Option validation and coercion

Reviewed at commit 0cf087c2ec6ec1c8d620e9c32a412d052c91aa1a on 2026-09-28. Effort: high. Files:

- `consortium/framework/options/list_value_option.py`
- `consortium/framework/options/dictionary_value_option.py`
- `consortium/framework/options/single_value_option.py`
- `consortium/framework/options/_option_argument_validators.py`
- `consortium/framework/options/validating_functions.py`
- `consortium/framework/options/toggleable_choices_value_option.py`
- `consortium/framework/options/choice_value_option.py`
- `consortium/framework/options/_option_value_validators.py`
- `consortium/framework/options/_base_option.py`
- `consortium/framework/options/option_types.py`
- `consortium/framework/options/__init__.py`

## Findings

### [SEV: med] Choice and duplicate-free list validation hash values before checking their types
- **Status (2026-11-19, `166ea518`): implemented in `9bd8e4a4`.** Choice values and list elements are type-validated before membership/duplicate hashing. Regression cases were added to the choice/list option tests; they were not run during this status update. Evidence below is historical.
- **File:** `consortium/framework/options/choice_value_option.py:120`; `consortium/framework/options/list_value_option.py:261-277`; `consortium/framework/options/_option_value_validators.py:129-143`.
- **Category:** error-handling
- **What:** Choice validation immediately performs set membership, while list validation checks duplicates before validating element types. A list or dictionary at either hash site raises raw `TypeError` instead of the promised `OptionValueValidationError`.
- **Failure scenario:** A choice option with `available_values={"exe", "dll"}` receives `[]`, or `ListValueOption("hosts", allow_duplicates=False)` receives `[{}]`. Both fail in hashing before domain validation. These are ordinary JSON inputs; template factories only translate framework option-validation exceptions (`base_agent_template.py:249-257`, `base_listener_template.py:279-290`), so the raw exception escapes their normal invalid-parameter handling. The generator update request accepts arbitrary parameter values at `consortium/server/models/request_body_models.py:41-44` and its service likewise catches only the domain error around validation at `agent_generators_service.py:355-363`.
- **Fix:** Validate choice values as primitives before membership, and validate list element types before duplicate detection. Keep malformed input failures inside the option-validation exception contract.
- **Confidence:** high; the operation order, unhashable container inputs, and narrow caller catches are explicit. No runtime execution performed.

### [SEV: med] Dictionary options omit primitive-value validation when no value type is declared
- **Status (2026-11-19, `166ea518`): implemented in `39adff4f`.** An omitted value type now falls back to scalar validation, with dictionary-option regression cases. The two numeric-bound findings below remain open. Evidence below is historical.
- **File:** `consortium/framework/options/dictionary_value_option.py:204-244`, especially `:230-237`.
- **Category:** error-handling
- **What:** With the default `value_type=None`, no value-type validation runs at all. The documented contract permits heterogeneous primitive values, but the implementation also accepts lists, nested dictionaries, `None`, and arbitrary Python objects.
- **Failure scenario:** `DictionaryValueOption("settings").validate_value({"mode": {"nested": []}})` succeeds. A template using this option passes the nested structure on as valid configuration even though it promises scalar dictionary values. The generator/listener parameter models use recursive `JsonValue` (`base_agent_generator.py:361-364`, `base_listener.py:43-47`), so nested JSON remains acceptable there and reaches component code expecting primitives. Direct framework callers can also pass non-JSON objects without this validator rejecting them.
- **Fix:** Always check dictionary values against either the explicit value type or `(str, int, float, bool)`, matching the single-value and list option implementations, before running additional validators.
- **Confidence:** high; the missing fallback and the downstream recursive parameter types are visible in source.

### [SEV: low] NaN passes every explicitly configured numeric bound
- **File:** `consortium/framework/options/_option_value_validators.py:57-80`.
- **Category:** error-handling
- **What:** Numeric checks reject the inverse comparison rather than require the configured comparison to hold. Every ordering comparison with NaN is false, so a float NaN passes minimum and maximum constraints despite satisfying neither.
- **Failure scenario:** `SingleValueOption("ratio", value_type=float, greater_than=0, less_than=1).validate_value(float("nan"))` returns successfully; a float list option behaves identically. A component relying on this validator to establish a positive, bounded numeric parameter receives an unordered value instead. This finding concerns the public Python validation path; acceptance of nonstandard NaN JSON tokens at the HTTP boundary is not assumed.
- **Fix:** Require each configured relation to evaluate true, or reject NaN when numeric bounds are present. Also reject NaN bounds as invalid configuration. Preserve the existing unbounded behavior when callers do not request constraints.
- **Confidence:** high; this follows directly from float comparison semantics and the four guards. Separate from B's queue serialization finding: the failure here occurs before serialization and violates an explicit numeric constraint.

### [SEV: low] Equal endpoints with an exclusive bound produce an impossible but accepted configuration
- **File:** `consortium/framework/options/_option_argument_validators.py:85-110`.
- **Category:** error-handling
- **What:** The three range checks involving an exclusive endpoint reject only reversed endpoints, allowing equal endpoints. Such intervals contain no valid value, but option construction succeeds when no default is supplied.
- **Failure scenario:** `SingleValueOption("count", value_type=int, greater_than=5, less_than_or_equal_to=5)` constructs normally; every ordinary integer supplied later fails validation. The same problem affects `greater_than=5, less_than=5` and `greater_than_or_equal_to=5, less_than=5`, including list element constraints. A component can therefore load with a required option that no operator can satisfy instead of reporting the configuration error at declaration.
- **Fix:** Reject equality when either endpoint is exclusive; retain equality for two inclusive endpoints. Keep this check in configuration validation.
- **Confidence:** high; the strict `>` comparisons and the contradictory value checks are explicit.

## Design notes

- Constructor argument models are instantiated and discarded while the original attributes are retained (`_base_option.py:106-111`, `single_value_option.py:142-155`, `list_value_option.py:192-209`, and the choice/dictionary equivalents). Decide whether constructor inputs are strict or normalized, then either request strict validation or retain validated fields. The current shape cannot apply model coercions to stored configuration; exact acceptance of out-of-annotation inputs was not probed.
- Callback handling differs: single/list options wrap every `Exception` and drop structured detail, while dictionary options wrap only the public signal exception and preserve its detail. A shared adapter with an explicit exception contract would prevent inconsistent diagnostics. Signature validation currently counts parameters without checking whether the callable accepts a positional value; consider signature binding if this validation is retained.
- Single/list examples still call the removed `set_option_value` API. Update them to use `validate_value`, as the choice example already does. Required-value resolution belongs to template/capability consumers, not these validation objects.
- Mutable default aliasing is already counted in C and extended to listeners in D. No duplicate finding is added here. Regex matching behavior and URL scheme policy are not recast as security defects without a concrete consuming contract.

## Notes

- Static source review only; all eleven assigned files read. No source edits, tests, linting, runtime probes, network requests, installs, or commits. Only this findings file was written.
- Read outside the chunk to confirm findings: shared primitive aliases and option signal exception; template validation/default resolution; generator/listener parameter models; generator service validation; request/response model declarations and generator API setup; relevant option test source. No findings are reported against those files, and shipped components were not read.
- Cross-referenced framework B/C/D findings, relevant entries in the services SUMMARY/TRIAGE/PLAN/Q2-PLAN, and both range reviews. Existing per-instance binding, service caller-dictionary fixes, parameter-log decisions, and peer RBAC are not re-reported. The referenced `CLAUDE-SECURITY-20260819-074658` scan was not found among allowed repository files.
- No additional injection, path traversal, or established remote-agent trust-boundary defect was found. Optional limits remain boundary policy; absence of caps or ownership checks is not a finding.
