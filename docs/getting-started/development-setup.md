# Development Setup

These steps add the tools for working on Consortium itself to a local install. Start with
the [install script](installation.md) or a [manual install](installation.md#manual-install),
and run the commands from the project root.

## Development tools

Install the development dependencies and the pre-commit hooks:

```shell
uv sync --all-packages --group dev
uv run pre-commit install
```

## Documentation

Install the documentation dependencies, then serve the docs at `http://localhost:8000`:

```shell
uv sync --all-packages --group dev --group docs
uv run zensical serve
```
