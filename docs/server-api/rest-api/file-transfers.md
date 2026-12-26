# File Transfers

Assets, payloads, and artifacts in the server repositories can represent either a single
file or a directory on disk.

## Uploading assets

`POST /api/assets/upload` accepts `multipart/form-data`, has no `1 MiB` request-body size
cap, and allows chunked transfer encoding.

- **Single files (`is_directory=false`):** The uploaded file is stored directly. If `name`
  is omitted, the multipart part's filename is used.
- **Directories (`is_directory=true`):** Upload an archive in one of the supported formats:
  `.zip`, `.tar`, `.tar.gz`, `.tar.bz2`, or `.tar.xz`. The server unpacks the archive into
  a repository directory. If `directory_archive_file_format` is omitted, the server infers
  the format from the uploaded file's extension and returns `415` if it is missing or
  unsupported.

## Downloading assets, payloads, and artifacts

All three repository download endpoints share the same behavior:

- `GET /api/assets/download/{resource_id}`
- `GET /api/payloads/download/{resource_id}`
- `GET /api/artifacts/download/{resource_id}`

Key behaviors:

- **Files vs. directories:** Single-file resources are streamed as-is. Directory resources
  are packaged into a temporary `.zip` archive on the fly and returned with `.zip`
  appended to the download filename.
- **Filename sanitization:** The `Content-Disposition` filename is reduced to its final
  path component (using Windows path semantics so both `/` and `\` separators are
  stripped), falling back to `resource_id` if no safe basename remains.
- **Mid-stream errors:** If an error occurs after response headers are sent, the server
  closes the connection abruptly rather than appending a JSON error body. Clients should
  verify that the transfer completed cleanly (for example, by checking `Content-Length` or
  verifying archive integrity).
