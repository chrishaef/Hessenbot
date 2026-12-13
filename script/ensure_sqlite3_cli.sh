#!/bin/bash
# Ensure the sqlite3 CLI (Debian/Raspberry Pi OS apt package: sqlite3).
# Sourced by update.sh. Idempotent; never prompts; never hangs forever; never aborts the caller.
#
# Uses SUDO from the caller when set (non-root update.sh); empty means already root.
# With SUDO: always `sudo -n` so a password prompt cannot stall the update (e.g. meshbot).

ensure_sqlite3_cli() {
    if command -v sqlite3 >/dev/null 2>&1; then
        echo "sqlite3 present: $(command -v sqlite3)"
        return 0
    fi

    echo ">> sqlite3 missing — installing apt package sqlite3"
    local apt_rc=0
    local -a cmd=()

    # Cap wall time when GNU timeout is available (stuck lock/mirror).
    if command -v timeout >/dev/null 2>&1; then
        cmd+=(timeout 120)
    fi

    if [[ -n "${SUDO:-}" ]]; then
        # -n: fail immediately instead of prompting for a password.
        cmd+=("$SUDO" -n env DEBIAN_FRONTEND=noninteractive)
    else
        cmd+=(env DEBIAN_FRONTEND=noninteractive)
    fi

    # Align with wizard apt_run: noninteractive, keep local conffiles, bounded lock wait.
    cmd+=(
        apt-get -y
        -o DPkg::Lock::Timeout=60
        -o Acquire::Retries=2
        -o Acquire::http::Timeout=30
        -o Dpkg::Options::=--force-confdef
        -o Dpkg::Options::=--force-confold
        --no-install-recommends
        install sqlite3
    )

    "${cmd[@]}" || apt_rc=$?

    if [[ $apt_rc -eq 0 ]] && command -v sqlite3 >/dev/null 2>&1; then
        echo "sqlite3 installed."
        return 0
    fi
    echo "WARN: could not install sqlite3 (non-fatal)."
    return 0
}
