# Scripts Overview

The `scripts/` directory holds standalone developer utilities that support working on
Consortium. They are not part of the running server or client: each is a small,
self-contained program you invoke by hand from the repository root.

Python scripts in `scripts/` are run with `uv` so that the project environment and its
dependencies are available:

```shell
uv run python scripts/<script_name>.py
```

The directory currently contains one Python utility and two shell-based install scripts.
The install scripts perform the recommended
[automatic local install](../getting-started/installation.md#automatic-install-recommended) (installing
prerequisites including `uv`, cloning the repository if needed, syncing dependencies,
and optionally setting up PostgreSQL and an initial `admin` account), so they cannot be run
through `uv` and are shell scripts rather than Python ones.

## Available scripts

| Script                                                                               | Purpose                                                                                                                                                                                                                                                                                                    |
|--------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`install.ps1`](install-ps1.md)                                                      | Installs prerequisites for a local Consortium install on Windows with `winget` (either via `irm ... \| iex` or from a checkout): checks for Python 3.14+, Git, `uv`, Docker Desktop (optional via `-SkipDocker`), and PostgreSQL (opt-in via `-WithPostgres`), prompts before installing missing tools or cloning into `.\Consortium`, then offers to run `uv sync --all-packages` and create an initial `admin` account. |
| [`install.sh`](install-sh.md)                                                        | The same for Debian based Linux (`apt`) and macOS (Homebrew, installed first when missing), runnable via `curl ... \| bash` or directly from a checkout.                                                                                                                                                                                                                                                    |
| [`generate_distilled_mitre_attack_data.py`](generate-distilled-mitre-attack-data.md) | Downloads the MITRE ATT&CK dataset and distills it into a compact JSON file the server uses.                                                                                                                                                                                                               |

Each script is documented on its own page linked above.

Extension and repository management are handled through the `consortium extension`
and `consortium repo` CLI commands: see [CLI Usage](../cli-usage/cli-usage-overview.md).
