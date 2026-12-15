# Repository Web UI Plugin

A bundled Consortium plugin that serves a browser-based file manager for inspecting,
previewing, uploading, and downloading repository resources (**Assets**, **Artifacts**,
and **Payloads**).

## Access

The plugin is enabled by default (`"enabled": true` in `manifest.json`) and autostarts
with the server. Once the server is running, open:

```
http://<server-host>:<server-port>/repository/
```

Sign in with any Consortium user account. All actions honor that user's Consortium
role permissions (`READ_*`, `DOWNLOAD_*`, `UPLOAD_ASSETS`, `UPDATE_*`, `DELETE_*`, and
`USE_EVENTS_WEBSOCKET`).

## Features

- **Real File Viewer Experience**: Switch between Details List view and Icon Grid view
  (with live image thumbnails), search, sort, filter by file category, browse inside
  directory resources with breadcrumbs, and inspect rich metadata (UUID, size, MIME,
  magic-byte file signature, on-demand MD5 checksum, and Consortium attribution for
  uploading user, producing agent, or payload build parameters).
- **Drag-and-Drop Upload & Download**:
  - Drop single files, multiple files, archives (optionally extracted into directory
    assets), or entire OS folders anywhere on the page to upload into **Assets**.
  - Drag items to the bottom Action Dock to download or preview, download individual
    files inside directory resources, or multi-select resources for batch ZIP downloads.
- **In-Browser App Previews**:
  - Images (with zoom, fit, transparency checkerboard, and safe SVG rendering)
  - PDF documents (native browser viewer)
  - Audio and video players
  - Markdown renderer, interactive CSV/TSV spreadsheet table, collapsible JSON tree,
    and sandboxed HTML preview
  - Line-numbered syntax-highlighted code & text viewer with find-in-file
  - Safe archive explorer (`.zip`, `.tar`, `.tar.gz`, `.tar.bz2`, `.tar.xz`) with
    inline member inspection and per-entry download
  - Paginated Hex & ASCII viewer plus printable ASCII strings extractor and ELF/PE/Mach-O
    header detection for binaries
- **Live Updates**: Subscribes to Consortium's `/api/ws/events` stream (when permitted)
  so new artifacts, payloads, and assets appear automatically.
