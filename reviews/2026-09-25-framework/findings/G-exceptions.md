# G-exceptions - Framework exception hierarchy

Reviewed at commit `0cf087c2ec6ec1c8d620e9c32a412d052c91aa1a` on 2026-09-28. Effort: medium. Static source review only.

Files: all 13 files under `consortium/framework/_core/framework_exceptions/`:

- `__init__.py`
- `base_framework_exception.py`
- `agent_capabilities_framework_exceptions.py`
- `agent_generators_framework_exceptions.py`
- `agent_messages_framework_exceptions.py`
- `agent_templates_framework_exceptions.py`
- `c2_types_framework_exceptions.py`
- `components_framework_exceptions.py`
- `event_hooks_framework_exceptions.py`
- `listener_templates_framework_exceptions.py`
- `listeners_framework_exceptions.py`
- `options_framework_exceptions.py`
- `plugins_framework_exceptions.py`

## Findings

No issues found at this chunk's high-signal, medium-effort threshold. Checked: exception inheritance, cooperative constructor arguments, component message-template substitution, error code/detail construction, incoming-agent rejection hierarchy, and fatal-error diagnostic payloads. No verified constructor failure or trust-boundary violation was established.

## Design notes

- Option exceptions inherit the generic base error code rather than defining distinct codes. Their inspected API-facing validation paths wrap them in domain-specific exceptions, so no concrete API misclassification was established; code consistency can be considered separately from defect remediation.
- Fatal-error detail contains exception type, message and phase, not the traceback object. Configuration errors include diagnostic paths, and template validation errors include the rejected option value. These are not independently reported as vulnerabilities under the peer-operator model and the existing parameter-redaction hold.

## Notes

- Read every assigned source file. No tests, lint, runtime probes, network access, dependency changes or source edits were performed. Forbidden directories were not read.
- Cross-referenced prior framework findings and relevant portions of the services summary, triage, PLAN and Q2-PLAN, plus the September 24/25 range reviews. Existing lifecycle/validation findings and held parameter-redaction work were not duplicated. The referenced `CLAUDE-SECURITY-20260819-074658` scan was not found among allowed repository files.
- Outside-chunk confirmation was limited to option default-error wrapping in `_base_option.py`, template/service/API option-error call sites, and `BaseAPIError.from_consortium_exception()` in `consortium/server/exceptions/api_exceptions/base_api_exception.py`.
- Incoming-agent rejection messages explicitly target server/operator diagnostics. Transport compliance cannot be verified here because shipped listener components are outside the permitted scope; no claim is made that these diagnostic messages are exposed to remote agents.
