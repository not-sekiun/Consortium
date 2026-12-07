# Scripts Overview

The `scripts/` directory holds standalone developer utilities that support working on
Consortium. They are not part of the running server or client: each is a small,
self-contained program you invoke by hand from the repository root.

Most are Python programs, run with `uv` so that the project environment and its
dependencies are available:

```
uv run python scripts/<script_name>.py
```

The two install scripts are the exception. They exist to put the prerequisites for a
manual install in place, uv among them, so they cannot be run through uv and are shell
scripts rather than Python ones.

## Available scripts

| Script                                                                               | Purpose                                                                                                                                                                                                                                                                                                    |
|--------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`install.ps1`](install-ps1.md)                                                      | Installs the prerequisites for a manual install on Windows with winget: checks for Python 3.14+, Git, uv, PostgreSQL (and whether its service is running), and Docker Desktop (and whether the Docker engine is running), reports what is found and missing, asks before installing the missing ones, then offers to set up the default database, run `uv sync --all-packages`, and create an initial `admin` account. |
| [`install.sh`](install-sh.md)                                                        | The same for Debian based Linux (`apt`) and macOS (Homebrew, installed first when missing).                                                                                                                                                                                                                |
| [`generate_distilled_mitre_attack_data.py`](generate-distilled-mitre-attack-data.md) | Downloads the MITRE ATT&CK dataset and distills it into a compact JSON file the server uses.                                                                                                                                                                                                               |

Each script is documented on its own page linked above.

Component and repository management used to live here as `manage_components.py` and
`manage_repository.py`. They are now the `consortium component` and `consortium repo`
commands: see [CLI Usage](../cli-usage/cli-usage-overview.md).
