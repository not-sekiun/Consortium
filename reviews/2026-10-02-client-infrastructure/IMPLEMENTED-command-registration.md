# Command registration: A4 and B3

Implemented on `fix/code-review-fixes/command-registration`, based on C3 commit
`f46636dd`. C4 is outside this change.

`BaseCommand` no longer constructs temporary command instances during class definition.
Its summary comes from the initialized instance's description and parser. Commands can
therefore require constructor dependencies and configure their parser from those values.

`register_command()` and `unregister_command()` keep interpreter dispatch, `CommandInfo`
records and completion data together. Their optional `refresh=False` argument supports
batch registration before a completer exists or before publishing a group of commands.

Capability collisions preserve existing interpreter commands. The incoming capability
receives a unique local name, reserving the declared names of the other capabilities.
Its parser, help examples, help metadata, completion and execution context use that local
name; tasking the server still uses the original capability identifier. No shared command
instance or parser is renamed. Re-registering capabilities removes the preceding local
capability registrations before deriving the names again, preventing suffix drift and
stale commands across interpreter re-entry.

Validation: all 361 client tests pass, including five new regression cases covering
constructor dependencies, metadata/dispatch/completion registration and removal, collisions,
extended help, original remote identifiers, subsequent interpreters and repeated entry.
Ruff lint and formatting pass for the changed source and tests. Tests use the guarded
runner with synthetic release metadata and project-local temporary files. Local offline
pre-commit checks cover file hygiene, size, structured-file validation and Ruff without
fetching hook repositories. No live server was used.
