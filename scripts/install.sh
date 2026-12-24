#!/usr/bin/env bash
# Installs the prerequisites for a local Consortium install on Debian based Linux (apt)
# and macOS (Homebrew). Can be run directly from a repository checkout or piped over
# HTTPS (curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash).
# See docs/scripts/install-sh.md for the full description.

set -u

# minimum python the framework supports, kept in step with
# docs/getting-started/installation.md
MIN_PYTHON_MAJOR=3
MIN_PYTHON_MINOR=14

DEFAULT_REPO_URL="https://github.com/not-sekiun/Consortium.git"
POSTGRES_DATABASE_URL="postgresql+asyncpg://consortium:consortium@127.0.0.1:5432/consortium"

ASSUME_YES=0
CHECK_ONLY=0
WITH_POSTGRES=0
SKIP_DOCKER=0
SKIP_SYNC=0
INSTALL_DIR=""
REPO_URL="${CONSORTIUM_REPO_URL:-$DEFAULT_REPO_URL}"
REPO_BRANCH="${CONSORTIUM_BRANCH:-}"

REPO_ROOT=""
NEEDS_CLONE=0
CLONED_REPO=0
SYNC_DONE=0
ORIGINAL_PATH="$PATH"
PLATFORM=""
PACKAGE_MANAGER=""
SUDO=""
SUDO_AVAILABLE=1

# the ordered list of things this script knows how to check for, filled in by
# detect_platform since Homebrew only applies to macOS and PostgreSQL/Docker are optional
REQUIREMENTS=""

# apt package names collected while planning, installed in a single apt-get call
APT_PACKAGES=""
# homebrew formulae collected while planning, installed in a single brew call
BREW_FORMULAE=""

# planned actions, kept as two parallel indexed arrays of action ids and the command
# line each one runs, so the plan can be printed before anything is executed. the count
# is tracked separately because expanding an empty array under 'set -u' is an error in
# the bash 3.2 that ships with macOS
PLAN_IDS=()
PLAN_CMDS=()
PLAN_COUNT=0

# ---------------------------------------------------------------------------
# output helpers
# ---------------------------------------------------------------------------

if [ -t 1 ]; then
    C_RESET=$(printf '\033[0m')
    C_DIM=$(printf '\033[90m')
    C_RED=$(printf '\033[31m')
    C_GREEN=$(printf '\033[32m')
    C_YELLOW=$(printf '\033[33m')
    C_CYAN=$(printf '\033[36m')
else
    C_RESET=''
    C_DIM=''
    C_RED=''
    C_GREEN=''
    C_YELLOW=''
    C_CYAN=''
fi

heading() {
    printf '\n%s%s%s\n' "$C_CYAN" "$1" "$C_RESET"
    printf '%s%s%s\n' "$C_DIM" "$(printf '%*s' "${#1}" '' | tr ' ' '-')" "$C_RESET"
}

ok() { printf '  %s[ ok ]%s %s\n' "$C_GREEN" "$C_RESET" "$1"; }
miss() { printf '  %s[miss]%s %s\n' "$C_YELLOW" "$C_RESET" "$1"; }
fail() { printf '  %s[fail]%s %s\n' "$C_RED" "$C_RESET" "$1"; }
note() { printf '  %s%s%s\n' "$C_DIM" "$1" "$C_RESET"; }
run_echo() { printf '  %s> %s%s\n' "$C_DIM" "$1" "$C_RESET"; }

die() {
    printf '\n%s%s%s\n' "$C_RED" "$1" "$C_RESET" >&2
    exit 1
}

confirm() {
    if [ "$ASSUME_YES" -eq 1 ]; then
        printf '%s [Y/n] y (assumed)\n' "$1"
        return 0
    fi
    if [ -t 0 ]; then
        prompt_source="stdin"
    elif ( : < /dev/tty ) 2>/dev/null; then
        # When invoked via `curl ... | bash`, stdin is the script stream rather than
        # the terminal; read interactive responses from the controlling tty instead.
        prompt_source="tty"
    else
        printf '%s [Y/n] n (not interactive, re-run with --yes to proceed)\n' "$1"
        return 1
    fi
    while true; do
        printf '%s [Y/n] ' "$1"
        if [ "$prompt_source" = "stdin" ]; then
            read -r reply || return 1
        else
            read -r reply < /dev/tty || return 1
        fi
        case "$reply" in
            '' | y | Y | yes | Yes | YES) return 0 ;;
            n | N | no | No | NO) return 1 ;;
            *) printf "Please answer 'y' or 'n'.\n" ;;
        esac
    done
}

usage() {
    cat <<'EOF'
Usage:
  curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash
  curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash -s -- [options]
  bash scripts/install.sh [options]

Installs the prerequisites for a local Consortium install on Debian based Linux (apt)
and macOS (Homebrew, installed first when missing). When run outside a Consortium
checkout, prompts to clone the repository into ./Consortium (or --dir).

Local installs use the shipped SQLite database (data/server/consortium.db) by default.
Pass --with-postgres to install and configure a local PostgreSQL database instead.

Options:
  -y, --yes           Answer yes to every prompt (unattended run).
  -c, --check-only    Only report what is found and missing, then exit.
      --with-postgres Also install PostgreSQL, create the 'consortium' role/database,
                      and configure data/server/server_config.yaml to use it.
      --skip-docker   Skip checking and installing Docker (only needed for agent
                      generators that compile payloads in containers).
      --skip-sync     Do not offer to run 'uv sync --all-packages' afterwards.
      --dir <path>    Directory to clone Consortium into when run outside a checkout
                      (default: ./Consortium).
  -h, --help          Show this help and exit.

Environment overrides:
  CONSORTIUM_REPO_URL        Override the Git clone URL
  CONSORTIUM_BRANCH          Clone a specific Git branch or tag
EOF
}

# ---------------------------------------------------------------------------
# repository location helpers
# ---------------------------------------------------------------------------

is_consortium_repo() {
    [ -n "${1:-}" ] && [ -f "$1/consortium.py" ] && [ -f "$1/pyproject.toml" ]
}

resolve_abs_path() {
    target="$1"
    case "$target" in
        /*) abs_target="$target" ;;
        *) abs_target="$PWD/$target" ;;
    esac
    if [ -d "$abs_target" ]; then
        (CDPATH= cd -- "$abs_target" && pwd)
    else
        parent=$(dirname -- "$abs_target")
        base=$(basename -- "$abs_target")
        if [ -d "$parent" ]; then
            printf '%s/%s' "$(CDPATH= cd -- "$parent" && pwd)" "$base"
        else
            printf '%s' "$abs_target"
        fi
    fi
}

resolve_repo_root() {
    if [ -n "$INSTALL_DIR" ]; then
        REPO_ROOT=$(resolve_abs_path "$INSTALL_DIR")
        if is_consortium_repo "$REPO_ROOT"; then
            NEEDS_CLONE=0
        else
            NEEDS_CLONE=1
        fi
        return 0
    fi

    # 1. Running as a file inside an existing checkout (e.g. `bash scripts/install.sh`)
    if [ -n "${0:-}" ] && [ -f "$0" ]; then
        script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
        candidate=$(dirname -- "$script_dir")
        if is_consortium_repo "$candidate"; then
            REPO_ROOT="$candidate"
            NEEDS_CLONE=0
            return 0
        fi
    fi

    # 2. Current working directory is already a checkout
    if is_consortium_repo "$PWD"; then
        REPO_ROOT="$PWD"
        NEEDS_CLONE=0
        return 0
    fi

    # 3. ./Consortium already exists as a checkout
    if is_consortium_repo "$PWD/Consortium"; then
        REPO_ROOT="$PWD/Consortium"
        NEEDS_CLONE=0
        return 0
    fi

    # 4. Outside a checkout: default to cloning into ./Consortium (with confirmation)
    REPO_ROOT="$PWD/Consortium"
    NEEDS_CLONE=1
}

# ---------------------------------------------------------------------------
# state helpers
# ---------------------------------------------------------------------------

# per requirement state is held in STATUS_<key> (ok or missing) and DETAIL_<key> (the
# version string or the reason it is considered missing), addressed indirectly so the
# requirement list can be iterated
set_state() {
    eval "STATUS_$1=\$2"
    eval "DETAIL_$1=\$3"
}

status_of() {
    eval "printf '%s' \"\${STATUS_$1:-missing}\""
}

detail_of() {
    eval "printf '%s' \"\${DETAIL_$1:-unknown}\""
}

label_of() {
    case "$1" in
        brew) printf 'Homebrew' ;;
        git) printf 'Git' ;;
        python) printf 'Python 3.14+' ;;
        uv) printf 'uv' ;;
        postgres) printf 'PostgreSQL' ;;
        postgresd) printf 'PostgreSQL svc' ;;
        docker) printf 'Docker' ;;
        dockerd) printf 'Docker engine' ;;
        *) printf '%s' "$1" ;;
    esac
}

add_plan() {
    PLAN_IDS+=("$1")
    PLAN_CMDS+=("$2")
    PLAN_COUNT=$((PLAN_COUNT + 1))
}

# ---------------------------------------------------------------------------
# platform detection
# ---------------------------------------------------------------------------

detect_platform() {
    case "$(uname -s)" in
        Linux)
            PLATFORM=linux
            command -v apt-get >/dev/null 2>&1 ||
                die "No apt-get found. This script only supports Debian based distributions; install Python 3.14+, Git, uv, and (optionally) Docker with your distribution's package manager instead."
            PACKAGE_MANAGER="apt"
            REQUIREMENTS="git python uv"
            ;;
        Darwin)
            PLATFORM=macos
            PACKAGE_MANAGER="brew"
            REQUIREMENTS="brew git python uv"
            ;;
        *)
            die "Unsupported operating system '$(uname -s)'. This script supports Debian based Linux and macOS; on Windows use install.ps1."
            ;;
    esac

    if [ "$WITH_POSTGRES" -eq 1 ]; then
        REQUIREMENTS="$REQUIREMENTS postgres postgresd"
    fi
    if [ "$SKIP_DOCKER" -eq 0 ]; then
        REQUIREMENTS="$REQUIREMENTS docker dockerd"
    fi
}

# root is not needed for Homebrew, which refuses to run under sudo anyway. a missing sudo
# is not fatal here because only the apt actions need it, so checking (and macOS) still
# works without it
setup_sudo() {
    SUDO=""
    SUDO_AVAILABLE=1
    [ "$PLATFORM" = "linux" ] || return 0
    [ "$(id -u)" -eq 0 ] && return 0
    if command -v sudo >/dev/null 2>&1; then
        SUDO="sudo"
    else
        SUDO_AVAILABLE=0
    fi
}

require_root() {
    [ "$SUDO_AVAILABLE" -eq 1 ] && return 0
    die "This script needs root to install packages with apt, but sudo was not found. Re-run it as root."
}

# homebrew does not add itself to PATH for an already running shell, so pick it up from
# its usual prefixes (apple silicon first, then intel) after installing it
load_brew() {
    command -v brew >/dev/null 2>&1 && return 0
    for candidate in /opt/homebrew/bin/brew /usr/local/bin/brew; do
        if [ -x "$candidate" ]; then
            eval "$("$candidate" shellenv)"
            return 0
        fi
    done
    return 1
}

# the uv installer writes to ~/.local/bin, which is often not on PATH in the shell that
# ran this script
load_uv_path() {
    uv_bin="${XDG_BIN_HOME:-$HOME/.local/bin}"
    case ":$PATH:" in
        *":$uv_bin:"*) ;;
        *) PATH="$uv_bin:$PATH" ;;
    esac
    export PATH
}

# versioned postgresql formulae on homebrew (such as postgresql@18) are keg-only and are
# not symlinked onto PATH automatically, so pick them up from their opt prefix
load_postgres_path() {
    command -v psql >/dev/null 2>&1 && return 0
    [ "$PLATFORM" = "macos" ] || return 1
    for candidate in \
        /opt/homebrew/opt/postgresql@18/bin \
        /usr/local/opt/postgresql@18/bin \
        /opt/homebrew/opt/postgresql/bin \
        /usr/local/opt/postgresql/bin \
        /opt/homebrew/opt/postgresql@*/bin \
        /usr/local/opt/postgresql@*/bin; do
        if [ -x "$candidate/psql" ]; then
            case ":$PATH:" in
                *":$candidate:"*) ;;
                *) PATH="$candidate:$PATH" ;;
            esac
            export PATH
            return 0
        fi
    done
    return 1
}

# ---------------------------------------------------------------------------
# requirement detection
# ---------------------------------------------------------------------------

version_ge_min() {
    candidate_major=${1%%.*}
    candidate_rest=${1#*.}
    candidate_minor=${candidate_rest%%.*}
    case "$candidate_major" in '' | *[!0-9]*) return 1 ;; esac
    case "$candidate_minor" in '' | *[!0-9]*) return 1 ;; esac
    [ "$candidate_major" -gt "$MIN_PYTHON_MAJOR" ] && return 0
    [ "$candidate_major" -eq "$MIN_PYTHON_MAJOR" ] && [ "$candidate_minor" -ge "$MIN_PYTHON_MINOR" ] && return 0
    return 1
}

first_line() {
    "$@" 2>&1 | head -n 1
}

detect_brew() {
    if load_brew; then
        set_state brew ok "$(first_line brew --version)"
    else
        set_state brew missing "not found"
    fi
}

detect_simple() {
    # $1 is the requirement key, $2 the executable to look for
    if command -v "$2" >/dev/null 2>&1; then
        set_state "$1" ok "$(first_line "$2" --version)"
    else
        set_state "$1" missing "not found"
    fi
}

detect_python() {
    older=""
    for candidate in python3.14 python3 python; do
        command -v "$candidate" >/dev/null 2>&1 || continue
        version=$("$candidate" --version 2>&1 | awk 'NR==1 {print $2}')
        [ -n "$version" ] || continue
        if version_ge_min "$version"; then
            set_state python ok "$candidate ($version)"
            return 0
        fi
        [ -n "$older" ] || older="$candidate ($version)"
    done

    # uv can manage interpreters itself, and uv run/uv sync pick a managed one up
    # automatically, so a uv managed 3.14 satisfies the requirement just as well
    if command -v uv >/dev/null 2>&1; then
        managed=$(uv python find '>=3.14' 2>/dev/null)
        if [ -n "$managed" ]; then
            set_state python ok "uv managed ($managed)"
            return 0
        fi
    fi

    if [ -n "$older" ]; then
        set_state python missing "found $older, older than 3.14"
    else
        set_state python missing "not found"
    fi
}

# debian packages the psql client on its own, and keeps the server's binaries off PATH. A
# server that answers counts as well, however it was installed
has_postgres_server() {
    command -v postgres >/dev/null 2>&1 && return 0
    for candidate in /usr/lib/postgresql/*/bin/postgres; do
        [ -x "$candidate" ] && return 0
    done
    pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1
}

detect_postgres() {
    load_postgres_path >/dev/null 2>&1 || true
    if ! command -v psql >/dev/null 2>&1; then
        set_state postgres missing "not found"
    elif [ "$PLATFORM" = "linux" ] && ! has_postgres_server; then
        set_state postgres missing "found the psql client, but not the server"
    else
        set_state postgres ok "$(first_line psql --version)"
    fi
}

detect_postgresd() {
    load_postgres_path >/dev/null 2>&1 || true
    if ! command -v psql >/dev/null 2>&1; then
        set_state postgresd missing "not running (PostgreSQL is not installed)"
        return 0
    fi
    if command -v pg_isready >/dev/null 2>&1 &&
        (pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1 || pg_isready >/dev/null 2>&1); then
        set_state postgresd ok "running"
    else
        set_state postgresd missing "not running"
    fi
}

detect_dockerd() {
    if ! command -v docker >/dev/null 2>&1; then
        set_state dockerd missing "not running (docker is not installed)"
        return 0
    fi
    # docker info only succeeds when the client can reach a running engine
    if docker info --format '{{.ServerVersion}}' >/dev/null 2>&1; then
        set_state dockerd ok "running"
    elif [ "$PLATFORM" = "linux" ] && ! id -nG 2>/dev/null | tr ' ' '\n' | grep -qx docker && [ "$(id -u)" -ne 0 ]; then
        set_state dockerd missing "not reachable (this user is not in the 'docker' group)"
    else
        set_state dockerd missing "not running"
    fi
}

detect_all() {
    for key in $REQUIREMENTS; do
        case "$key" in
            brew) detect_brew ;;
            git) detect_simple git git ;;
            uv) detect_simple uv uv ;;
            python) detect_python ;;
            postgres) detect_postgres ;;
            postgresd) detect_postgresd ;;
            docker) detect_simple docker docker ;;
            dockerd) detect_dockerd ;;
        esac
    done
}

report() {
    heading 'Found'
    reported=0
    for key in $REQUIREMENTS; do
        if [ "$(status_of "$key")" = "ok" ]; then
            printf '  %s[ ok ]%s %-16s %s\n' "$C_GREEN" "$C_RESET" "$(label_of "$key")" "$(detail_of "$key")"
            reported=1
        fi
    done
    [ "$reported" -eq 1 ] || note 'nothing'

    heading 'Missing'
    reported=0
    for key in $REQUIREMENTS; do
        if [ "$(status_of "$key")" != "ok" ]; then
            printf '  %s[miss]%s %-16s %s\n' "$C_YELLOW" "$C_RESET" "$(label_of "$key")" "$(detail_of "$key")"
            reported=1
        fi
    done
    [ "$reported" -eq 1 ] || note 'nothing'
}

missing_count() {
    count=0
    for key in $REQUIREMENTS; do
        [ "$(status_of "$key")" = "ok" ] || count=$((count + 1))
    done
    printf '%s' "$count"
}

# ---------------------------------------------------------------------------
# planning
# ---------------------------------------------------------------------------

# apt does not carry python3.14 on every release, and pulling in a third party archive
# to get it is a bigger commitment than this script should make on its own, so fall back
# to letting uv provide the interpreter
apt_has_python314() {
    apt-cache policy python3.14 2>/dev/null | grep -q 'Candidate: [0-9]'
}

plan_linux() {
    [ "$(status_of git)" = "ok" ] || APT_PACKAGES="$APT_PACKAGES git"
    if [ "$WITH_POSTGRES" -eq 1 ]; then
        [ "$(status_of postgres)" = "ok" ] || APT_PACKAGES="$APT_PACKAGES postgresql"
    fi
    if [ "$SKIP_DOCKER" -eq 0 ]; then
        [ "$(status_of docker)" = "ok" ] || APT_PACKAGES="$APT_PACKAGES docker.io"
    fi

    python_from_uv=0
    if [ "$(status_of python)" != "ok" ]; then
        if apt_has_python314; then
            APT_PACKAGES="$APT_PACKAGES python3.14"
        else
            python_from_uv=1
        fi
    fi

    # the uv installer is fetched over https, so curl has to be there for it
    if [ "$(status_of uv)" != "ok" ] && ! command -v curl >/dev/null 2>&1; then
        APT_PACKAGES="$APT_PACKAGES curl"
    fi

    APT_PACKAGES=${APT_PACKAGES# }
    if [ -n "$APT_PACKAGES" ]; then
        require_root
        add_plan apt-update "${SUDO:+$SUDO }apt-get update"
        add_plan apt-install "${SUDO:+$SUDO }apt-get install -y $APT_PACKAGES"
    fi

    if [ "$(status_of uv)" != "ok" ]; then
        add_plan uv-install "curl -LsSf https://astral.sh/uv/install.sh | sh"
    fi
    if [ "$python_from_uv" -eq 1 ]; then
        add_plan uv-python "uv python install 3.14"
    fi
    if [ "$WITH_POSTGRES" -eq 1 ] && [ "$(status_of postgresd)" != "ok" ] && [ "$SUDO_AVAILABLE" -eq 1 ]; then
        if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
            add_plan postgres-service "${SUDO:+$SUDO }systemctl enable --now postgresql"
        elif command -v service >/dev/null 2>&1; then
            add_plan postgres-service "${SUDO:+$SUDO }service postgresql start"
        fi
    fi
    if [ "$SKIP_DOCKER" -eq 0 ] && [ "$(status_of dockerd)" != "ok" ] &&
        command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ] && [ "$SUDO_AVAILABLE" -eq 1 ]; then
        add_plan docker-service "${SUDO:+$SUDO }systemctl enable --now docker"
    fi
}

plan_macos() {
    if [ "$(status_of brew)" != "ok" ]; then
        add_plan brew-install 'curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh | bash'
    fi

    [ "$(status_of git)" = "ok" ] || BREW_FORMULAE="$BREW_FORMULAE git"
    [ "$(status_of python)" = "ok" ] || BREW_FORMULAE="$BREW_FORMULAE python@3.14"
    [ "$(status_of uv)" = "ok" ] || BREW_FORMULAE="$BREW_FORMULAE uv"
    if [ "$WITH_POSTGRES" -eq 1 ]; then
        [ "$(status_of postgres)" = "ok" ] || BREW_FORMULAE="$BREW_FORMULAE postgresql@18"
    fi

    BREW_FORMULAE=${BREW_FORMULAE# }
    [ -z "$BREW_FORMULAE" ] || add_plan brew-formulae "brew install $BREW_FORMULAE"

    if [ "$WITH_POSTGRES" -eq 1 ] && [ "$(status_of postgresd)" != "ok" ]; then
        add_plan postgres-service "brew services start postgresql@18"
    fi

    if [ "$SKIP_DOCKER" -eq 0 ]; then
        if [ "$(status_of docker)" != "ok" ]; then
            add_plan brew-docker "brew install --cask docker-desktop"
        fi
        if [ "$(status_of dockerd)" != "ok" ]; then
            add_plan docker-start "open -a Docker"
        fi
    fi
}

# ---------------------------------------------------------------------------
# execution
# ---------------------------------------------------------------------------

run_action() {
    case "$1" in
        apt-update)
            $SUDO apt-get update
            ;;
        apt-install)
            DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y $APT_PACKAGES
            ;;
        uv-install)
            # the installer only adds uv to the shell profiles when its directory is not on
            # PATH yet, so it must not see the one load_uv_path added
            curl -LsSf https://astral.sh/uv/install.sh | PATH="$ORIGINAL_PATH" sh && load_uv_path
            ;;
        uv-python)
            load_uv_path
            uv python install 3.14
            ;;
        postgres-service)
            if [ "$PLATFORM" = "linux" ]; then
                if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
                    $SUDO systemctl enable --now postgresql || return 1
                else
                    $SUDO service postgresql start || return 1
                fi
            else
                load_brew || return 1
                brew services start postgresql@18 || brew services start postgresql || return 1
                load_postgres_path >/dev/null 2>&1 || true
            fi
            wait_for_postgres
            ;;
        docker-service)
            $SUDO systemctl enable --now docker
            ;;
        brew-install)
            if [ "$ASSUME_YES" -eq 1 ]; then
                NONINTERACTIVE=1 /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
            else
                /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
            fi
            load_brew
            ;;
        brew-formulae)
            load_brew || return 1
            brew install $BREW_FORMULAE
            ;;
        brew-docker)
            load_brew || return 1
            # the cask was renamed from 'docker' to 'docker-desktop', so accept either
            brew install --cask docker-desktop || brew install --cask docker
            ;;
        docker-start)
            open -a Docker || open -a 'Docker Desktop'
            ;;
        *)
            return 1
            ;;
    esac
}

run_plan() {
    index=0
    failed=0
    while [ "$index" -lt "$PLAN_COUNT" ]; do
        action=${PLAN_IDS[$index]}
        command_line=${PLAN_CMDS[$index]}
        heading "Action: $action"
        run_echo "$command_line"
        if run_action "$action"; then
            ok "$action finished"
        else
            fail "$action failed (exit code $?)"
            failed=$((failed + 1))
        fi
        index=$((index + 1))
    done
    return "$failed"
}

clone_repository() {
    heading 'Cloning Consortium repository'
    if [ -e "$REPO_ROOT" ]; then
        if [ -d "$REPO_ROOT" ] && [ -z "$(ls -A "$REPO_ROOT" 2>/dev/null)" ]; then
            : # empty directory is fine for git clone
        else
            fail "target path '$REPO_ROOT' already exists and is not a Consortium checkout"
            note "Re-run with --dir <path> or from a different directory."
            return 1
        fi
    fi

    if [ -n "$REPO_BRANCH" ]; then
        run_echo "git clone --branch $REPO_BRANCH $REPO_URL $REPO_ROOT"
        if git clone --branch "$REPO_BRANCH" "$REPO_URL" "$REPO_ROOT"; then
            ok "cloned into $REPO_ROOT"
            CLONED_REPO=1
            return 0
        fi
    else
        run_echo "git clone $REPO_URL $REPO_ROOT"
        if git clone "$REPO_URL" "$REPO_ROOT"; then
            ok "cloned into $REPO_ROOT"
            CLONED_REPO=1
            return 0
        fi
    fi
    fail 'git clone failed'
    return 1
}

wait_for_postgres() {
    load_postgres_path >/dev/null 2>&1 || true
    command -v pg_isready >/dev/null 2>&1 || return 0
    attempts=0
    while [ "$attempts" -lt 10 ]; do
        if pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1 || pg_isready >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
        attempts=$((attempts + 1))
    done
    return 0
}

run_psql_admin() {
    if [ "$PLATFORM" = "linux" ]; then
        require_root
        # from /, because psql warns when the postgres user cannot enter the directory
        if [ -n "$SUDO" ]; then
            (cd / && $SUDO -u postgres psql -v ON_ERROR_STOP=1 -tAc "$1")
        elif command -v runuser >/dev/null 2>&1; then
            (cd / && runuser -u postgres -- psql -v ON_ERROR_STOP=1 -tAc "$1")
        else
            (cd / && su -s /bin/sh postgres -c 'psql -v ON_ERROR_STOP=1 -tAc "$1"' -- _ "$1")
        fi
    else
        load_postgres_path >/dev/null 2>&1 || true
        psql -v ON_ERROR_STOP=1 -d postgres -tAc "$1"
    fi
}

configure_server_postgres() {
    load_uv_path
    run_echo "set database in data/server/server_config.yaml to $POSTGRES_DATABASE_URL"
    if (cd "$REPO_ROOT" && CONSORTIUM_DB_URL="$POSTGRES_DATABASE_URL" uv run --no-project --with ruamel.yaml \
        python scripts/set_config_values.py data/server/server_config.yaml server.database.url=CONSORTIUM_DB_URL); then
        ok "configured data/server/server_config.yaml to use PostgreSQL"
        return 0
    fi
    fail "could not update data/server/server_config.yaml"
    note "Set \"server.database.url\" to \"$POSTGRES_DATABASE_URL\" in data/server/server_config.yaml manually."
    return 1
}

setup_postgres_database() {
    heading 'Setting up PostgreSQL database'
    load_postgres_path >/dev/null 2>&1 || true
    if ! command -v psql >/dev/null 2>&1; then
        fail 'psql is not available on PATH, skipping database setup'
        return 1
    fi

    role_exists=$(run_psql_admin "SELECT 1 FROM pg_roles WHERE rolname = 'consortium'" 2>/dev/null || printf '')
    if [ "$role_exists" != "1" ]; then
        run_echo "CREATE ROLE consortium WITH LOGIN PASSWORD 'consortium';"
        if ! run_psql_admin "CREATE ROLE consortium WITH LOGIN PASSWORD 'consortium';"; then
            fail "failed to create PostgreSQL role 'consortium'"
            return 1
        fi
        ok "created PostgreSQL role 'consortium'"
    else
        ok "PostgreSQL role 'consortium' already exists"
    fi

    db_exists=$(run_psql_admin "SELECT 1 FROM pg_database WHERE datname = 'consortium'" 2>/dev/null || printf '')
    if [ "$db_exists" != "1" ]; then
        run_echo "CREATE DATABASE consortium OWNER consortium;"
        if ! run_psql_admin "CREATE DATABASE consortium OWNER consortium;"; then
            fail "failed to create PostgreSQL database 'consortium'"
            return 1
        fi
        ok "created PostgreSQL database 'consortium'"
    else
        ok "PostgreSQL database 'consortium' already exists"
    fi

    configure_server_postgres || return 1
    return 0
}

# creates the ADMIN account 'admin' with a generated password in the database the server
# configuration names, then saves the credentials in the client configuration so the
# client logs in without further setup
setup_admin_account() {
    heading 'Creating the administrator account'
    load_uv_path
    if ! command -v uv >/dev/null 2>&1; then
        fail 'uv is not available on PATH, skipping account creation'
        return 1
    fi
    if (cd "$REPO_ROOT" && uv run consortium.py account show admin >/dev/null 2>&1); then
        ok "the account 'admin' already exists, nothing was changed"
        note 'To set a new password: uv run consortium.py account passwd admin'
        return 0
    fi
    if ! password=$(cd "$REPO_ROOT" && uv run python -c 'import secrets; print(secrets.token_urlsafe(18))') || [ -z "$password" ]; then
        fail 'could not generate a password'
        return 1
    fi
    run_echo 'uv run consortium.py account create admin --role ADMIN --password'
    if ! (cd "$REPO_ROOT" && printf '%s\n' "$password" | uv run consortium.py account create admin --role ADMIN --password); then
        fail "could not create the account 'admin'"
        return 1
    fi
    run_echo 'save the credentials in data/client/client_config.yaml'
    if ! (cd "$REPO_ROOT" && CONSORTIUM_ADMIN_USERNAME=admin CONSORTIUM_ADMIN_PASSWORD="$password" uv run --no-project --with ruamel.yaml \
        python scripts/set_config_values.py data/client/client_config.yaml \
        connection.username=CONSORTIUM_ADMIN_USERNAME connection.password=CONSORTIUM_ADMIN_PASSWORD); then
        fail 'could not save the credentials in data/client/client_config.yaml'
        note 'The account was created; its password could not be saved. Reset it with:'
        note 'uv run consortium.py account passwd admin'
        return 1
    fi
    ok "created ADMIN account 'admin'; its password is saved in data/client/client_config.yaml"
    return 0
}

sync_dependencies() {
    heading 'Installing Consortium dependencies'
    load_uv_path
    if ! command -v uv >/dev/null 2>&1; then
        fail 'uv is not available on PATH, skipping dependency install'
        return 1
    fi
    run_echo "uv sync --all-packages"
    if (cd "$REPO_ROOT" && uv sync --all-packages); then
        ok 'dependencies installed'
        SYNC_DONE=1
        return 0
    fi
    fail 'uv sync failed'
    return 1
}

# ---------------------------------------------------------------------------
# entry point (wrapped in main so piped `curl | bash` buffers the full script)
# ---------------------------------------------------------------------------

main() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            -y | --yes) ASSUME_YES=1 ;;
            -c | --check-only) CHECK_ONLY=1 ;;
            --with-postgres) WITH_POSTGRES=1 ;;
            --skip-docker) SKIP_DOCKER=1 ;;
            --skip-sync) SKIP_SYNC=1 ;;
            --dir)
                [ "$#" -ge 2 ] || die "Option '--dir' requires a path argument."
                INSTALL_DIR="$2"
                shift
                ;;
            --dir=*)
                INSTALL_DIR="${1#--dir=}"
                [ -n "$INSTALL_DIR" ] || die "Option '--dir' requires a non-empty path."
                ;;
            -h | --help)
                usage
                exit 0
                ;;
            *)
                usage >&2
                die "Unknown option '$1'."
                ;;
        esac
        shift
    done

    printf '\n%sConsortium install (%s)%s\n' "$C_RESET" "$(uname -s)" "$C_RESET"
    detect_platform
    setup_sudo
    resolve_repo_root

    if [ "$NEEDS_CLONE" -eq 1 ]; then
        note "install target:  $REPO_ROOT (will prompt to clone)"
    else
        note "repository root: $REPO_ROOT"
    fi
    note "package manager: $PACKAGE_MANAGER"
    if [ "$WITH_POSTGRES" -eq 1 ]; then
        note "database mode:   PostgreSQL (--with-postgres)"
    else
        note "database mode:   SQLite (default; pass --with-postgres for PostgreSQL)"
    fi

    load_uv_path
    detect_all
    if [ "$PLATFORM" = "macos" ] && [ "$(status_of brew)" != "ok" ]; then
        note 'Homebrew is not bundled with macOS, so it is installed first'
    fi
    report

    if [ "$CHECK_ONLY" -eq 1 ]; then
        printf '\n'
        if [ "$(missing_count)" -eq 0 ]; then
            printf '%sAll prerequisites are present.%s\n' "$C_GREEN" "$C_RESET"
            exit 0
        fi
        printf '%sPrerequisites are missing, re-run without --check-only to install them.%s\n' "$C_YELLOW" "$C_RESET"
        exit 1
    fi

    if [ "$(missing_count)" -gt 0 ]; then
        if [ "$PLATFORM" = "linux" ]; then
            plan_linux
        else
            plan_macos
        fi

        heading 'Planned actions'
        if [ "$PLAN_COUNT" -eq 0 ]; then
            note 'nothing to do'
        else
            for command_line in "${PLAN_CMDS[@]}"; do
                note "$command_line"
            done
        fi

        if [ "$PLAN_COUNT" -gt 0 ]; then
            printf '\n'
            if ! confirm 'Install the missing prerequisites?'; then
                printf '\n%sNothing was installed.%s\n' "$C_YELLOW" "$C_RESET"
                exit 1
            fi
            run_plan
        fi

        load_uv_path
        load_postgres_path >/dev/null 2>&1 || true
        detect_all
        heading 'Re-checking'
        for key in $REQUIREMENTS; do
            if [ "$(status_of "$key")" = "ok" ]; then
                printf '  %s[ ok ]%s %-16s %s\n' "$C_GREEN" "$C_RESET" "$(label_of "$key")" "$(detail_of "$key")"
            else
                printf '  %s[miss]%s %-16s %s\n' "$C_YELLOW" "$C_RESET" "$(label_of "$key")" "$(detail_of "$key")"
            fi
        done
    fi

    still_missing=""
    for key in $REQUIREMENTS; do
        [ "$key" = "dockerd" ] && continue
        [ "$key" = "postgresd" ] && continue
        [ "$(status_of "$key")" = "ok" ] || still_missing="$still_missing $key"
    done
    still_missing=${still_missing# }

    if [ -n "$still_missing" ]; then
        heading 'Result'
        fail 'some prerequisites are still missing:'
        for key in $still_missing; do
            note "- $(label_of "$key"): $(detail_of "$key")"
        done
        note 'A tool installed just now may only appear on PATH in a new shell. Open a new'
        note 'shell and run this script again to confirm before installing by hand.'
        exit 1
    fi

    if [ "$NEEDS_CLONE" -eq 1 ]; then
        printf '\n'
        if ! confirm "Clone Consortium from $REPO_URL into $REPO_ROOT?"; then
            printf '\n%sRepository clone declined.%s\n' "$C_YELLOW" "$C_RESET"
            exit 1
        fi
        clone_repository || exit 1
    fi

    if [ "$SKIP_SYNC" -eq 0 ]; then
        printf '\n'
        if confirm "Run 'uv sync --all-packages' in $REPO_ROOT now?"; then
            sync_dependencies || exit 1
        else
            note "skipped, run 'uv sync --all-packages' before starting the server"
        fi
    fi

    DATABASE_READY=0
    if [ "$WITH_POSTGRES" -eq 1 ]; then
        if [ "$(status_of postgresd)" = "ok" ]; then
            printf '\n'
            if confirm "Create PostgreSQL role/database 'consortium' and configure data/server/server_config.yaml?"; then
                if setup_postgres_database; then
                    DATABASE_READY=1
                else
                    note "skipped PostgreSQL setup; create role/database 'consortium' manually or update data/server/server_config.yaml"
                fi
            else
                note "skipped, create PostgreSQL role/database 'consortium' and update data/server/server_config.yaml before starting the server"
            fi
        fi
    else
        DATABASE_READY=1
    fi

    if [ "$DATABASE_READY" -eq 1 ] && [ "$SYNC_DONE" -eq 0 ] && [ ! -d "$REPO_ROOT/.venv" ]; then
        printf '\n'
        note 'No ADMIN account was created, because the dependencies are not installed yet.'
        note "Run 'uv sync --all-packages', then create one with:"
        note 'uv run consortium.py account create <username> --role ADMIN'
    elif [ "$DATABASE_READY" -eq 1 ]; then
        printf '\n'
        if confirm "Create an ADMIN account 'admin' and save its credentials in data/client/client_config.yaml?"; then
            setup_admin_account || true
        else
            note "skipped, create an account with: uv run consortium.py account create <username> --role ADMIN"
        fi
    fi

    heading 'Result'
    ok 'all prerequisites are installed'
    if [ "$WITH_POSTGRES" -eq 1 ] && [ "$(status_of postgresd)" != "ok" ]; then
        miss "the PostgreSQL service is $(detail_of postgresd)"
        if [ "$PLATFORM" = "macos" ]; then
            note 'Start it with: brew services start postgresql@18'
        else
            note 'Start it with: sudo systemctl start postgresql'
        fi
        note 'Re-run this script with --with-postgres once PostgreSQL is running to provision'
        note 'the database, configure data/server/server_config.yaml, and create an admin account.'
    fi
    if [ "$SKIP_DOCKER" -eq 0 ] && [ "$(status_of dockerd)" != "ok" ]; then
        miss "the Docker engine is $(detail_of dockerd)"
        if [ "$PLATFORM" = "macos" ]; then
            note 'Start Docker Desktop (open -a Docker) before using an agent generator that'
            note 'compiles its payload in a container. Everything else runs without it.'
        else
            note 'Start it with: sudo systemctl start docker'
            if [ "$(id -u)" -ne 0 ]; then
                note "To use Docker without sudo: sudo usermod -aG docker ${USER:-$(id -un)}, then log out and"
                note 'back in.'
            fi
            note 'Only agent generators that compile their payload in a container need the engine,'
            note 'everything else runs without it.'
        fi
    fi
    if ! PATH="$ORIGINAL_PATH" command -v uv >/dev/null 2>&1; then
        note 'uv is not on the PATH of this shell yet. Open a new shell, or run:'
        note "export PATH=\"$(dirname "$(command -v uv)"):\$PATH\""
    fi
    if [ "$REPO_ROOT" != "$PWD" ]; then
        note "Enter the repository with: cd \"$REPO_ROOT\""
    fi
    note 'Start the server with: uv run consortium.py server'
    note 'Connect the client with: uv run consortium.py client'
    exit 0
}

main "$@"
