# B6: Composite option value conversion

Implemented on `fix/code-review-fixes/option-conversion`.

Dictionary keys and toggle choice identifiers keep their string role. Dictionary value
types still follow the existing schema, flag and explicit-annotation precedence. Only an
explicit non-string identifier annotation is rejected. Toggle flags select the leading
boolean without propagating into choice names; toggling every choice preserves the
declared names directly, including names ending in annotation-like suffixes.

Regression coverage includes integer dictionary defaults, value overrides, annotated
keys, boolean toggle flags, explicit selections, invalid identifiers and scalar/list
precedence.

Validation: all 387 client tests pass, including 31 new B6 cases. Ruff lint and formatting
checks pass. Offline pre-commit file checks pass. The client test runner used synthetic
release metadata, guarded protected paths and project-local temporary files.
