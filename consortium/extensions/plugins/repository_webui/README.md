# Repository Web UI Plugin

Serves a browser-based file manager for inspecting, previewing, uploading, and downloading
Consortium repository resources (Assets, Artifacts, and Payloads).

| Property           | Value |
|--------------------|-------|
| Label              | `consortium.plugins.repository_webui` |
| Extension path     | `plugins/repository_webui` |
| Enabled by default | Yes |
| Autostart          | Yes |
| HTTP mounts        | `/repository` (public static UI), `/repository/api` (Bearer authentication required) |

## Access and authentication

The plugin is enabled by default and autostarts with the server. Once the server is
running, open:

```text
http://<server-host>:<server-port>/repository/
```

(Use `https://` when server TLS is enabled.)

Sign in with any Consortium user account. All operations honor the signed-in user's RBAC
permissions (`READ_*`, `DOWNLOAD_*`, `UPLOAD_ASSETS`, `UPDATE_*`, `DELETE_*`, and
`USE_EVENTS_WEBSOCKET`).

## Features

- **Browsing and metadata:** Switch between Details List and Icon Grid views (with image
  thumbnails), search, sort, filter by file category, navigate inside directory resources
  with breadcrumbs, and view metadata (UUID, size, MIME type, magic-byte signature,
  on-demand MD5 checksum, and attribution such as uploading user, producing agent, or
  payload build parameters).
- **Uploads and downloads:**
  - Drag and drop single files, multiple files, archives (optionally unpacked into
    directory assets), or local folders to upload into **Assets**.
  - Download whole resources, individual files inside directory resources, or multi-select
    resources for batch ZIP downloads.
- **In-browser previews:**
  - Images (zoom, fit, transparency grid, and sandboxed SVG rendering)
  - PDF documents (native browser viewer), audio, and video
  - Markdown, CSV/TSV table view, collapsible JSON tree, and sandboxed HTML preview
  - Syntax-highlighted text and source code viewer with line numbers and search
  - Archive inspector (`.zip`, `.tar`, `.tar.gz`, `.tar.bz2`, `.tar.xz`) with member
    previews and single-entry download
  - Paginated hex/ASCII viewer, printable ASCII string extraction, and ELF/PE/Mach-O header
    inspection for binaries
- **Live updates:** Subscribes to `/api/ws/events` when the user holds
  `USE_EVENTS_WEBSOCKET` so new assets, artifacts, and payloads appear automatically.

## Enabling and disabling

To disable or re-enable the plugin (takes effect on next server restart because it mounts
HTTP routes):

```shell
uv run consortium.py extension disable plugins/repository_webui
uv run consortium.py extension enable plugins/repository_webui
```
