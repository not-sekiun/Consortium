# Updating Consortium

To update Consortium, pull any new changes from the GitHub repository and install the
updated dependencies.

=== "Local install"

    ```shell
    cd path/to/Consortium
    git pull
    uv sync --all-packages
    ```

=== "Docker install"

    ```shell
    cd path/to/Consortium
    git pull
    docker compose up -d --build
    ```

    Rebuilding installs the updated dependencies into a new image and recreates the
    server from it. Everything under `data/` is bind mounted from the host and is left
    untouched by the rebuild.

## Enabling Auto-updating for Consortium

!!! note
    Auto-updating applies to a local install (automatic or manual). It updates the server
    from its Git checkout, which a Docker install's image does not contain. Update a
    Docker install by rebuilding it, as shown above.

If you want the Consortium server to check for newer releases on startup and offer to
install them from the GitHub repository, you can enable the `auto_updater` plugin that is
bundled by default with the framework. Navigate to the plugin configuration file at
`consortium/extensions/plugins/auto_updater/manifest.json` and set the `enabled` field to
`true`.

```json hl_lines="3" title="manifest.json"
{
  "entry_point": "plugin:Plugin",
  "enabled": true,
  "type": "plugin"
}
```

When the server starts, the plugin checks `data/release.json` on the GitHub repository's
default branch against the local release version:

- If a newer release is found (and `git` and `uv` are on `PATH`), it prompts interactively
  in the server terminal before making any changes.
- Without an interactive terminal (for example, when running detached or with redirected
  streams), it logs a warning and declines the update automatically rather than updating
  unattended.
- When you accept the prompt, it pulls updates using fast-forward-only Git
  (`git pull --ff-only`, so checkouts with local commits are left untouched) and installs
  dependencies with `uv sync --all-packages --inexact`.
- Restart the server afterward to run the new release.

For more information about plugins and plugin development, refer to the
[Plugins](../framework-api/plugins/plugins-overview.md) section.
