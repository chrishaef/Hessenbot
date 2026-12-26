#!/bin/bash
# Update Hessenbot: stop systemd units, git pull, refresh venv deps, optional config merge, start units.
# Run from the repository root (same directory as this file). Use sudo if services run as root.
#
# Usage:
#   ./update.sh              full update
#   ./update.sh --no-merge skip script/configMerge.py

set -uo pipefail

cd "$(dirname "$0")"
REPO_ROOT=$(pwd)

DO_MERGE=1
for arg in "$@"; do
    if [[ "$arg" == "--no-merge" ]]; then
        DO_MERGE=0
    fi
done

# Prefer the service venv (werkzeug/Flask) over system python3.
if [[ -x "$REPO_ROOT/venv/bin/python" ]]; then
    HB_PYTHON="$REPO_ROOT/venv/bin/python"
elif [[ -x "$REPO_ROOT/venv/bin/python3" ]]; then
    HB_PYTHON="$REPO_ROOT/venv/bin/python3"
else
    HB_PYTHON="$(command -v python3 || true)"
fi
if [[ -z "$HB_PYTHON" ]]; then
    echo "ERROR: neither venv/bin/python nor python3 found."
    exit 1
fi

if [[ ${EUID:-0} -eq 0 ]]; then
    SUDO=""
else
    SUDO="sudo"
fi
SC="${SUDO} systemctl"

# reexec_if_updated OLD NEW [ARGS...]: after a pull that moved HEAD, hand over to the freshly pulled update.sh,
# so bash does not go on with a script whose file changed underneath it. HB_UPDATE_REEXEC stops a second hand-over.
reexec_if_updated() {
    local old="$1" new="$2"
    shift 2
    if [[ -n "${HB_UPDATE_REEXEC:-}" || "$old" == "$new" ]]; then
        return 0
    fi
    echo ">> update.sh: continuing with the freshly pulled version"
    export HB_UPDATE_REEXEC=1
    exec /bin/bash "$REPO_ROOT/update.sh" "$@"
}

# append_update_marker LINE: one line into logs/meshbot.log. logs/ belongs to the service user, so root writes
# there with the rights of that user and never through a link: a planted link must not lead root to another file.
append_update_marker() {
    local line="$1"
    if [[ -L logs || -L logs/meshbot.log ]]; then
        echo "WARN: logs/ or logs/meshbot.log is a symlink — update marker not written."
        return 0
    fi
    if [[ ${EUID:-0} -eq 0 ]] && id "$BOT_USER" >/dev/null 2>&1 && command -v runuser >/dev/null 2>&1; then
        chown -h "$BOT_USER" logs 2>/dev/null || true
        printf '%s\n' "$line" | runuser -u "$BOT_USER" -- sh -c 'cat >> logs/meshbot.log' 2>/dev/null \
            || echo "WARN: could not append update marker to logs/meshbot.log"
    else
        printf '%s\n' "$line" >> logs/meshbot.log 2>/dev/null \
            || echo "WARN: could not append update marker to logs/meshbot.log"
    fi
}

# pip_install_requirements: a venv that belongs to another user is updated with the rights of that user, so the
# build scripts of packages do not run as root.
pip_install_requirements() {
    local owner home
    owner="$(stat -c %U "$REPO_ROOT/venv" 2>/dev/null || true)"
    if [[ ${EUID:-0} -eq 0 && -n "$owner" && "$owner" != "root" && "$owner" != "UNKNOWN" ]] \
        && command -v runuser >/dev/null 2>&1; then
        echo "venv belongs to $owner — running pip as $owner."
        home="$(getent passwd "$owner" 2>/dev/null | cut -d: -f6)"
        runuser -u "$owner" -- env HOME="${home:-/nonexistent}" PIP_NO_CACHE_DIR=1 \
            "$REPO_ROOT/venv/bin/pip" install -U -r "$REPO_ROOT/requirements.txt"
        return
    fi
    (
        set -e
        # shellcheck source=/dev/null
        source "$REPO_ROOT/venv/bin/activate"
        pip install -U -r "$REPO_ROOT/requirements.txt"
    )
}

# Runtime units used by install.sh / Pi wizard
UNITS=(
    mesh_bot.service
)

echo "=============================================="
echo "  Hessenbot / MeshBot — Update"
echo "=============================================="
echo "Repository: $REPO_ROOT"
echo "Python:     $HB_PYTHON"
echo

# --- Stop (best-effort; ignore if unit not installed) ---
echo "----------------------------------------------"
echo "Stopping systemd units (if present)..."
echo "----------------------------------------------"
for svc in "${UNITS[@]}"; do
    if $SUDO systemctl cat "$svc" &>/dev/null; then
        if $SC is-active --quiet "$svc" 2>/dev/null || $SC is-failed --quiet "$svc" 2>/dev/null; then
            echo ">> Stopping $svc"
            $SC stop "$svc" || true
        else
            echo "   (inactive) $svc"
        fi
    else
        echo "   (not installed) $svc — skip"
    fi
done
# Legacy static HTML report units (pre-portal; ran the removed etc/report_generator5.py).
# A unit that already failed stays listed as "not-found failed" (system "degraded")
# even after its file is gone, so always reset-failed, not only when the file exists.
LEGACY_UNITS=(mesh_bot_reporting.timer mesh_bot_reporting.service)
for legacy in "${LEGACY_UNITS[@]}"; do
    if [[ -e "/etc/systemd/system/$legacy" ]] || $SUDO systemctl cat "$legacy" &>/dev/null; then
        echo ">> Removing legacy unit $legacy (replaced by Flask portal)"
        $SC disable --now "$legacy" 2>/dev/null || true
    fi
    $SUDO rm -f "/etc/systemd/system/$legacy" \
        "/etc/systemd/system/timers.target.wants/$legacy" \
        "/etc/systemd/system/multi-user.target.wants/$legacy"
done
$SC daemon-reload 2>/dev/null || true
$SC reset-failed "${LEGACY_UNITS[@]}" 2>/dev/null || true

echo
echo "----------------------------------------------"
echo "Git: pull latest"
echo "----------------------------------------------"
if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo "ERROR: Not a git repository."
    exit 1
fi

BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo main)
echo "Current branch: $BRANCH"
# After the hand-over to the pulled update.sh (reexec_if_updated) the "old" commit is the one from before the pull.
OLD_COMMIT=${HB_UPDATE_OLD_COMMIT:-$(git rev-parse --short HEAD 2>/dev/null || echo "?")}
OLD_DESCRIBE=${HB_UPDATE_OLD_DESCRIBE:-$(git describe --always --dirty 2>/dev/null || echo "$OLD_COMMIT")}

# logs/* is gitignored — leave meshbot.log / rotations in place so Statistik and
# continuous logging survive updates. Only warn if git somehow tracks a log path.
if git ls-files 'logs/meshbot.log*' 2>/dev/null | grep -q .; then
    echo "WARN: tracked files under logs/meshbot.log* — remove them from git; logs must stay local."
fi

# One-time: restore rotations parked by older update.sh versions in .local_backup.
if [[ -d logs/.local_backup ]]; then
    shopt -s nullglob
    for f in logs/.local_backup/meshbot.log.*; do
        [[ -e "$f" ]] || continue
        base=$(basename "$f")
        # Older script used basename.PID — strip trailing numeric suffix when present.
        if [[ "$base" =~ ^(meshbot\.log\.[0-9]{4}-[0-9]{2}-[0-9]{2})\.[0-9]+$ ]]; then
            orig="${BASH_REMATCH[1]}"
        else
            orig="$base"
        fi
        target="logs/${orig}"
        if [[ -e "$target" ]]; then
            echo ">> Skip restore $f (already have $target)"
        else
            mv -f "$f" "$target" && echo ">> Restored $target from .local_backup"
        fi
    done
    shopt -u nullglob
fi

if [[ -n "${HB_UPDATE_REEXEC:-}" ]]; then
    echo "Already pulled by the previous update.sh — continuing."
elif ! git pull --ff-only; then
    echo "WARN: git pull --ff-only failed (e.g. diverged history). Trying merge pull..."
    git pull || {
        echo "ERROR: git pull failed. Resolve manually, then re-run update.sh."
        exit 1
    }
fi

NEW_COMMIT=$(git rev-parse --short HEAD 2>/dev/null || echo "?")
export HB_UPDATE_OLD_COMMIT="$OLD_COMMIT" HB_UPDATE_OLD_DESCRIBE="$OLD_DESCRIBE"
reexec_if_updated "$OLD_COMMIT" "$NEW_COMMIT" "$@"
NEW_DESCRIBE=$(git describe --always --dirty 2>/dev/null || echo "$NEW_COMMIT")
NEW_SUBJECT=$(git log -1 --pretty=format:'%s' 2>/dev/null || echo "")
echo "Updated: ${OLD_DESCRIBE} → ${NEW_DESCRIBE} (${BRANCH})"

# Resolve the service user early — marker append / restore must not leave root-owned logs.
# HELPER_USER is the account the root helpers (update/poweroff/full gain, fail2ban list) take requests from:
# the user of mesh_bot.service, not the owner of the code tree.
BOT_USER="meshbot"
HELPER_USER=""
for svc in mesh_bot.service; do
    if $SUDO systemctl cat "$svc" &>/dev/null; then
        u=$($SUDO systemctl show "$svc" -p User --value 2>/dev/null || true)
        if [[ -n "$u" && "$u" != "0" ]]; then
            BOT_USER="$u"
            HELPER_USER="$u"
        else
            HELPER_USER="root"
        fi
        break
    fi
done
if [[ -z "$HELPER_USER" ]]; then
    HELPER_USER="$(stat -c %U "$REPO_ROOT")"
    echo "NOTE: mesh_bot.service not found — root helpers are set up for the owner of $REPO_ROOT ('$HELPER_USER')."
fi

# Append a durable marker into meshbot.log (same file the bot continues writing).
# If this runs via sudo, the file can become root-owned and the bot can no longer
# append — fix ownership immediately after writing.
[[ -L logs ]] || mkdir -p logs
_ts=$(date '+%Y-%m-%d %H:%M:%S')
_marker=$(printf '%s,000 |     INFO | System: update.sh finished branch=%s %s → %s' \
    "$_ts" "$BRANCH" "$OLD_COMMIT" "$NEW_COMMIT")
if [[ -n "$NEW_SUBJECT" ]]; then
    _marker+=" — ${NEW_SUBJECT}"
fi
append_update_marker "$_marker"
if id "$BOT_USER" >/dev/null 2>&1; then
    # -h / -P: never through a link in the bot-owned directory.
    $SUDO chown -hR "$BOT_USER:$BOT_USER" logs 2>/dev/null || \
        echo "WARN: could not chown logs/ to $BOT_USER after marker write"
    if [[ ! -L logs ]]; then
        $SUDO chmod 775 logs 2>/dev/null || true
        $SUDO find -P logs -type f -exec chmod 664 {} \; 2>/dev/null || true
    fi
else
    echo "WARN: service user '$BOT_USER' missing — logs/ ownership not adjusted yet"
fi

if [[ -f /usr/local/sbin/hessenbot-fullpower && -f script/install/fullpower.sh ]]; then
    echo
    echo ">> Refreshing root helper for the full-power profile (/usr/local/sbin/hessenbot-fullpower)"
    $SUDO bash script/install/fullpower.sh install-helper --user "$HELPER_USER" || echo "WARN: fullpower.sh install-helper failed (non-fatal)."
fi

if [[ -f script/install/hostpower.sh ]]; then
    echo
    echo ">> Installing/refreshing root helper for host poweroff (/usr/local/sbin/hessenbot-hostpower)"
    $SUDO bash script/install/hostpower.sh install-helper --user "$HELPER_USER" || echo "WARN: hostpower.sh install-helper failed (non-fatal)."
fi

if [[ -f script/install/hostupdate.sh ]]; then
    echo
    echo ">> Installing/refreshing root helper for Admin CP update (/usr/local/sbin/hessenbot-hostupdate)"
    $SUDO bash script/install/hostupdate.sh install-helper --user "$HELPER_USER" --repo "$REPO_ROOT" \
        || echo "WARN: hostupdate.sh install-helper failed (non-fatal)."
fi

if [[ -f script/install/fail2ban-webadmin.sh ]]; then
    echo
    echo ">> Installing/refreshing fail2ban jail for Admin login (hessenbot-webadmin)"
    $SUDO bash script/install/fail2ban-webadmin.sh install --repo "$REPO_ROOT" --user "$HELPER_USER" \
        || echo "WARN: fail2ban-webadmin.sh install failed (non-fatal)."
fi

echo
echo "----------------------------------------------"
echo "System package: sqlite3 CLI"
echo "----------------------------------------------"
# Mesh-Store backups / diagnostics need the sqlite3 binary (apt: sqlite3).
# Idempotent; never prompts (sudo -n); bounded lock/net timeouts; failures non-fatal.
# shellcheck source=script/ensure_sqlite3_cli.sh
source "$REPO_ROOT/script/ensure_sqlite3_cli.sh"
ensure_sqlite3_cli

echo
echo "----------------------------------------------"
echo "Python dependencies (venv)"
echo "----------------------------------------------"
if [[ -f "$REPO_ROOT/venv/bin/pip" ]]; then
    if ! pip_install_requirements; then
        echo "ERROR: pip install in venv failed."
        exit 1
    fi
    echo "pip install -r requirements.txt completed in venv."
else
    echo "No venv found at ./venv — skip pip (use install.sh or: python3 -m venv venv && ./venv/bin/pip install -r requirements.txt)."
fi

echo
echo "----------------------------------------------"
echo "Optional: custom scheduler module"
echo "----------------------------------------------"
if [[ ! -f modules/custom_scheduler.py ]] && [[ -f etc/custom_scheduler.template ]]; then
    cp -n etc/custom_scheduler.template modules/custom_scheduler.py && echo "Created modules/custom_scheduler.py from template (first time)."
fi

if [[ "$DO_MERGE" -eq 1 ]] && [[ -f script/configMerge.py ]]; then
    echo
    echo "----------------------------------------------"
    echo "Merging config (additive: config.template → config.ini)"
    echo "----------------------------------------------"
    # Additive merge into config.ini (existing values kept); also writes config_new.ini.
    # On failure config.ini is left untouched; details in ini_merge_log.txt.
    if ( cd "$REPO_ROOT" && "$HB_PYTHON" script/configMerge.py > ini_merge_log.txt 2>&1 ); then
        echo "Config merge finished — new keys added to config.ini; see ini_merge_log.txt / config_new.ini."
    else
        echo "WARN: config merge reported errors — config.ini unchanged; see ini_merge_log.txt"
    fi
else
    echo "Skipping config merge (--no-merge or script missing)."
fi

echo
echo "----------------------------------------------"
echo "Config backups: keep last 2 per kind, mode 600"
echo "----------------------------------------------"
# Idempotent: prune known backup patterns only (never config.ini / users.db / data/).
# Work files config_new.ini + ini_merge_log.txt are hardened, not deleted.
# Failures must not abort the update.
if ( cd "$REPO_ROOT" && PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}" \
        "$HB_PYTHON" -m modules.config_backup_prune ); then
    :
else
    echo "WARN: config backup prune exited unexpectedly — continuing."
fi

echo
echo "----------------------------------------------"
echo "Web-Admin: Bootstrap-Passwort hashen (falls Klartext)"
echo "----------------------------------------------"
# Idempotent: only plaintext [webAdmin] password → Werkzeug hash. Never aborts update.
# Env HESSENBOT_WEB_PASSWORD is not touched. Failures leave plaintext and only warn.
# Uses HB_PYTHON (venv) so werkzeug is available; module still soft-fails without it.
if ( cd "$REPO_ROOT" && PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}" \
        "$HB_PYTHON" -m modules.bootstrap_pw_migrate ); then
    :
else
    echo "WARN: bootstrap password migrate exited unexpectedly — config.ini left as-is."
fi

echo
echo "----------------------------------------------"
echo "Runtime permissions (data/, logs/)"
echo "----------------------------------------------"
echo "Service user: $BOT_USER"
if [[ -f "$REPO_ROOT/etc/set-permissions.sh" ]]; then
    # Non-interactive: update.sh must not hang on the "user missing?" prompt.
    # When already root, SUDO is empty — do not pass a bare "-E" (would be executed as a command).
    set_perm_ok=0
    if [[ -n "$SUDO" ]]; then
        if MESHBOT_NONINTERACTIVE=1 $SUDO -E bash "$REPO_ROOT/etc/set-permissions.sh" "$BOT_USER" "$REPO_ROOT"; then
            set_perm_ok=1
        fi
    else
        if MESHBOT_NONINTERACTIVE=1 bash "$REPO_ROOT/etc/set-permissions.sh" "$BOT_USER" "$REPO_ROOT"; then
            set_perm_ok=1
        fi
    fi
    if [[ "$set_perm_ok" -ne 1 ]]; then
        echo "WARN: set-permissions.sh failed (user $BOT_USER)."
        echo "       Fix manually: sudo bash $REPO_ROOT/etc/set-permissions.sh $BOT_USER $REPO_ROOT"
        echo "       Then: ls -la $REPO_ROOT/logs/meshbot.log && sudo systemctl restart mesh_bot"
    fi
else
    echo "WARN: etc/set-permissions.sh not found — fix manually:"
    echo "  sudo bash $REPO_ROOT/etc/set-permissions.sh $BOT_USER $REPO_ROOT"
fi

echo
echo "----------------------------------------------"
echo "Starting enabled units"
echo "----------------------------------------------"
for svc in "${UNITS[@]}"; do
    if $SUDO systemctl cat "$svc" &>/dev/null; then
        if $SC is-enabled --quiet "$svc" 2>/dev/null; then
            echo ">> Starting $svc"
            $SC start "$svc" || echo "WARN: start failed for $svc"
        else
            echo "   (disabled) $svc — not started"
        fi
    fi
done

echo
echo "=============================================="
echo "  Update finished."
echo "=============================================="
echo "Status examples:"
echo "  $SUDO systemctl status mesh_bot.service"
echo "  $SUDO journalctl -u mesh_bot.service -f"
exit 0
