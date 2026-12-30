"""Script cradle generators for staging the Consortium Python Eula agent."""

import shlex
from typing import Literal

CradleType = Literal["bash", "powershell", "batch", "python"]
StagingFormat = Literal["oneliner", "file"]
StageKind = Literal["python_script", "executable"]

_FILE_EXTENSIONS: dict[CradleType, str] = {
    "bash": ".sh",
    "powershell": ".ps1",
    "batch": ".bat",
    "python": ".py",
}


def build_stage_url(
    host: str,
    port: int,
    url_path_prefix: str,
    stage_identifier: str,
) -> str:
    """Build the HTTP URL used by a cradle to retrieve a hosted stage."""
    formatted_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    normalized_prefix = url_path_prefix.rstrip("/")
    normalized_identifier = stage_identifier.lstrip("/")
    return f"http://{formatted_host}:{port}{normalized_prefix}/{normalized_identifier}"


def get_cradle_extension(
    cradle: CradleType,
    staging_format: StagingFormat,
) -> str:
    """Return the output filename extension for the selected cradle and format."""
    if staging_format == "oneliner":
        return ".txt"
    return _FILE_EXTENSIONS[cradle]


def _ps_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _batch_file_escape(value: str) -> str:
    return value.replace("%", "%%")


def _render_python_cradle(
    stage_url: str,
    staging_format: StagingFormat,
) -> str:
    if staging_format == "oneliner":
        inner = (
            f"import urllib.request; "
            f"exec(urllib.request.urlopen({stage_url!r}).read(), "
            f"{{'__name__': '__main__'}})"
        )
        escaped = inner.replace("\\", "\\\\").replace('"', '\\"')
        return f'python -c "{escaped}"'

    return (
        "#!/usr/bin/env python3\n"
        "import urllib.request\n"
        "\n"
        "\n"
        "def main():\n"
        f"    with urllib.request.urlopen({stage_url!r}, timeout=30) as response:\n"
        "        source = response.read()\n"
        '    exec(compile(source, "<stage>", "exec"), {"__name__": "__main__"})\n'
        "\n"
        "\n"
        'if __name__ == "__main__":\n'
        "    main()\n"
    )


def _render_bash_cradle(
    stage_url: str,
    staging_format: StagingFormat,
    stage_kind: StageKind,
    is_windows_binary: bool,
) -> str:
    quoted_url = shlex.quote(stage_url)
    if stage_kind == "python_script":
        if staging_format == "oneliner":
            return f"curl -fsSL {quoted_url} | python3 -"
        return (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "\n"
            f"STAGE_URL={quoted_url}\n"
            'PYTHON_BIN="$(command -v python3 || command -v python || true)"\n'
            "\n"
            'if [ -z "$PYTHON_BIN" ]; then\n'
            '    echo "Error: python3 or python is required." >&2\n'
            "    exit 1\n"
            "fi\n"
            "\n"
            "if command -v curl >/dev/null 2>&1; then\n"
            '    curl -fsSL "$STAGE_URL" | "$PYTHON_BIN" -\n'
            "elif command -v wget >/dev/null 2>&1; then\n"
            '    wget -qO- "$STAGE_URL" | "$PYTHON_BIN" -\n'
            "else\n"
            '    echo "Error: curl or wget is required." >&2\n'
            "    exit 1\n"
            "fi\n"
        )

    suffix = ".exe" if is_windows_binary else ""
    if staging_format == "oneliner":
        if is_windows_binary:
            return (
                'd="$(mktemp -d)" && f="$d/agent.exe" && '
                f'curl -fsSL {quoted_url} -o "$f" && chmod +x "$f" && "$f"; '
                'rm -rf "$d"'
            )
        return (
            f'f="$(mktemp)" && curl -fsSL {quoted_url} -o "$f" && '
            'chmod +x "$f" && "$f"; rm -f "$f"'
        )

    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "\n"
        f"STAGE_URL={quoted_url}\n"
        'TMP_DIR="$(mktemp -d)"\n'
        f'STAGE_PATH="$TMP_DIR/agent{suffix}"\n'
        "trap 'rm -rf \"$TMP_DIR\"' EXIT\n"
        "\n"
        "if command -v curl >/dev/null 2>&1; then\n"
        '    curl -fsSL "$STAGE_URL" -o "$STAGE_PATH"\n'
        "elif command -v wget >/dev/null 2>&1; then\n"
        '    wget -qO "$STAGE_PATH" "$STAGE_URL"\n'
        "else\n"
        '    echo "Error: curl or wget is required." >&2\n'
        "    exit 1\n"
        "fi\n"
        "\n"
        'chmod +x "$STAGE_PATH"\n'
        '"$STAGE_PATH"\n'
    )


def _render_powershell_cradle(
    stage_url: str,
    staging_format: StagingFormat,
    stage_kind: StageKind,
    is_windows_binary: bool,
) -> str:
    ps_url = _ps_single_quote(value=stage_url)
    if stage_kind == "python_script":
        if staging_format == "oneliner":
            return (
                "powershell -NoProfile -ExecutionPolicy Bypass -Command "
                f'"(New-Object Net.WebClient).DownloadString({ps_url}) | python -"'
            )
        return (
            "$ErrorActionPreference = 'Stop'\n"
            f"$StageUrl = {ps_url}\n"
            "$WebClient = New-Object System.Net.WebClient\n"
            "$WebClient.Encoding = [System.Text.Encoding]::UTF8\n"
            "$Source = $WebClient.DownloadString($StageUrl)\n"
            "$Source | python -\n"
        )

    ext_expr = " + '.exe'" if is_windows_binary else ""
    if staging_format == "oneliner":
        # Avoid `$var` tokens so the command works identically in both cmd.exe and PowerShell.
        return (
            "powershell -NoProfile -ExecutionPolicy Bypass -Command "
            f'"Set-Variable f (Join-Path ([IO.Path]::GetTempPath()) '
            f"([IO.Path]::GetRandomFileName(){ext_expr})); "
            f"(New-Object Net.WebClient).DownloadFile({ps_url}, "
            "(Get-Variable f -ValueOnly)); "
            "try { & (Get-Variable f -ValueOnly) } finally { "
            'Remove-Item -Force -ErrorAction SilentlyContinue (Get-Variable f -ValueOnly) }"'
        )

    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$StageUrl = {ps_url}\n"
        "$StagePath = Join-Path ([System.IO.Path]::GetTempPath()) "
        f"([System.IO.Path]::GetRandomFileName(){ext_expr})\n"
        "\n"
        "try {\n"
        "    (New-Object System.Net.WebClient).DownloadFile($StageUrl, $StagePath)\n"
        "    if (-not $IsWindows -and $PSVersionTable.PSVersion.Major -ge 6) {\n"
        "        & chmod +x $StagePath\n"
        "    }\n"
        "    & $StagePath\n"
        "} finally {\n"
        "    Remove-Item -Force -ErrorAction SilentlyContinue $StagePath\n"
        "}\n"
    )


def _render_batch_cradle(
    stage_url: str,
    staging_format: StagingFormat,
    stage_kind: StageKind,
    is_windows_binary: bool,
) -> str:
    if stage_kind == "python_script":
        if staging_format == "oneliner":
            return f'curl -fsSL "{stage_url}" | python -'
        escaped_url = _batch_file_escape(value=stage_url)
        return (
            "@echo off\n"
            "setlocal\n"
            f'set "STAGE_URL={escaped_url}"\n'
            'curl -fsSL "%STAGE_URL%" | python -\n'
        )

    suffix = ".exe" if is_windows_binary else ""
    if staging_format == "oneliner":
        return (
            f'cmd /v:on /c "set "f=%TEMP%\\stage_!RANDOM!{suffix}" && '
            f'curl -fsSL "{stage_url}" -o "!f!" && "!f!" & del /f /q "!f!""'
        )

    escaped_url = _batch_file_escape(value=stage_url)
    return (
        "@echo off\n"
        "setlocal\n"
        f'set "STAGE_URL={escaped_url}"\n'
        f'set "STAGE_PATH=%TEMP%\\stage_%RANDOM%_%RANDOM%{suffix}"\n'
        'curl -fsSL "%STAGE_URL%" -o "%STAGE_PATH%"\n'
        "if errorlevel 1 exit /b %errorlevel%\n"
        '"%STAGE_PATH%"\n'
        'set "EXIT_CODE=%ERRORLEVEL%"\n'
        'del /f /q "%STAGE_PATH%" >nul 2>&1\n'
        "exit /b %EXIT_CODE%\n"
    )


def render_cradle(
    cradle: CradleType,
    staging_format: StagingFormat,
    stage_url: str,
    stage_kind: StageKind,
    is_windows_binary: bool = False,
) -> str:
    """Render a download-and-execute script cradle for the requested shell and mode."""
    if cradle == "python":
        if stage_kind != "python_script":
            raise ValueError(
                "The 'python' staging cradle only supports staged Python scripts."
            )
        return _render_python_cradle(
            stage_url=stage_url,
            staging_format=staging_format,
        )
    if cradle == "bash":
        return _render_bash_cradle(
            stage_url=stage_url,
            staging_format=staging_format,
            stage_kind=stage_kind,
            is_windows_binary=is_windows_binary,
        )
    if cradle == "powershell":
        return _render_powershell_cradle(
            stage_url=stage_url,
            staging_format=staging_format,
            stage_kind=stage_kind,
            is_windows_binary=is_windows_binary,
        )
    if cradle == "batch":
        return _render_batch_cradle(
            stage_url=stage_url,
            staging_format=staging_format,
            stage_kind=stage_kind,
            is_windows_binary=is_windows_binary,
        )
    raise ValueError(f"Unsupported staging cradle: {cradle!r}")
