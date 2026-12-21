#!/bin/sh
# LexScope bootstrap for Linux and macOS (POSIX sh). Part of the LexScope source ZIP.
#
# Prepares the private Python environment of an unpacked LexScope folder:
#   1. detects OS, architecture, free space and an existing uv (>= MIN_UV),
#   2. otherwise downloads the pinned portable uv archive from the official
#      astral-sh/uv GitHub release, checks its SHA-256 and unpacks it with tar
#      into data/bootstrap/uv/<version>/ inside the LexScope folder,
#   3. uses an existing Python >= 3.11 with SQLite FTS5, otherwise lets uv put
#      a managed Python into data/bootstrap/python/ (no bin links, no registry),
#   4. runs `uv sync --locked --no-dev` (basic profile: no extras),
#   5. prints the next command (the setup plan) without running it.
#
# No admin rights, no PATH or shell profile edits, no global configuration.
# Network: github.com (uv archive), and through uv only: PyPI (packages) and the
# python-build-standalone mirror used by uv (releases.astral.sh). No telemetry.
#
# Usage:  sh bootstrap/lexscope-bootstrap.sh [--check] [--offline] [--uv PATH]
#            [--uv-archive FILE] [--python PATH] [--release-tag TAG] [--dev-trust-key HEX]
#            [--target DIR] [--semantic] [--help]
#   --check          read-only: report what would be downloaded, change nothing
#   --offline        no network (UV_OFFLINE=1); needs a usable uv and Python
#   --uv PATH        use this uv binary
#   --uv-archive F   use this already downloaded pinned uv archive (SHA-256 checked)
#   --python PATH    use this Python interpreter (>= 3.11 with FTS5)
#   --target DIR     data directory for the next command (default: data beside an
#                    unpacked lexscope-<version> folder, else data inside it)
#   --semantic       also the optional extra qwen (numpy) for semantic search with
#                    the ready Qwen index (setup --semantic small); about 17 MB more.
#                    Without it, DIR/lexscope-config.json of an existing installation
#                    that chose semantic small turns it on (U07: a new code folder of an
#                    update keeps numpy); semantic_source in the output says which.
#
# Output: exactly one JSON object on stdout (schema lexscope-bootstrap-1);
# short progress lines on stderr; full tool output in data/bootstrap/bootstrap.log.
# Exit codes: 0 ok, 1 error (network, uv, I/O; see error.hint), 2 usage,
#   3 blocked (unsupported platform, no space, missing tool, no Python offline),
#   5 integrity (SHA-256 mismatch), 6 interrupted (run the same command again).
# Re-runnable: finished steps are reused, an interrupted download resumes.
#
# Created only inside the LexScope folder (uninstall: delete these two):
#   data/bootstrap/   uv binary, managed Python, uv cache, log, last.json
#   .venv/            project environment

UV_VERSION="0.13.7"
MIN_UV="0.13.0"
PYTHON_REQUEST="3.12"
RELEASE_TAG="v0.1.0-beta.3"
UV_BASE_URL="https://github.com/astral-sh/uv/releases/download"
# SHA-256 from https://github.com/astral-sh/uv/releases/download/0.13.7/sha256.sum
SHA_X86_64_LINUX_GNU="c5221ff41b7892bfc223543883600125f6a47fe845093e0f5bdff4f359196d83"
SHA_AARCH64_LINUX_GNU="71279f8d3c67241e807b9d8db872d1bf541579fb9f08b7d1eb1682196d1e57dc"
SHA_X86_64_LINUX_MUSL="287491da03f2a785c70fa75b13e1f849918c2f2b5415fe84876b8214eeb792f9"
SHA_AARCH64_LINUX_MUSL="2d3ec076a0c4c0e8250bb6418c44080828b544f1a3be0b6e46adf9fb6923de45"
SHA_X86_64_APPLE_DARWIN="20c47e4c1f630b8abaff8c291fa9b9aa300fef92c4fbff95adf198b55287cda7"
SHA_AARCH64_APPLE_DARWIN="81b811b57e4624df7ed3aac148e0359100d9962f3d9dce00aec533dc2e086731"
# Archive sizes in bytes (GitHub release metadata, same release).
SIZE_X86_64_LINUX_GNU=16671812
SIZE_AARCH64_LINUX_GNU=15896996
SIZE_X86_64_LINUX_MUSL=18396915
SIZE_AARCH64_LINUX_MUSL=16888574
SIZE_X86_64_APPLE_DARWIN=17026382
SIZE_AARCH64_APPLE_DARWIN=14347867
# Estimates for the plan (python-build-standalone 3.12 install_only_stripped,
# basic wheels from uv.lock); measured 2026-12-18, see BOOTSTRAP notes.
EST_PYTHON_BYTES=35000000
EST_PACKAGES_BYTES=10000000
MIN_FREE_BYTES=600000000
RECOMMENDED_FREE_BYTES=2500000000

CHECK=0
OFFLINE=0
GIVEN_UV=""
GIVEN_ARCHIVE=""
GIVEN_PY=""
DEV_KEY=""
TARGET=""
SEMANTIC=0

usage() {
    awk 'NR > 1 && /^#/ {sub(/^# ?/, ""); print; next} NR > 1 {exit}' "$0" >&2
}

say() { printf '%s\n' "lexscope-bootstrap: $*" >&2; }

while [ $# -gt 0 ]; do
    case "$1" in
        --check) CHECK=1 ;;
        --offline) OFFLINE=1 ;;
        --uv) shift; GIVEN_UV="${1-}" ;;
        --uv-archive) shift; GIVEN_ARCHIVE="${1-}" ;;
        --python) shift; GIVEN_PY="${1-}" ;;
        --release-tag) shift; RELEASE_TAG="${1-}" ;;
        --dev-trust-key) shift; DEV_KEY="${1-}" ;;
        --target) shift; TARGET="${1-}" ;;
        --semantic) SEMANTIC=1 ;;
        -h|--help) usage; exit 0 ;;
        *) BAD_ARG="$1"; break ;;
    esac
    shift
done

# ---------------------------------------------------------------- state
SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
ROOT=$(CDPATH='' cd -- "$SCRIPT_DIR/.." && pwd -P)
if [ -z "$TARGET" ]; then
    # B06: an unpacked release ZIP (lexscope-<version>) keeps its data beside it, so a
    # later version reuses the same installation; a checkout keeps data inside
    case "$(basename -- "$ROOT")" in
        lexscope-*) TARGET="$(dirname -- "$ROOT")/data" ;;
        *) TARGET="$ROOT/data" ;;
    esac
fi
# U07: an existing installation that chose semantic small keeps the qwen extra
SEMANTIC_SOURCE=""
if [ "$SEMANTIC" = 1 ]; then
    SEMANTIC_SOURCE=flag
elif [ -f "$TARGET/lexscope-config.json" ] && tr -d ' \t\r\n' < "$TARGET/lexscope-config.json" 2>/dev/null \
        | sed -n 's/.*"semantic":{\([^}]*\)}.*/\1/p' | grep -q '"choice":"small"'; then
    SEMANTIC=1
    SEMANTIC_SOURCE=config
fi
BOOT="$ROOT/data/bootstrap"
LOG="$BOOT/bootstrap.log"
STAGE="start"
OS=""
ARCH=""
LIBC=""
UV=""
UV_FOUND_VERSION=""
UV_SOURCE=""
PY=""
PY_VERSION=""
PY_SOURCE=""
VENV_PY=""
FREE_BYTES=""
DOWNLOADED=0
ACTIONS=""
CHILD=""
ERR_CODE=""
ERR_MSG=""
ERR_HINT=""
UV_ARCHIVE_BYTES=0

json_str() {
    if [ -z "${1-}" ]; then printf 'null'; return; fi
    printf '"%s"' "$(printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/	/\\t/g' | tr '\n' ' ')"
}

json_num() {
    if [ -z "${1-}" ]; then printf 'null'; else printf '%s' "$1"; fi
}

add_action() {
    if [ -z "$ACTIONS" ]; then ACTIONS=$(json_str "$1"); else ACTIONS="$ACTIONS, $(json_str "$1")"; fi
}

dir_bytes() {
    if [ -d "$1" ]; then du -sk "$1" 2>/dev/null | awk '{print $1 * 1024}'; fi
}

venv_python() {
    if [ -x "$ROOT/.venv/bin/python" ]; then printf '%s' "$ROOT/.venv/bin/python"; fi
}

emit() {
    # emit STATUS EXIT_CODE
    e_py=$(venv_python)
    if [ -n "$e_py" ] && [ "$1" = ok ]; then
        q_root=$(printf '%s' "$ROOT" | sed "s/'/'\\\\''/g")
        nkey="${DEV_KEY:-KLUCZ}"
        q_target=$(printf '%s' "$TARGET" | sed "s/'/'\\\\''/g")
        NEXT="cd '$q_root' && .venv/bin/python lexscope.py setup --dry-run --target '$q_target' --profile basic --release-tag $RELEASE_TAG --dev --dev-trust-key $nkey --non-interactive --json"
        NEXT_ARGV="$(json_str "$e_py"), \"lexscope.py\", \"setup\", \"--dry-run\", \"--target\", $(json_str "$TARGET"), \"--profile\", \"basic\", \"--release-tag\", $(json_str "$RELEASE_TAG"), \"--dev\", \"--dev-trust-key\", $(json_str "$nkey"), \"--non-interactive\", \"--json\""
    else
        NEXT=""
        NEXT_ARGV=""
    fi
    if [ -n "$DEV_KEY" ]; then complete=true; else complete=false; fi
    if [ -n "$ERR_CODE" ]; then
        err="{\"code\": $(json_str "$ERR_CODE"), \"message\": $(json_str "$ERR_MSG"), \"hint\": $(json_str "$ERR_HINT")}"
    else
        err="null"
    fi
    fts=null
    if [ -n "$PY" ]; then fts=true; fi
    out=$(cat <<EOF
{"schema": "lexscope-bootstrap-1", "status": $(json_str "$1"), "exit_code": $2, "stage": $(json_str "$STAGE"), "mode": $(json_str "$([ "$CHECK" = 1 ] && echo check || echo install)"), "offline": $([ "$OFFLINE" = 1 ] && echo true || echo false), "semantic": $([ "$SEMANTIC" = 1 ] && echo true || echo false), "semantic_source": $(json_str "$SEMANTIC_SOURCE"), "os": $(json_str "$OS"), "arch": $(json_str "$ARCH"), "libc": $(json_str "$LIBC"), "root": $(json_str "$ROOT"), "target": $(json_str "$TARGET"), "bootstrap_dir": $(json_str "$BOOT"), "uv": {"path": $(json_str "$UV"), "version": $(json_str "$UV_FOUND_VERSION"), "source": $(json_str "$UV_SOURCE"), "pinned_version": $(json_str "$UV_VERSION"), "min_version": $(json_str "$MIN_UV")}, "python": {"path": $(json_str "$PY"), "version": $(json_str "$PY_VERSION"), "source": $(json_str "$PY_SOURCE"), "fts5": $fts, "venv_python": $(json_str "$(venv_python)")}, "sizes": {"downloaded_bytes": $DOWNLOADED, "uv_archive_bytes": $(json_num "$UV_ARCHIVE_BYTES"), "estimated_python_bytes": $EST_PYTHON_BYTES, "estimated_packages_bytes": $EST_PACKAGES_BYTES, "free_bytes": $(json_num "$FREE_BYTES"), "recommended_free_bytes": $RECOMMENDED_FREE_BYTES, "bootstrap_dir_bytes": $(json_num "$(dir_bytes "$BOOT")"), "venv_bytes": $(json_num "$(dir_bytes "$ROOT/.venv")")}, "actions": [$ACTIONS], "created_paths": [$(json_str "$BOOT"), $(json_str "$ROOT/.venv")], "next_command": $(json_str "$NEXT"), "next_argv": [$NEXT_ARGV], "next_cwd": $(json_str "$ROOT"), "next_command_complete": $complete, "next_note": "Shows the setup plan only. Replace KLUCZ with the dev public key of the release; ask the user before running setup without --dry-run.", "log": $(json_str "$LOG"), "error": $err}
EOF
)
    printf '%s\n' "$out"
    if [ "$CHECK" = 0 ] && [ -d "$BOOT" ]; then printf '%s\n' "$out" > "$BOOT/last.json" 2>/dev/null; fi
}

fail() {
    # fail EXIT_CODE CODE MESSAGE HINT
    ERR_CODE="$2"
    ERR_MSG="$3"
    ERR_HINT="$4"
    say "error: $3"
    say "hint: $4"
    if [ "$1" = 6 ]; then emit interrupted "$1"; else emit error "$1"; fi
    exit "$1"
}

on_signal() {
    trap - INT TERM HUP
    if [ -n "$CHILD" ]; then kill "$CHILD" 2>/dev/null; fi
    fail 6 interrupted "Interrupted during stage $STAGE." "Run the same command again; finished steps are reused and the download resumes."
}
trap on_signal INT TERM HUP

if [ -n "${BAD_ARG-}" ]; then
    fail 2 usage "Unknown option: $BAD_ARG" "Run with --help to see the options."
fi
case "$DEV_KEY" in
    "") ;;
    *[!0-9a-fA-F]*) fail 2 usage "--dev-trust-key must be 64 hex characters." "Copy the key from the release description." ;;
    *) [ ${#DEV_KEY} -eq 64 ] || fail 2 usage "--dev-trust-key must be 64 hex characters." "Copy the key from the release description." ;;
esac
if [ -n "$GIVEN_UV" ] && [ ! -x "$GIVEN_UV" ]; then
    fail 2 usage "--uv does not point to an executable: $GIVEN_UV" "Give the full path of a uv binary or leave the option out."
fi
if [ -n "$GIVEN_ARCHIVE" ] && [ ! -f "$GIVEN_ARCHIVE" ]; then
    fail 2 usage "--uv-archive does not point to a file: $GIVEN_ARCHIVE" "Give the full path of the downloaded uv archive or leave the option out."
fi
if [ -n "$GIVEN_PY" ] && [ ! -x "$GIVEN_PY" ]; then
    fail 2 usage "--python does not point to an executable: $GIVEN_PY" "Give the full path of a Python 3.11+ interpreter or leave the option out."
fi

# Run a command in the background with output in the log and a heartbeat on stderr.
run_logged() {
    label="$1"
    shift
    printf '\n== %s: %s\n' "$label" "$*" >> "$LOG"
    "$@" >> "$LOG" 2>&1 &
    CHILD=$!
    waited=0
    while kill -0 "$CHILD" 2>/dev/null; do
        sleep 1
        waited=$((waited + 1))
        if [ $((waited % 15)) -eq 0 ]; then say "  ... $label still running (${waited} s)"; fi
    done
    wait "$CHILD"
    rc=$?
    CHILD=""
    return $rc
}

log_tail() {
    tail -n 5 "$LOG" 2>/dev/null | tr '\n' ' ' | cut -c1-400
}

version_ge() {
    # version_ge A B: A >= B (numeric x.y.z)
    printf '%s\n%s\n' "$2" "$1" | awk -F. '
        NR==1 {split($0, b, ".")}
        NR==2 {split($0, a, ".");
            for (i = 1; i <= 3; i++) {
                if (a[i] + 0 > b[i] + 0) {print "yes"; exit}
                if (a[i] + 0 < b[i] + 0) {print "no"; exit}
            }
            print "yes"}' | grep -q yes
}

uv_version_of() {
    "$1" --version 2>/dev/null | awk '{print $2}' | head -n 1
}

# ---------------------------------------------------------------- 1. detect
STAGE="detect"
say "stage 1/5: checking this computer"
if [ ! -f "$ROOT/lexscope.py" ] || [ ! -f "$ROOT/pyproject.toml" ] || [ ! -f "$ROOT/uv.lock" ]; then
    fail 3 not_lexscope_folder "The script is not inside an unpacked LexScope folder: $ROOT" "Unpack the whole LexScope ZIP and run bootstrap/lexscope-bootstrap.sh from it."
fi
case "$(uname -s)" in
    Linux) OS=linux ;;
    Darwin) OS=macos ;;
    *) fail 3 unsupported_os "Unsupported system: $(uname -s)" "Use Linux, macOS or Windows (bootstrap/lexscope-bootstrap.ps1)." ;;
esac
case "$(uname -m)" in
    x86_64|amd64) ARCH=x86_64 ;;
    aarch64|arm64) ARCH=aarch64 ;;
    *) fail 3 unsupported_arch "Unsupported processor: $(uname -m)" "LexScope bootstrap supports x86_64 and arm64 (aarch64)." ;;
esac
if [ "$OS" = macos ] && [ "$ARCH" = x86_64 ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = 1 ]; then
    ARCH=aarch64
fi
if [ "$OS" = linux ]; then
    if (ldd --version 2>&1 || true) | grep -qi musl; then LIBC=musl; else LIBC=gnu; fi
    TRIPLE="$ARCH-unknown-linux-$LIBC"
else
    TRIPLE="$ARCH-apple-darwin"
fi
key=$(printf '%s' "$TRIPLE" | sed -e 's/-unknown//' -e 's/-/_/g' | tr '[:lower:]' '[:upper:]')
eval "UV_SHA=\${SHA_$key-}"
eval "UV_SIZE=\${SIZE_$key-}"
FREE_BYTES=$(df -Pk "$ROOT" 2>/dev/null | awk 'NR==2 {print $4 * 1024}')
say "  system $OS $ARCH${LIBC:+ ($LIBC)}, free space $((${FREE_BYTES:-0} / 1000000)) MB"
if [ -n "$FREE_BYTES" ] && [ "$FREE_BYTES" -lt "$MIN_FREE_BYTES" ]; then
    fail 3 no_space "Only $((FREE_BYTES / 1000000)) MB free, the environment needs about $((MIN_FREE_BYTES / 1000000)) MB." "Free disk space or unpack LexScope on another disk, then run again."
fi

UV_DIR="$BOOT/uv/$UV_VERSION"
export UV_PYTHON_INSTALL_DIR="$BOOT/python"
export UV_PYTHON_BIN_DIR="$BOOT/python-bin"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$BOOT/cache}"
export UV_NO_MODIFY_PATH=1
export UV_PYTHON_INSTALL_REGISTRY=0
unset VIRTUAL_ENV UV_PROJECT_ENVIRONMENT CONDA_PREFIX 2>/dev/null
if [ "$OFFLINE" = 1 ]; then export UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never; fi

if [ "$CHECK" = 0 ]; then
    mkdir -p "$BOOT" || fail 1 io "Cannot create $BOOT." "Check that the LexScope folder is writable."
    printf '== lexscope-bootstrap %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$LOG"
fi

# ---------------------------------------------------------------- 2. uv
STAGE="uv"
say "stage 2/5: looking for uv"
pick_uv() {
    for cand in "$@"; do
        [ -n "$cand" ] && [ -x "$cand" ] || continue
        v=$(uv_version_of "$cand")
        if [ -n "$v" ] && version_ge "$v" "$MIN_UV"; then
            UV="$cand"
            UV_FOUND_VERSION="$v"
            return 0
        fi
    done
    return 1
}
if [ -n "$GIVEN_UV" ]; then
    pick_uv "$GIVEN_UV" || fail 3 uv_too_old "uv at $GIVEN_UV is older than $MIN_UV or does not run." "Give a newer uv or leave --uv out."
    UV_SOURCE=given
elif pick_uv "$UV_DIR/uv"; then
    UV_SOURCE=bootstrap
elif [ -z "$GIVEN_ARCHIVE" ] && pick_uv "$(command -v uv 2>/dev/null)" "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; then
    UV_SOURCE=existing
fi

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | awk '{print $1}'
    elif command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1" | awk '{print $1}'
    elif command -v openssl >/dev/null 2>&1; then openssl dgst -sha256 "$1" | awk '{print $NF}'
    else return 1; fi
}

file_bytes() {
    if [ -f "$1" ]; then wc -c < "$1" | tr -d ' '; else echo 0; fi
}

download() {
    # download URL FILE (resumes FILE)
    d_url="$1"
    d_out="$2"
    if command -v curl >/dev/null 2>&1; then
        set -- curl -fL --proto '=https' --tlsv1.2 --retry 3 --retry-delay 2 -C - -s -S -o "$d_out" "$d_url"
    elif command -v wget >/dev/null 2>&1; then
        set -- wget -q -c --https-only -O "$d_out" "$d_url"
    else
        return 127
    fi
    printf '\n== download: %s\n' "$*" >> "$LOG"
    "$@" >> "$LOG" 2>&1 &
    CHILD=$!
    ticks=0
    while kill -0 "$CHILD" 2>/dev/null; do
        sleep 1
        ticks=$((ticks + 1))
        if [ $((ticks % 3)) -eq 0 ]; then
            say "  downloaded $(($(file_bytes "$d_out") / 1000000)) of $((UV_SIZE / 1000000)) MB"
        fi
    done
    wait "$CHILD"
    d_rc=$?
    CHILD=""
    return $d_rc
}

if [ -z "$UV" ]; then
    if [ -z "$UV_SHA" ]; then
        fail 3 unsupported_platform "No usable uv and no pinned uv archive for $TRIPLE." "Install uv yourself and run again with --uv PATH."
    fi
    ARCHIVE="uv-$TRIPLE.tar.gz"
    URL="$UV_BASE_URL/$UV_VERSION/$ARCHIVE"
    UV_ARCHIVE_BYTES=$UV_SIZE
    if [ "$CHECK" = 1 ]; then
        add_action "download_uv"
        UV_SOURCE=planned_download
    elif [ "$OFFLINE" = 1 ] && [ -z "$GIVEN_ARCHIVE" ]; then
        fail 3 uv_missing_offline "No usable uv (>= $MIN_UV) and --offline forbids the download." "Run without --offline, or give --uv PATH or --uv-archive FILE ($ARCHIVE)."
    else
        mkdir -p "$BOOT/downloads" || fail 1 io "Cannot create $BOOT." "Check that the LexScope folder is writable."
        PART="$BOOT/downloads/$ARCHIVE.part"
        before=$(file_bytes "$PART")
        if [ "$before" -gt "$UV_SIZE" ]; then rm -f "$PART"; before=0; fi
        if [ -n "$GIVEN_ARCHIVE" ]; then
            say "  using the local uv archive $GIVEN_ARCHIVE"
            cp "$GIVEN_ARCHIVE" "$PART" || fail 1 io "Cannot copy $GIVEN_ARCHIVE." "Check the path given with --uv-archive."
            before=$(file_bytes "$PART")
        elif [ "$before" -lt "$UV_SIZE" ]; then
            say "  downloading uv $UV_VERSION ($((UV_SIZE / 1000000)) MB) from github.com"
            download "$URL" "$PART"
            rc=$?
            if [ $rc -eq 127 ]; then
                fail 3 no_downloader "Neither curl nor wget is available." "Install curl, or download $URL yourself and run again with --uv PATH after unpacking."
            fi
            if [ $rc -ne 0 ]; then
                DOWNLOADED=$(($(file_bytes "$PART") - before))
                fail 1 download_failed "Downloading $URL failed (exit $rc): $(log_tail)" "Check the internet connection or proxy and run the same command again; the download resumes."
            fi
        fi
        DOWNLOADED=$(($(file_bytes "$PART") - before))
        got=$(sha256_of "$PART") || fail 3 no_hash_tool "No sha256sum, shasum or openssl available." "Install one of them and run again."
        if [ "$got" != "$UV_SHA" ]; then
            rm -f "$PART"
            fail 5 sha256_mismatch "SHA-256 of $ARCHIVE is $got, expected $UV_SHA. The file was deleted." "Run again once; if it repeats, stop and report it (the download may be tampered with)."
        fi
        say "  SHA-256 ok"
        TMP="$BOOT/uv/.tmp-$$"
        rm -rf "$TMP"
        mkdir -p "$TMP" || fail 1 io "Cannot create $TMP." "Check that the LexScope folder is writable."
        if ! tar -xzf "$PART" -C "$TMP" >> "$LOG" 2>&1; then
            rm -rf "$TMP"
            fail 1 unpack_failed "tar could not unpack $ARCHIVE." "Run again; if it repeats, check free space."
        fi
        found=$(find "$TMP" -type f -name uv | head -n 1)
        if [ -z "$found" ]; then
            rm -rf "$TMP"
            fail 1 unpack_failed "The archive does not contain uv." "Report this; the pinned archive layout changed."
        fi
        mkdir -p "$UV_DIR.new"
        for f in uv uvx; do
            if [ -f "$(dirname "$found")/$f" ]; then cp "$(dirname "$found")/$f" "$UV_DIR.new/$f"; chmod 755 "$UV_DIR.new/$f"; fi
        done
        rm -rf "$UV_DIR" "$TMP"
        mv "$UV_DIR.new" "$UV_DIR" || fail 1 io "Cannot move uv into $UV_DIR." "Check that the LexScope folder is writable."
        rm -f "$PART"
        pick_uv "$UV_DIR/uv" || fail 1 uv_broken "The downloaded uv does not run: $(uv_version_of "$UV_DIR/uv")" "Check that the folder is not mounted noexec, or give another uv with --uv PATH."
        if [ -n "$GIVEN_ARCHIVE" ]; then UV_SOURCE=archive; add_action "unpack_uv"; else UV_SOURCE=downloaded; add_action "download_uv"; fi
    fi
else
    say "  using uv $UV_FOUND_VERSION ($UV_SOURCE): $UV"
fi

# ---------------------------------------------------------------- 3. Python
STAGE="python"
say "stage 3/5: looking for Python 3.11+ with SQLite FTS5"
FTS_CODE="import sqlite3, sys; sqlite3.connect(':memory:').execute('create virtual table t using fts5(x)'); print('%d.%d.%d' % sys.version_info[:3])"

check_python() {
    [ -n "$1" ] && [ -x "$1" ] || return 1
    v=$("$1" -I -c "$FTS_CODE" 2>/dev/null) || return 1
    version_ge "$v" "3.11.0" || return 1
    PY="$1"
    PY_VERSION="$v"
    return 0
}

find_python() {
    # find_python FLAGS...: ask uv for an interpreter, outside the project
    if [ -z "$UV" ]; then return 1; fi
    (cd "$SCRIPT_DIR" && "$UV" python find --no-project --no-python-downloads "$@" ">=3.11" 2>/dev/null) | head -n 1
}

if [ -n "$GIVEN_PY" ]; then
    check_python "$GIVEN_PY" || fail 3 python_unusable "$GIVEN_PY is not Python 3.11+ with SQLite FTS5." "Leave --python out to let uv provide a private Python."
    PY_SOURCE=given
elif [ "$CHECK" = 1 ] && [ -z "$UV" ]; then
    for cand in python3 python3.13 python3.12 python3.11; do
        if check_python "$(command -v "$cand" 2>/dev/null)"; then PY_SOURCE=system; break; fi
    done
elif check_python "$(find_python --managed-python)"; then
    PY_SOURCE=managed
else
    sys_py=$(find_python --no-managed-python --system)
    if check_python "$sys_py"; then PY_SOURCE=system; fi
fi

install_managed() {
    if [ "$OFFLINE" = 1 ]; then
        fail 3 python_missing_offline "No Python 3.11+ with FTS5 and --offline forbids downloading one." "Run without --offline, or give an interpreter with --python PATH."
    fi
    say "  installing a private Python $PYTHON_REQUEST (about $((EST_PYTHON_BYTES / 1000000)) MB) into data/bootstrap/python"
    if ! run_logged "python install" "$UV" python install "$PYTHON_REQUEST" --no-bin --no-registry --install-dir "$UV_PYTHON_INSTALL_DIR"; then
        fail 1 python_install_failed "uv could not install Python $PYTHON_REQUEST: $(log_tail)" "Check the internet connection or proxy and run the same command again."
    fi
    PY=""
    check_python "$(find_python --managed-python)" || fail 1 python_unusable "The private Python does not provide SQLite FTS5." "Report this together with $LOG."
    PY_SOURCE=managed
    add_action "install_python"
}

if [ -z "$PY" ]; then
    if [ "$CHECK" = 1 ]; then
        add_action "install_python"
        PY_SOURCE=planned_managed
    else
        install_managed
    fi
fi
if [ -n "$PY" ]; then say "  using Python $PY_VERSION ($PY_SOURCE): $PY"; fi

if [ "$CHECK" = 1 ]; then
    STAGE="check"
    add_action "sync_environment"
    say "check only: nothing was changed"
    emit check 0
    exit 0
fi

# ---------------------------------------------------------------- 4. sync
STAGE="sync"
say "stage 4/5: installing Python packages into .venv (basic profile, from uv.lock)"
mkdir -p "$BOOT"
sync_with() {
    if [ "$SEMANTIC" = 1 ]; then
        run_logged "uv sync" "$UV" sync --project "$ROOT" --locked --no-dev --no-build --no-python-downloads --python "$1" --extra qwen
    else
        run_logged "uv sync" "$UV" sync --project "$ROOT" --locked --no-dev --no-build --no-python-downloads --python "$1"
    fi
}
if ! sync_with "$PY"; then
    if [ "$PY_SOURCE" = system ] && [ "$OFFLINE" = 0 ]; then
        say "  the system Python did not work with the lock file, switching to a private Python"
        install_managed
        sync_with "$PY" || fail 1 sync_failed "uv sync failed: $(log_tail)" "Run the same command again; if it repeats, send $LOG."
    else
        if [ "$OFFLINE" = 1 ]; then
            fail 1 sync_failed "uv sync failed offline: $(log_tail)" "Packages are missing from the uv cache; run without --offline."
        fi
        fail 1 sync_failed "uv sync failed: $(log_tail)" "Check the internet connection or proxy and run the same command again; if it repeats, send $LOG."
    fi
fi
add_action "sync_environment"

# ---------------------------------------------------------------- 5. verify
STAGE="verify"
say "stage 5/5: checking the environment"
VENV_PY=$(venv_python)
if [ -z "$VENV_PY" ]; then
    fail 1 venv_missing "uv sync finished but .venv/bin/python is missing." "Run the same command again."
fi
if ! "$VENV_PY" -I -c "$FTS_CODE" >> "$LOG" 2>&1; then
    fail 1 venv_no_fts5 "The environment Python has no SQLite FTS5." "Delete .venv and run again; uv then uses the private Python."
fi
if ! (cd "$ROOT" && "$VENV_PY" -c "import mcp, cryptography" >> "$LOG" 2>&1); then
    fail 1 venv_incomplete "Packages mcp and cryptography do not import in .venv." "Run the same command again; if it repeats, send $LOG."
fi
if [ "$SEMANTIC" = 1 ] && ! (cd "$ROOT" && "$VENV_PY" -c "import numpy" >> "$LOG" 2>&1); then
    fail 1 venv_incomplete "Package numpy (extra qwen) does not import in .venv." "Run the same command again; if it repeats, send $LOG."
fi
STAGE="done"
say "ready. Next: show the setup plan (lexscope.py setup --dry-run), then ask the user."
emit ok 0
exit 0
