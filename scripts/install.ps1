#Requires -Version 5.1

<#
.SYNOPSIS
    Installs the prerequisites for a local Consortium install on Windows using winget.

.DESCRIPTION
    Checks for Python 3.15 or newer, Git, uv, and (unless -SkipDocker is passed) Docker
    Desktop and whether the Docker engine is running. Local installs use the shipped
    SQLite database (data\server\consortium.db) by default; pass -WithPostgres to also
    install and configure a local PostgreSQL database.

    Can be run directly from a Consortium checkout or piped from PowerShell
    (irm https://not-sekiun.github.io/Consortium/install.ps1 | iex). When run outside a
    Consortium checkout, asks for permission before cloning the repository into
    .\Consortium (or -InstallDir). Once prerequisites and the repository are in place,
    offers to run 'uv sync --all-packages' and create an ADMIN account 'admin' with its
    credentials saved in data\client\client_config.yaml.

.PARAMETER Yes
    Answer yes to every prompt. Intended for unattended runs.

.PARAMETER CheckOnly
    Only report what is found and what is missing, then exit without installing anything.

.PARAMETER WithPostgres
    Also install PostgreSQL, create the 'consortium' role/database, and configure
    data\server\server_config.yaml to use it.

.PARAMETER SkipDocker
    Skip checking and installing Docker Desktop (only needed for agent generators that
    compile payloads in containers).

.PARAMETER SkipSync
    Do not offer to run 'uv sync --all-packages' after the prerequisites are installed.

.PARAMETER InstallDir
    Directory to clone Consortium into when run outside a checkout (default: .\Consortium).

.PARAMETER Help
    Print available flags and usage examples, then exit.

.EXAMPLE
    irm https://not-sekiun.github.io/Consortium/install.ps1 | iex

.EXAMPLE
    & ([scriptblock]::Create((irm https://not-sekiun.github.io/Consortium/install.ps1))) -WithPostgres

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Help
#>

[CmdletBinding()]
param(
    [switch]$Yes,
    [switch]$CheckOnly,
    [switch]$WithPostgres,
    [switch]$SkipDocker,
    [switch]$SkipSync,
    [string]$InstallDir = '',
    [Alias('h')]
    [switch]$Help
)

$script:InvokedAsFile = ($MyInvocation.MyCommand.CommandType -eq 'ExternalScript')

function Invoke-ConsortiumInstall {
    Set-StrictMode -Version Latest
    $ErrorActionPreference = 'Stop'

    # winget writes progress and warnings to stderr, which powershell 7.4+ turns into
    # terminating errors when native command errors honour $ErrorActionPreference. Exit codes
    # are checked explicitly instead, so opt out of that behaviour where it exists
    $PSNativeCommandUseErrorActionPreference = $false

    # minimum python the framework supports, kept in step with
    # docs/getting-started/installation.md
    $script:MinPythonMajor = 3
    $script:MinPythonMinor = 15
    $script:DefaultRepoUrl = 'https://github.com/not-sekiun/Consortium.git'
    $script:PostgresDatabaseUrl = 'postgresql+asyncpg://consortium:consortium@127.0.0.1:5432/consortium'

    $script:RepoUrl = if ($env:CONSORTIUM_REPO_URL) { $env:CONSORTIUM_REPO_URL } else { $script:DefaultRepoUrl }
    $script:RepoBranch = if ($env:CONSORTIUM_BRANCH) { $env:CONSORTIUM_BRANCH } else { '' }
    $script:RepoRoot = ''
    $script:NeedsClone = $false
    $script:SyncDone = $false

    # set on first use by Test-StorePythonInstalled
    $script:StorePythonInstalled = $null

    function Write-Usage {
        $text = @'
Usage:
  irm https://not-sekiun.github.io/Consortium/install.ps1 | iex
  & ([scriptblock]::Create((irm https://not-sekiun.github.io/Consortium/install.ps1))) [options]
  powershell -ExecutionPolicy Bypass -File scripts\install.ps1 [options]

Installs the prerequisites for a local Consortium install on Windows using winget.
When run outside a Consortium checkout, prompts to clone the repository into
.\Consortium (or -InstallDir).

Local installs use the shipped SQLite database (data\server\consortium.db) by default.
Pass -WithPostgres to install and configure a local PostgreSQL database instead.

Options:
  -Yes               Answer yes to every prompt (unattended run).
  -CheckOnly         Only report what is found and missing, then exit.
  -WithPostgres      Also install PostgreSQL, create the 'consortium' role/database,
                     and configure data\server\server_config.yaml to use it.
  -SkipDocker        Skip checking and installing Docker Desktop (only needed for
                     agent generators that compile payloads in containers).
  -SkipSync          Do not offer to run 'uv sync --all-packages' afterwards.
  -InstallDir <path> Directory to clone Consortium into when run outside a checkout
                     (default: .\Consortium).
  -Help, -h          Show this help and exit.

Environment overrides:
  $env:CONSORTIUM_REPO_URL = '...'    Override the Git clone URL
  $env:CONSORTIUM_BRANCH = '...'      Clone a specific Git branch or tag
'@
        Write-Host $text
    }

    if ($Help) {
        Write-Usage
        return 0
    }

    # ---------------------------------------------------------------------------
    # repository location helpers
    # ---------------------------------------------------------------------------

    function Test-ConsortiumRepo {
        param([string]$Path)
        if (-not $Path) { return $false }
        return (
            (Test-Path -LiteralPath (Join-Path $Path 'consortium.py') -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $Path 'pyproject.toml') -PathType Leaf)
        )
    }

    function Resolve-TargetPath {
        param([string]$Path)
        if ([System.IO.Path]::IsPathRooted($Path)) {
            return [System.IO.Path]::GetFullPath($Path)
        }
        return [System.IO.Path]::GetFullPath((Join-Path (Get-Location).ProviderPath $Path))
    }

    function Resolve-RepoRoot {
        if ($InstallDir) {
            $script:RepoRoot = Resolve-TargetPath -Path $InstallDir
            $script:NeedsClone = -not (Test-ConsortiumRepo -Path $script:RepoRoot)
            return
        }

        # 1. Running as a file inside an existing checkout (e.g. scripts\install.ps1)
        if ($PSScriptRoot) {
            $candidate = Split-Path -Parent $PSScriptRoot
            if (Test-ConsortiumRepo -Path $candidate) {
                $script:RepoRoot = $candidate
                $script:NeedsClone = $false
                return
            }
        }

        $cwd = (Get-Location).ProviderPath

        # 2. Current working directory is already a checkout
        if (Test-ConsortiumRepo -Path $cwd) {
            $script:RepoRoot = $cwd
            $script:NeedsClone = $false
            return
        }

        # 3. .\Consortium already exists as a checkout
        $defaultDir = Join-Path $cwd 'Consortium'
        if (Test-ConsortiumRepo -Path $defaultDir) {
            $script:RepoRoot = $defaultDir
            $script:NeedsClone = $false
            return
        }

        # 4. Outside a checkout: default to cloning into .\Consortium (with confirmation)
        $script:RepoRoot = $defaultDir
        $script:NeedsClone = $true
    }

    # ---------------------------------------------------------------------------
    # output helpers
    # ---------------------------------------------------------------------------

    function Write-Heading {
        param([string]$Text)

        Write-Host ''
        Write-Host $Text -ForegroundColor Cyan
        Write-Host ('-' * $Text.Length) -ForegroundColor DarkGray
    }

    function Write-Ok {
        param([string]$Text)
        Write-Host "  [ ok ] $Text" -ForegroundColor Green
    }

    function Write-Miss {
        param([string]$Text)
        Write-Host "  [miss] $Text" -ForegroundColor Yellow
    }

    function Write-Fail {
        param([string]$Text)
        Write-Host "  [fail] $Text" -ForegroundColor Red
    }

    function Write-Note {
        param([string]$Text)
        Write-Host "  $Text" -ForegroundColor DarkGray
    }

    function Confirm-Action {
        param([string]$Question)

        if ($Yes) {
            Write-Host "$Question [Y/n] y (assumed)"
            return $true
        }
        while ($true) {
            # Read-Host returns $null when no input is left and '' when enter is pressed. It
            # throws under -NonInteractive
            try {
                $answer = Read-Host "$Question [Y/n]"
            } catch {
                $answer = $null
            }
            if ($null -eq $answer) {
                Write-Host "$Question [Y/n] n (not interactive, re-run with -Yes to proceed)"
                return $false
            }
            if ([string]::IsNullOrWhiteSpace($answer)) { return $true }
            switch ($answer.Trim().ToLowerInvariant()) {
                'y' { return $true }
                'yes' { return $true }
                'n' { return $false }
                'no' { return $false }
                default { Write-Host "Please answer 'y' or 'n'." }
            }
        }
    }

    function Invoke-Native {
        param(
            [string]$File,
            [string[]]$Arguments = @()
        )

        Write-Host "  > $File $($Arguments -join ' ')" -ForegroundColor DarkGray
        # shown rather than returned, so that the exit code is the only thing returned
        & $File @Arguments | Out-Host
        return $LASTEXITCODE
    }

    # runs a command only for its exit code. Windows PowerShell turns redirected native
    # stderr into terminating errors under 'Stop'
    function Test-NativeSuccess {
        param(
            [string]$File,
            [string[]]$Arguments
        )

        $ErrorActionPreference = 'Continue'
        & $File @Arguments > $null 2>&1
        return ($LASTEXITCODE -eq 0)
    }

    # ---------------------------------------------------------------------------
    # detection helpers
    # ---------------------------------------------------------------------------

    function Test-StorePythonInstalled {
        # cached because the appx lookup is slow and is consulted for every python candidate
        if ($null -ne $script:StorePythonInstalled) { return $script:StorePythonInstalled }

        $script:StorePythonInstalled = $false
        try {
            $package = Get-AppxPackage -Name 'PythonSoftwareFoundation.Python*' -ErrorAction Stop -WarningAction SilentlyContinue
            $script:StorePythonInstalled = [bool]$package
        } catch {
            # without a usable appx lookup the alias cannot be told apart from a stub, so
            # leave it as not installed and let the py launcher or a winget install answer for
            # python instead
            $script:StorePythonInstalled = $false
        }
        return $script:StorePythonInstalled
    }

    function Get-UsableCommand {
        param([string]$Name)

        $command = Get-Command $Name -CommandType Application, ExternalScript -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if (-not $command) { return $null }

        # python.exe and python3.exe under WindowsApps are app execution aliases which, when
        # the store python is not installed, open the microsoft store instead of reporting a
        # version. every other alias there (winget among them) is a real command
        if ($command.Source -like '*\WindowsApps\*' -and $command.Name -match '^python3?(\.exe)?$') {
            if (Test-StorePythonInstalled) { return $command }
            return $null
        }
        return $command
    }

    function Get-ToolVersion {
        param(
            [string]$Name,
            [string[]]$Arguments = @('--version')
        )

        $command = Get-UsableCommand -Name $Name
        if (-not $command) { return $null }

        try {
            $output = (& $command.Source @Arguments 2>&1 | Out-String)
        } catch {
            return $null
        }
        if ($LASTEXITCODE -ne 0) { return $null }

        $line = ($output -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1)
        if (-not $line) { return $null }
        return $line.Trim()
    }

    function Find-Python {
        # the py launcher is preferred because it can select an interpreter by version
        # regardless of which python happens to be first on PATH
        $candidates = @(
            @{ File = 'py'; Arguments = @('-3.15', '--version') },
            @{ File = 'py'; Arguments = @('-3', '--version') },
            @{ File = 'python'; Arguments = @('--version') },
            @{ File = 'python3'; Arguments = @('--version') }
        )

        $older = $null
        foreach ($candidate in $candidates) {
            $version = Get-ToolVersion -Name $candidate.File -Arguments $candidate.Arguments
            if (-not $version) { continue }
            if ($version -notmatch 'Python\s+(\d+)\.(\d+)') { continue }

            $major = [int]$Matches[1]
            $minor = [int]$Matches[2]
            $invocation = ($candidate.File + ' ' + ($candidate.Arguments -join ' ')).Replace(' --version', '')

            if ($major -gt $script:MinPythonMajor -or
                ($major -eq $script:MinPythonMajor -and $minor -ge $script:MinPythonMinor)) {
                return [pscustomobject]@{ Found = $true; Detail = "$version ($invocation)" }
            }
            if (-not $older) { $older = "$version ($invocation)" }
        }

        # uv can manage interpreters itself, and uv run/uv sync pick a managed one up
        # automatically, so a uv managed 3.15 satisfies the requirement just as well
        if (Get-UsableCommand -Name 'uv') {
            try {
                $managed = (& uv python find '>=3.15' 2>$null | Out-String).Trim()
            } catch {
                $managed = ''
            }
            if ($LASTEXITCODE -eq 0 -and $managed) {
                return [pscustomobject]@{ Found = $true; Detail = "uv managed ($managed)" }
            }
        }

        if ($older) {
            return [pscustomobject]@{ Found = $false; Detail = "found $older, older than 3.15" }
        }
        return [pscustomobject]@{ Found = $false; Detail = 'not found' }
    }

    function Get-DockerDesktopPath {
        $candidates = @(
            (Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'),
            (Join-Path ${env:ProgramFiles(x86)} 'Docker\Docker\Docker Desktop.exe')
        )
        foreach ($path in $candidates) {
            if ($path -and (Test-Path -LiteralPath $path)) { return $path }
        }
        return $null
    }

    function Get-PostgresBinPath {
        $psql = Get-UsableCommand -Name 'psql'
        if ($psql) { return (Split-Path -Parent $psql.Source) }

        $roots = @(
            (Join-Path $env:ProgramFiles 'PostgreSQL'),
            (Join-Path ${env:ProgramFiles(x86)} 'PostgreSQL')
        )
        foreach ($root in $roots) {
            if (-not $root -or -not (Test-Path -LiteralPath $root)) { continue }
            $versions = @(Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue |
                Sort-Object {
                    if ($_.Name -match '^\d+$') { [int]$_.Name } else { 0 }
                } -Descending)
            foreach ($dir in $versions) {
                $binDir = Join-Path $dir.FullName 'bin'
                if (Test-Path -LiteralPath (Join-Path $binDir 'psql.exe')) {
                    return $binDir
                }
            }
        }
        return $null
    }

    function Get-PostgresService {
        return (Get-Service -Name 'postgresql*' -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending |
            Select-Object -First 1)
    }

    function Test-PostgresReady {
        $binDir = Get-PostgresBinPath
        if (-not $binDir) { return $false }
        $pgIsReady = Join-Path $binDir 'pg_isready.exe'
        if (-not (Test-Path -LiteralPath $pgIsReady)) { return $false }
        return (Test-NativeSuccess -File $pgIsReady -Arguments @('-h', '127.0.0.1', '-p', '5432'))
    }

    function New-Requirements {
        $items = [System.Collections.Generic.List[object]]::new()
        $items.Add([pscustomobject]@{
            Key      = 'python'
            Name     = 'Python 3.15+'
            WingetId = 'Python.Python.3.15'
            Service  = $false
            Found    = $false
            Detail   = ''
        })
        $items.Add([pscustomobject]@{
            Key      = 'git'
            Name     = 'Git'
            WingetId = 'Git.Git'
            Service  = $false
            Found    = $false
            Detail   = ''
        })
        $items.Add([pscustomobject]@{
            Key      = 'uv'
            Name     = 'uv'
            WingetId = 'astral-sh.uv'
            Service  = $false
            Found    = $false
            Detail   = ''
        })
        if ($WithPostgres) {
            $items.Add([pscustomobject]@{
                Key      = 'postgres'
                Name     = 'PostgreSQL'
                WingetId = 'PostgreSQL.PostgreSQL.18'
                Service  = $false
                Found    = $false
                Detail   = ''
            })
            $items.Add([pscustomobject]@{
                Key      = 'postgres-service'
                Name     = 'PostgreSQL svc'
                WingetId = $null
                Service  = $true
                Found    = $false
                Detail   = ''
            })
        }
        if (-not $SkipDocker) {
            $items.Add([pscustomobject]@{
                Key      = 'docker'
                Name     = 'Docker Desktop'
                WingetId = 'Docker.DockerDesktop'
                Service  = $false
                Found    = $false
                Detail   = ''
            })
            $items.Add([pscustomobject]@{
                Key      = 'docker-engine'
                Name     = 'Docker engine'
                WingetId = $null
                Service  = $true
                Found    = $false
                Detail   = ''
            })
        }
        return $items.ToArray()
    }

    function Update-Requirements {
        param([object[]]$Requirements)

        foreach ($requirement in $Requirements) {
            switch ($requirement.Key) {
                'python' {
                    $python = Find-Python
                    $requirement.Found = $python.Found
                    $requirement.Detail = $python.Detail
                }
                'git' {
                    $version = Get-ToolVersion -Name 'git'
                    $requirement.Found = [bool]$version
                    $requirement.Detail = if ($version) { $version } else { 'not found' }
                }
                'uv' {
                    $version = Get-ToolVersion -Name 'uv'
                    $requirement.Found = [bool]$version
                    $requirement.Detail = if ($version) { $version } else { 'not found' }
                }
                'postgres' {
                    $version = Get-ToolVersion -Name 'psql'
                    if ($version) {
                        $requirement.Found = $true
                        $requirement.Detail = $version
                    } else {
                        $binDir = Get-PostgresBinPath
                        if ($binDir) {
                            $psqlPath = Join-Path $binDir 'psql.exe'
                            try {
                                $output = (& $psqlPath --version 2>&1 | Out-String)
                                $line = ($output -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1)
                            } catch {
                                $line = $null
                            }
                            $requirement.Found = $true
                            $requirement.Detail = if ($line) { "$($line.Trim()) (not on PATH)" } else { "installed at $binDir (not on PATH)" }
                        } else {
                            $requirement.Found = $false
                            $requirement.Detail = 'not found'
                        }
                    }
                    # the client can be installed on its own. A server that answers counts as
                    # well, however it was installed
                    if ($requirement.Found -and -not (Get-PostgresService) -and -not (Test-PostgresReady)) {
                        $requirement.Found = $false
                        $requirement.Detail = 'found the psql client, but not the server'
                    }
                }
                'postgres-service' {
                    $service = Get-PostgresService
                    if (-not $service -and -not (Get-PostgresBinPath)) {
                        $requirement.Found = $false
                        $requirement.Detail = 'not running (PostgreSQL is not installed)'
                    } elseif ($service -and $service.Status -eq 'Running') {
                        $requirement.Found = $true
                        $requirement.Detail = "running ($($service.Name))"
                    } elseif (Test-PostgresReady) {
                        $requirement.Found = $true
                        $requirement.Detail = 'running'
                    } else {
                        $requirement.Found = $false
                        $requirement.Detail = 'not running'
                    }
                }
                'docker' {
                    $version = Get-ToolVersion -Name 'docker'
                    if ($version) {
                        $requirement.Found = $true
                        $requirement.Detail = $version
                    } elseif (Get-DockerDesktopPath) {
                        $requirement.Found = $true
                        $requirement.Detail = 'installed, docker client not on PATH yet'
                    } else {
                        $requirement.Found = $false
                        $requirement.Detail = 'not found'
                    }
                }
                'docker-engine' {
                    if (-not (Get-UsableCommand -Name 'docker')) {
                        $requirement.Found = $false
                        $requirement.Detail = 'not running (Docker Desktop is not installed)'
                    } else {
                        # docker info only succeeds when the client can reach a running engine
                        if (Test-NativeSuccess -File 'docker' -Arguments @('info', '--format', '{{.ServerVersion}}')) {
                            $requirement.Found = $true
                            $requirement.Detail = 'running'
                        } else {
                            $requirement.Found = $false
                            $requirement.Detail = 'not running'
                        }
                    }
                }
            }
        }
    }

    function Write-RequirementReport {
        param([object[]]$Requirements)

        $found = @($Requirements | Where-Object { $_.Found })
        $missing = @($Requirements | Where-Object { -not $_.Found })

        Write-Heading 'Found'
        if ($found.Count -eq 0) {
            Write-Note 'nothing'
        } else {
            foreach ($requirement in $found) {
                Write-Ok ('{0,-16} {1}' -f $requirement.Name, $requirement.Detail)
            }
        }

        Write-Heading 'Missing'
        if ($missing.Count -eq 0) {
            Write-Note 'nothing'
        } else {
            foreach ($requirement in $missing) {
                Write-Miss ('{0,-16} {1}' -f $requirement.Name, $requirement.Detail)
            }
        }

        return $missing
    }

    function Update-SessionPath {
        # installers write to the machine and user PATH, which this already running process
        # does not pick up, so rebuild the session PATH from the registry after installing
        $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
        $user = [Environment]::GetEnvironmentVariable('Path', 'User')
        $parts = @($machine, $user) | Where-Object { $_ }
        if ($parts) { $env:Path = ($parts -join ';') }
    }

    # ---------------------------------------------------------------------------
    # install actions
    # ---------------------------------------------------------------------------

    function Install-WithWinget {
        param([object]$Requirement)

        $arguments = @(
            'install',
            '--id', $Requirement.WingetId,
            '--exact',
            '--source', 'winget',
            '--accept-package-agreements',
            '--accept-source-agreements'
        )
        if ($Yes) { $arguments += '--disable-interactivity' }

        $exitCode = Invoke-Native -File 'winget' -Arguments $arguments
        switch ($exitCode) {
            0 {
                Write-Ok "$($Requirement.Name) installed"
                return $true
            }
            # APPINSTALLER_CLI_ERROR_UPDATE_NOT_APPLICABLE, reported when the package is
            # already present at the requested version
            -1978335189 {
                Write-Ok "$($Requirement.Name) already installed"
                return $true
            }
            default {
                Write-Fail "$($Requirement.Name) install failed (winget exit code $exitCode)"
                return $false
            }
        }
    }

    function Invoke-CloneRepository {
        Write-Heading 'Cloning Consortium repository'

        if (Test-Path -LiteralPath $script:RepoRoot) {
            $existing = @(Get-ChildItem -LiteralPath $script:RepoRoot -Force -ErrorAction SilentlyContinue)
            if ($existing.Count -gt 0) {
                Write-Fail "target path '$($script:RepoRoot)' already exists and is not a Consortium checkout"
                Write-Note 'Re-run with -InstallDir <path> or from a different directory.'
                return $false
            }
        }

        $arguments = @('clone')
        if ($script:RepoBranch) {
            $arguments += @('--branch', $script:RepoBranch)
        }
        $arguments += @($script:RepoUrl, $script:RepoRoot)

        $exitCode = Invoke-Native -File 'git' -Arguments $arguments
        if ($exitCode -eq 0) {
            Write-Ok "cloned into $($script:RepoRoot)"
            return $true
        }
        Write-Fail "git clone failed (exit code $exitCode)"
        return $false
    }

    function Start-PostgresService {
        $service = Get-PostgresService
        if (-not $service) {
            Write-Fail 'PostgreSQL Windows service not found, start PostgreSQL by hand'
            return $false
        }
        if ($service.Status -eq 'Running') {
            Write-Ok "PostgreSQL service '$($service.Name)' is already running"
            return $true
        }
        Write-Host "  > Start-Service -Name $($service.Name)" -ForegroundColor DarkGray
        try {
            Start-Service -Name $service.Name -ErrorAction Stop
            Write-Ok "PostgreSQL service '$($service.Name)' started"
            return $true
        } catch {
            Write-Fail "could not start PostgreSQL service '$($service.Name)': $($_.Exception.Message)"
            Write-Note "Start it from an elevated terminal with: Start-Service $($service.Name)"
            return $false
        }
    }

    function Invoke-PsqlAdmin {
        param(
            [string]$PsqlPath,
            [string]$Sql,
            # untyped, because [string] turns $null into '' and that would replace PGPASSWORD
            $Password = $null
        )

        $hadPassword = Test-Path Env:PGPASSWORD
        $previousPassword = if ($hadPassword) { $env:PGPASSWORD } else { $null }
        $previousErrorAction = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            if ($null -ne $Password) { $env:PGPASSWORD = $Password }
            $output = (& $PsqlPath -U postgres -h 127.0.0.1 -d postgres -w -v ON_ERROR_STOP=1 -tAc $Sql 2>&1 | Out-String)
            return [pscustomobject]@{
                ExitCode = $LASTEXITCODE
                Output   = $output.Trim()
            }
        } finally {
            $ErrorActionPreference = $previousErrorAction
            if ($hadPassword) {
                $env:PGPASSWORD = $previousPassword
            } else {
                Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
            }
        }
    }

    function Set-ServerPostgresConfig {
        Write-Host "  > set database in data\server\server_config.yaml to $($script:PostgresDatabaseUrl)" -ForegroundColor DarkGray
        Push-Location -LiteralPath $script:RepoRoot
        try {
            $env:CONSORTIUM_DB_URL = $script:PostgresDatabaseUrl
            try {
                & uv run --no-project --with ruamel.yaml python scripts/set_config_values.py `
                    data/server/server_config.yaml server.database.url=CONSORTIUM_DB_URL | Out-Host
                $exitCode = $LASTEXITCODE
            } finally {
                Remove-Item Env:\CONSORTIUM_DB_URL -ErrorAction SilentlyContinue
            }
        } finally {
            Pop-Location
        }
        if ($exitCode -eq 0) {
            Write-Ok 'configured data\server\server_config.yaml to use PostgreSQL'
            return $true
        }
        Write-Fail 'could not update data\server\server_config.yaml'
        Write-Note "Set `"server.database.url`" to `"$($script:PostgresDatabaseUrl)`" in data\server\server_config.yaml manually."
        return $false
    }

    function Initialize-PostgresDatabase {
        Write-Heading 'Setting up PostgreSQL database'
        $binDir = Get-PostgresBinPath
        if (-not $binDir) {
            Write-Fail 'psql.exe was not found, skipping database setup'
            return $false
        }
        $psqlPath = Join-Path $binDir 'psql.exe'
        $password = $null

        $probe = Invoke-PsqlAdmin -PsqlPath $psqlPath -Sql 'SELECT 1'
        if ($probe.ExitCode -ne 0) {
            # the password the winget package sets
            $password = 'postgres'
            $probe = Invoke-PsqlAdmin -PsqlPath $psqlPath -Sql 'SELECT 1' -Password $password
        }
        if ($probe.ExitCode -ne 0) {
            if (-not $Yes -and [Environment]::UserInteractive) {
                $secure = Read-Host -AsSecureString "Enter PostgreSQL 'postgres' superuser password"
                $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
                try {
                    $password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
                } finally {
                    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
                }
                $probe = Invoke-PsqlAdmin -PsqlPath $psqlPath -Sql 'SELECT 1' -Password $password
            }
            if ($probe.ExitCode -ne 0) {
                Write-Miss "could not authenticate to PostgreSQL as 'postgres' (set PGPASSWORD or run manually):"
                Write-Note "CREATE ROLE consortium WITH LOGIN PASSWORD 'consortium';"
                Write-Note "CREATE DATABASE consortium OWNER consortium;"
                return $false
            }
        }

        $roleCheck = Invoke-PsqlAdmin -PsqlPath $psqlPath -Sql "SELECT 1 FROM pg_roles WHERE rolname = 'consortium'" -Password $password
        if ($roleCheck.ExitCode -eq 0 -and $roleCheck.Output -eq '1') {
            Write-Ok "PostgreSQL role 'consortium' already exists"
        } else {
            Write-Host "  > CREATE ROLE consortium WITH LOGIN PASSWORD 'consortium';" -ForegroundColor DarkGray
            $createRole = Invoke-PsqlAdmin -PsqlPath $psqlPath -Sql "CREATE ROLE consortium WITH LOGIN PASSWORD 'consortium';" -Password $password
            if ($createRole.ExitCode -ne 0) {
                Write-Fail "failed to create PostgreSQL role 'consortium': $($createRole.Output)"
                return $false
            }
            Write-Ok "created PostgreSQL role 'consortium'"
        }

        $dbCheck = Invoke-PsqlAdmin -PsqlPath $psqlPath -Sql "SELECT 1 FROM pg_database WHERE datname = 'consortium'" -Password $password
        if ($dbCheck.ExitCode -eq 0 -and $dbCheck.Output -eq '1') {
            Write-Ok "PostgreSQL database 'consortium' already exists"
        } else {
            Write-Host "  > CREATE DATABASE consortium OWNER consortium;" -ForegroundColor DarkGray
            $createDb = Invoke-PsqlAdmin -PsqlPath $psqlPath -Sql "CREATE DATABASE consortium OWNER consortium;" -Password $password
            if ($createDb.ExitCode -ne 0) {
                Write-Fail "failed to create PostgreSQL database 'consortium': $($createDb.Output)"
                return $false
            }
            Write-Ok "created PostgreSQL database 'consortium'"
        }

        if (-not (Set-ServerPostgresConfig)) { return $false }
        return $true
    }

    # creates the ADMIN account 'admin' with a generated password in the database the server
    # configuration names, then saves the credentials in the client configuration so the
    # client logs in without further setup
    function Initialize-AdminAccount {
        Write-Heading 'Creating the administrator account'

        if (-not (Get-UsableCommand -Name 'uv')) {
            Write-Fail 'uv is not available on PATH, skipping account creation'
            return $false
        }

        Push-Location -LiteralPath $script:RepoRoot
        try {
            if (Test-NativeSuccess -File 'uv' -Arguments @('run', 'consortium.py', 'account', 'show', 'admin')) {
                Write-Ok "the account 'admin' already exists, nothing was changed"
                Write-Note 'To set a new password: uv run consortium.py account passwd admin'
                return $true
            }

            $password = (& uv run python -c 'import secrets; print(secrets.token_urlsafe(18))' | Select-Object -Last 1)
            if ($LASTEXITCODE -ne 0 -or -not $password) {
                Write-Fail 'could not generate a password'
                return $false
            }

            Write-Host '  > uv run consortium.py account create admin --role ADMIN --password' -ForegroundColor DarkGray
            # the bare --password reads the first line of standard input
            $password | & uv run consortium.py account create admin --role ADMIN --password | Out-Host
            if ($LASTEXITCODE -ne 0) {
                Write-Fail "could not create the account 'admin'"
                return $false
            }

            Write-Host '  > save the credentials in data\client\client_config.yaml' -ForegroundColor DarkGray
            $env:CONSORTIUM_ADMIN_USERNAME = 'admin'
            $env:CONSORTIUM_ADMIN_PASSWORD = $password
            try {
                & uv run --no-project --with ruamel.yaml python scripts/set_config_values.py `
                    data/client/client_config.yaml servers.local.username=CONSORTIUM_ADMIN_USERNAME `
                    servers.local.password=CONSORTIUM_ADMIN_PASSWORD | Out-Host
            } finally {
                Remove-Item Env:\CONSORTIUM_ADMIN_USERNAME, Env:\CONSORTIUM_ADMIN_PASSWORD -ErrorAction SilentlyContinue
            }
            if ($LASTEXITCODE -ne 0) {
                Write-Fail 'could not save the credentials in data\client\client_config.yaml'
                Write-Note 'The account was created; its password could not be saved. Reset it with:'
                Write-Note 'uv run consortium.py account passwd admin'
                return $false
            }
        } finally {
            Pop-Location
        }

        Write-Ok "created ADMIN account 'admin'; its password is saved in data\client\client_config.yaml"
        return $true
    }

    function Start-DockerDesktop {
        $path = Get-DockerDesktopPath
        if (-not $path) {
            Write-Fail 'Docker Desktop executable not found, start the engine by hand'
            return $false
        }
        Write-Host "  > `"$path`"" -ForegroundColor DarkGray
        try {
            Start-Process -FilePath $path | Out-Null
        } catch {
            Write-Fail "could not start Docker Desktop: $($_.Exception.Message)"
            return $false
        }
        Write-Note 'Docker Desktop was started, the engine takes a moment to come up'
        return $true
    }

    function Invoke-Sync {
        Write-Heading 'Installing Consortium dependencies'

        if (-not (Get-UsableCommand -Name 'uv')) {
            Write-Fail 'uv is not available on PATH, skipping dependency install'
            return $false
        }

        Push-Location -LiteralPath $script:RepoRoot
        try {
            $exitCode = Invoke-Native -File 'uv' -Arguments @('sync', '--all-packages')
        } finally {
            Pop-Location
        }

        if ($exitCode -eq 0) {
            Write-Ok 'dependencies installed'
            $script:SyncDone = $true
            return $true
        }
        Write-Fail "uv sync failed (exit code $exitCode)"
        return $false
    }

    # ---------------------------------------------------------------------------
    # entry point
    # ---------------------------------------------------------------------------

    Resolve-RepoRoot

    Write-Host ''
    Write-Host 'Consortium install (Windows)' -ForegroundColor White
    if ($script:NeedsClone) {
        Write-Note "install target:  $($script:RepoRoot) (will prompt to clone)"
    } else {
        Write-Note "repository root: $($script:RepoRoot)"
    }

    if (-not (Get-UsableCommand -Name 'winget')) {
        Write-Heading 'Package manager'
        Write-Fail 'winget was not found on PATH'
        Write-Note 'winget ships with the "App Installer" package. Install or update it from the'
        Write-Note 'Microsoft Store, or from https://github.com/microsoft/winget-cli/releases,'
        Write-Note 'then run this script again.'
        return 1
    }
    Write-Note "package manager: winget ($(Get-ToolVersion -Name 'winget'))"
    if ($WithPostgres) {
        Write-Note 'database mode:   PostgreSQL (-WithPostgres)'
    } else {
        Write-Note 'database mode:   SQLite (default; pass -WithPostgres for PostgreSQL)'
    }

    $requirements = New-Requirements
    Update-Requirements -Requirements $requirements
    $missing = @(Write-RequirementReport -Requirements $requirements)

    if ($CheckOnly) {
        Write-Host ''
        if ($missing.Count -eq 0) {
            Write-Host 'All prerequisites are present.' -ForegroundColor Green
            return 0
        }
        Write-Host 'Prerequisites are missing, re-run without -CheckOnly to install them.' -ForegroundColor Yellow
        return 1
    }

    if ($missing.Count -gt 0) {
        # services are started rather than installed, and only once their packages are present
        $toInstall = @($missing | Where-Object { $_.WingetId })
        $startPostgres = [bool]($missing | Where-Object { $_.Key -eq 'postgres-service' })
        $startEngine = [bool]($missing | Where-Object { $_.Key -eq 'docker-engine' })

        Write-Heading 'Planned actions'
        foreach ($requirement in $toInstall) {
            Write-Note "install $($requirement.Name) : winget install --id $($requirement.WingetId) --exact --source winget"
        }
        if ($startPostgres) {
            Write-Note 'start the PostgreSQL Windows service so the database is available'
        }
        if ($startEngine) {
            Write-Note 'start Docker Desktop so the engine is available'
        }

        Write-Host ''
        if (-not (Confirm-Action 'Install the missing prerequisites?')) {
            Write-Host ''
            Write-Host 'Nothing was installed.' -ForegroundColor Yellow
            return 1
        }

        foreach ($requirement in $toInstall) {
            Write-Heading "Installing $($requirement.Name)"
            Install-WithWinget -Requirement $requirement | Out-Null
        }

        Update-SessionPath

        if ($startPostgres) {
            Write-Heading 'Starting the PostgreSQL service'
            Start-PostgresService | Out-Null
        }

        if ($startEngine) {
            Write-Heading 'Starting the Docker engine'
            Start-DockerDesktop | Out-Null
        }

        Update-Requirements -Requirements $requirements
        Write-Heading 'Re-checking'
        foreach ($requirement in $requirements) {
            if ($requirement.Found) {
                Write-Ok ('{0,-16} {1}' -f $requirement.Name, $requirement.Detail)
            } else {
                Write-Miss ('{0,-16} {1}' -f $requirement.Name, $requirement.Detail)
            }
        }
    }

    $stillMissingTools = @($requirements | Where-Object { -not $_.Found -and -not $_.Service })
    $postgresDown = [bool]($requirements | Where-Object { $_.Key -eq 'postgres-service' -and -not $_.Found })
    $engineDown = [bool]($requirements | Where-Object { $_.Key -eq 'docker-engine' -and -not $_.Found })

    if ($stillMissingTools.Count -gt 0) {
        Write-Heading 'Result'
        Write-Fail 'some prerequisites are still missing:'
        foreach ($requirement in $stillMissingTools) {
            Write-Note "- $($requirement.Name): $($requirement.Detail)"
        }
        Write-Note 'A tool installed just now may only appear on PATH in a new terminal. Open a'
        Write-Note 'new terminal and run this script again to confirm before installing by hand.'
        return 1
    }

    if ($script:NeedsClone) {
        Write-Host ''
        if (-not (Confirm-Action "Clone Consortium from $($script:RepoUrl) into $($script:RepoRoot)?")) {
            Write-Host ''
            Write-Host 'Repository clone declined.' -ForegroundColor Yellow
            return 1
        }
        if (-not (Invoke-CloneRepository)) { return 1 }
    }

    if (-not $SkipSync) {
        Write-Host ''
        if (Confirm-Action "Run 'uv sync --all-packages' in $($script:RepoRoot) now?") {
            if (-not (Invoke-Sync)) { return 1 }
        } else {
            Write-Note "skipped, run 'uv sync --all-packages' before starting the server"
        }
    }

    $databaseReady = $false
    if ($WithPostgres) {
        if (-not $postgresDown) {
            Write-Host ''
            if (Confirm-Action "Create PostgreSQL role/database 'consortium' and configure data\server\server_config.yaml?") {
                if (-not (Initialize-PostgresDatabase)) {
                    Write-Note 'The server is not set up to use PostgreSQL. Fix this, then run this script again.'
                    return 1
                }
                $databaseReady = $true
            } else {
                Write-Note "skipped, create PostgreSQL role/database 'consortium' and update data\server\server_config.yaml before starting the server"
            }
        }
    } else {
        $databaseReady = $true
    }

    $venvExists = Test-Path -LiteralPath (Join-Path $script:RepoRoot '.venv') -PathType Container
    if ($databaseReady -and -not $script:SyncDone -and -not $venvExists) {
        Write-Host ''
        Write-Note 'No ADMIN account was created, because the dependencies are not installed yet.'
        Write-Note "Run 'uv sync --all-packages', then create one with:"
        Write-Note 'uv run consortium.py account create <username> --role ADMIN'
    } elseif ($databaseReady) {
        Write-Host ''
        if (Confirm-Action "Create an ADMIN account 'admin' and save its credentials in data\client\client_config.yaml?") {
            Initialize-AdminAccount | Out-Null
        } else {
            Write-Note 'skipped, create an account with: uv run consortium.py account create <username> --role ADMIN'
        }
    }

    Write-Heading 'Result'
    Write-Ok 'all prerequisites are installed'
    if ($WithPostgres -and $postgresDown) {
        Write-Miss 'the PostgreSQL service is not running'
        Write-Note 'Start the PostgreSQL Windows service (for example via services.msc), then'
        Write-Note 're-run this script with -WithPostgres to provision the database, configure'
        Write-Note 'data\server\server_config.yaml, and create an administrator account.'
    }
    if (-not $SkipDocker -and $engineDown) {
        Write-Miss 'the Docker engine is not running'
        Write-Note 'Start Docker Desktop before using an agent generator that compiles its payload'
        Write-Note 'in a container. Everything else runs without it.'
    }
    $cwd = (Get-Location).ProviderPath
    if ($script:RepoRoot -ne $cwd) {
        Write-Note "Enter the repository with: cd `"$($script:RepoRoot)`""
    }
    Write-Note 'Start the server with: uv run consortium.py server'
    Write-Note 'Connect the client with: uv run consortium.py client'
    return 0
}

$script:ExitCode = Invoke-ConsortiumInstall
if ($script:InvokedAsFile) {
    exit $script:ExitCode
} else {
    $global:LASTEXITCODE = $script:ExitCode
}
