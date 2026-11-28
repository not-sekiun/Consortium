# B6: Composite option value conversion

Finalized 2026-11-25 in `review/code-review-fixes`. Implementation provenance: `07ba5016`.
The [final review](SUMMARY.md) is authoritative for the preferred REST refactor, current
478-test validation, real local-server coverage and the explicitly deferred C4 finding.
The original branch validation below is historical and is not the final test count.

Dictionary keys and toggle choice identifiers keep their string role. Dictionary value
types still follow the existing schema, flag and explicit-annotation precedence. Only an
explicit non-string identifier annotation is rejected. Toggle flags select the leading
boolean without propagating into choice names; toggling every choice preserves the
declared names directly, including names ending in annotation-like suffixes.

Regression coverage includes integer dictionary defaults, value overrides, annotated
keys, boolean toggle flags, explicit selections, invalid identifiers and scalar/list
precedence.

Original branch validation (387-test stage): all 387 client tests pass, including 31 new B6 cases. Ruff lint and formatting
checks pass. Offline pre-commit file checks pass. The client test runner used synthetic
release metadata, guarded protected paths and project-local temporary files.
