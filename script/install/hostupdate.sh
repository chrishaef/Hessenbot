#!/usr/bin/env bash
# Hessenbot: run update.sh from Admin CP (works with NoNewPrivileges).
#
#   sudo bash script/install/hostupdate.sh install-helper --user NAME --repo /path/to/Hessenbot
#   sudo bash script/install/hostupdate.sh uninstall-helper
#   sudo bash script/install/hostupdate.sh apply-request   (systemd oneshot)
#
# Web admin: bot user writes "update <nonce>" into the request dir; a root path
# unit runs this helper, which executes update.sh outside mesh_bot.service so
# stopping the bot does not kill the update. Live log + status under RESULT_DIR.
#
# Trust boundary: the request dir belongs to the bot user, so the helper reads exactly one thing from it, the request
# file. The repo pointer lives in /etc/hessenbot and the lock in the root-owned result dir. Before update.sh runs as
# root, the helper checks that the bot user cannot replace or rewrite it (see repo_trusted).
set -Eeuo pipefail

HB_USER="${HB_USER:-meshbot}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
HELPER="${HB_HOSTUPDATE_HELPER:-/usr/local/sbin/hessenbot-hostupdate}"
REQUEST_DIR="${HB_HOSTUPDATE_REQUEST_DIR:-/var/lib/hessenbot-hostupdate}"
RESULT_DIR="${HB_HOSTUPDATE_RESULT_DIR:-/run/hessenbot-hostupdate}"
REPO_FILE="${HB_HOSTUPDATE_REPO_FILE:-/etc/hessenbot/hostupdate.repo}"
LOCK_FILE="${HB_HOSTUPDATE_LOCK_FILE:-$RESULT_DIR/lock}"
PATH_UNIT="$SYSTEMD_DIR/hessenbot-hostupdate.path"
SERVICE_UNIT="$SYSTEMD_DIR/hessenbot-hostupdate.service"

say() { printf '%s\n' "$*" >&2; }
die() { say "FEHLER: $*"; exit 1; }
have_systemd() {
    [[ "${HB_SKIP_SYSTEMCTL:-0}" != "1" ]] \
        && command -v systemctl >/dev/null 2>&1 \
        && [[ -d /run/systemd/system ]]
}

install_helper_copy() {
    local src
    src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/hostupdate.sh"
    install -d "$(dirname "$HELPER")"
    install -m 755 "$src" "$HELPER"
}

json_escape() {
    local s="$1"
    s="${s//\\/\\\\}"
    s="${s//\"/\\\"}"
    s="${s//$'\n'/\\n}"
    s="${s//$'\r'/}"
    printf '%s' "$s"
}

write_status() {
    local action="$1" nonce="$2" ok="$3" state="$4" message="$5" exit_code="${6:-}"
    local tmp msg
    mkdir -p "$RESULT_DIR"
    chmod 755 "$RESULT_DIR" 2>/dev/null || true
    msg="$(json_escape "$message")"
    tmp="$(mktemp "$RESULT_DIR/.status.XXXXXX")"
    if [[ -n "$exit_code" ]]; then
        printf '{"action":"%s","nonce":"%s","ok":%s,"state":"%s","message":"%s","exit_code":%s}\n' \
            "$action" "$nonce" "$ok" "$state" "$msg" "$exit_code" >"$tmp"
    else
        printf '{"action":"%s","nonce":"%s","ok":%s,"state":"%s","message":"%s"}\n' \
            "$action" "$nonce" "$ok" "$state" "$msg" >"$tmp"
    fi
    chmod 644 "$tmp"
    mv -f "$tmp" "$RESULT_DIR/status"
}

# --- Trust checks -----------------------------------------------------------------------------------------------
# TRUST_PATH is the offending path, TRUST_REASON says what is wrong, TRUST_KIND is symlink|owner|mode|path,
# TRUST_FIX is the command for root.
TRUST_PATH=""
TRUST_REASON=""
TRUST_KIND=""
TRUST_FIX=""

# owner_trusted UID: root. With HB_ALLOW_NONROOT=1 (tests; systemd never sets it) also the invoking user.
owner_trusted() {
    [[ "$1" == "0" ]] && return 0
    [[ "${HB_ALLOW_NONROOT:-0}" == "1" && "$1" == "$(id -u)" ]]
}

# path_trusted PATH: PATH is no symlink, belongs to root and is not writable by group or others.
# A sticky directory (/tmp) passes: only the owner of an entry can replace it there, and that entry is checked itself.
path_trusted() {
    local p="$1" uid="" mode="" owner=""
    TRUST_PATH="$p" TRUST_REASON="" TRUST_KIND="" TRUST_FIX=""
    if [[ -L "$p" ]]; then
        TRUST_KIND="symlink"
        TRUST_REASON="$p ist ein symbolischer Link"
        TRUST_FIX="den Link durch die echte Datei bzw. das echte Verzeichnis ersetzen"
        return 1
    fi
    if ! read -r uid mode owner < <(stat -c '%u %a %U' -- "$p" 2>/dev/null); then
        TRUST_KIND="path"
        TRUST_REASON="$p fehlt oder ist nicht lesbar"
        TRUST_FIX="bash $HELPER install-helper --user $HB_USER --repo <Pfad zum Hessenbot>"
        return 1
    fi
    if ! owner_trusted "$uid"; then
        TRUST_KIND="owner"
        TRUST_REASON="$p gehört '$owner' und nicht root, der Besitzer kann den Inhalt ändern"
        TRUST_FIX="chown root:root $p"
        return 1
    fi
    if (((8#$mode & 8#022) != 0)) && ! { [[ -d "$p" ]] && (((8#$mode & 8#1000) != 0)); }; then
        TRUST_KIND="mode"
        TRUST_REASON="$p ist für Gruppe oder andere schreibbar (Modus $mode)"
        TRUST_FIX="chmod go-w $p"
        return 1
    fi
    return 0
}

# chain_trusted DIR: DIR and every directory above it up to / pass path_trusted.
chain_trusted() {
    local d="$1"
    [[ "$d" == /* ]] || {
        TRUST_PATH="$d"
        TRUST_KIND="path"
        TRUST_REASON="Pfad '$d' ist nicht absolut"
        TRUST_FIX="bash $HELPER install-helper --user $HB_USER --repo <Pfad zum Hessenbot>"
        return 1
    }
    while :; do
        path_trusted "$d" || return 1
        [[ "$d" == "/" ]] && return 0
        d="$(dirname "$d")"
    done
}

# first_untrusted PATH...: first entry at or below the given paths that belongs to somebody else or is writable by
# group or others (for a link only the owner counts). Links are not followed. Fails when the scan itself fails.
first_untrusted() {
    local -a other=(! -uid 0)
    if [[ "${HB_ALLOW_NONROOT:-0}" == "1" ]]; then other+=(! -uid "$(id -u)"); fi
    find -P "$@" \( \( "${other[@]}" \) -o \( ! -type l -perm /022 \) \) -print -quit 2>/dev/null
}

# What update.sh runs or feeds to an interpreter as root: git (hooks, config, refs), the venv (python, pip),
# the installer and helper scripts, the Python modules, the package list and the config template.
CODE_PATHS=(.git venv script etc modules requirements.txt config.template)

# repo_trusted REPO SCRIPT [BOT_USER]: nothing that the update runs as root can be changed by anybody but root.
# Checked: the path from REPO up to /, the update script, and everything below CODE_PATHS.
# data/, logs/ and config.ini belong to the bot user and are not part of the check.
repo_trusted() {
    local repo="$1" script="$2" bot_user="${3:-$HB_USER}" real rel p ok=1
    local -a code=()
    TRUST_PATH="$repo"
    if [[ "$repo" != /* ]]; then
        TRUST_KIND="path"
        TRUST_REASON="Repo-Pfad '$repo' ist nicht absolut"
        TRUST_FIX="bash $HELPER install-helper --user $bot_user --repo <Pfad zum Hessenbot>"
        return 1
    fi
    real="$(realpath -e -- "$repo" 2>/dev/null || true)"
    if [[ "$real" != "$repo" ]]; then
        TRUST_KIND="path"
        TRUST_REASON="Repo-Pfad $repo fehlt oder führt über symbolische Links"
        TRUST_FIX="bash $HELPER install-helper --user $bot_user --repo ${real:-<Pfad zum Hessenbot>}"
        return 1
    fi
    if ! chain_trusted "$repo"; then
        ok=0
    elif [[ "$(dirname "$script")" != "$repo" ]] && ! chain_trusted "$(dirname "$script")"; then
        ok=0
    elif ! path_trusted "$script"; then
        ok=0
    else
        for rel in "${CODE_PATHS[@]}"; do
            [[ -e "$repo/$rel" || -L "$repo/$rel" ]] || continue
            # A link here would hide its target from the scan below.
            if ! path_trusted "$repo/$rel"; then
                ok=0
                break
            fi
            code+=("$repo/$rel")
        done
        if ((ok)) && ((${#code[@]})); then
            if ! p="$(first_untrusted "${code[@]}")"; then
                ok=0
                TRUST_PATH="$repo" TRUST_KIND="path"
                TRUST_REASON="der Code unter $repo konnte nicht geprüft werden (find fehlgeschlagen)"
                TRUST_FIX="find $repo ! -user root"
            elif [[ -n "$p" ]]; then
                ok=0
                if [[ -L "$p" ]]; then
                    TRUST_PATH="$p" TRUST_KIND="owner"
                    TRUST_REASON="der symbolische Link $p gehört nicht root"
                elif path_trusted "$p"; then
                    # a sticky world-writable directory: fine above the tree, not inside the code
                    TRUST_PATH="$p" TRUST_KIND="mode"
                    TRUST_REASON="$p ist für Gruppe oder andere schreibbar"
                    TRUST_FIX="chmod go-w $p"
                fi
            fi
        fi
    fi
    ((ok)) && return 0
    # Inside the code tree the usual cause is a tree that belongs to the bot user: give the fix for the whole tree.
    p="$TRUST_PATH"
    if [[ "$p" == "$repo" || "$p" == "$repo/"* ]]; then
        if [[ "$TRUST_KIND" == "owner" ]]; then
            TRUST_FIX="chown -R root:root $repo && bash $repo/etc/set-permissions.sh $bot_user $repo"
        elif [[ "$TRUST_KIND" == "mode" && "$p" != "$repo" && "$p" != "$script" ]]; then
            rel="${p#"$repo"/}"
            TRUST_FIX="chmod -R go-w $repo/${rel%%/*}"
        fi
    fi
    return 1
}

# write_repo_pointer REPO: pointer in a root-owned directory (default /etc/hessenbot), never in the request dir.
write_repo_pointer() {
    local repo="$1" dir tmp
    dir="$(dirname "$REPO_FILE")"
    [[ -d "$dir" ]] || install -d -m 755 "$dir"
    if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then chown root:root "$dir"; fi
    chmod go-w "$dir"
    tmp="$(mktemp "$dir/.hostupdate.repo.XXXXXX")"
    printf '%s\n' "$repo" >"$tmp"
    chmod 644 "$tmp"
    if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then chown root:root "$tmp"; fi
    mv -f "$tmp" "$REPO_FILE"
}

cmd_install_helper() {
    local user="$HB_USER" repo="" a
    while (($#)); do
        a="$1"
        case "$a" in
            --user) [[ $# -ge 2 ]] || die "--user braucht einen Namen."; user="$2"; shift ;;
            --repo) [[ $# -ge 2 ]] || die "--repo braucht einen Pfad."; repo="$2"; shift ;;
            *) die "Unbekannte Option: $a" ;;
        esac
        shift
    done
    [[ -n "$repo" ]] || die "--repo /pfad/zum/Hessenbot ist erforderlich."
    repo="$(cd "$repo" && pwd -P)" || die "Repo-Pfad ungültig: $repo"
    [[ -f "$repo/update.sh" ]] || die "update.sh fehlt in $repo"
    if [[ "${HB_SKIP_USER_CHECK:-0}" != "1" ]]; then
        id "$user" >/dev/null 2>&1 || die "Benutzer '$user' existiert nicht."
    fi
    install_helper_copy
    mkdir -p "$REQUEST_DIR"
    if [[ "${HB_SKIP_USER_CHECK:-0}" != "1" ]]; then
        chown "$user:$(id -gn "$user")" "$REQUEST_DIR"
    fi
    chmod 750 "$REQUEST_DIR"
    # Older versions kept the repo pointer and the lock inside the request dir, where the bot user could replace
    # them. Remove what is left there and write the pointer to its root-owned place.
    rm -rf -- "$REQUEST_DIR/repo" "$REQUEST_DIR/lock"
    write_repo_pointer "$repo"
    mkdir -p "$SYSTEMD_DIR"
    cat >"$PATH_UNIT" <<EOF
[Unit]
Description=Hessenbot: Update-Anfrage aus dem Web-Admin

[Path]
PathExists=$REQUEST_DIR/request

[Install]
WantedBy=multi-user.target
EOF
    cat >"$SERVICE_UNIT" <<EOF
[Unit]
Description=Hessenbot: update.sh (Root-Helper)

[Service]
Type=oneshot
TimeoutStartSec=0
RuntimeDirectory=hessenbot-hostupdate
RuntimeDirectoryPreserve=yes
ExecStart=/usr/bin/env bash $HELPER apply-request
EOF
    chmod 644 "$PATH_UNIT" "$SERVICE_UNIT"
    if have_systemd; then
        systemctl daemon-reload
        systemctl enable --now hessenbot-hostupdate.path
    fi
    say "Web-Admin Host-Update installiert (Benutzer $user, Repo $repo, Helper $HELPER)."
    # The code tree is never re-owned automatically: say what is wrong and how to fix it.
    if ! repo_trusted "$repo" "$repo/update.sh" "$user"; then
        say "WARNUNG: Der Update-Knopf im Admin CP wird Updates ablehnen: $TRUST_REASON."
        say "  Der Helfer führt update.sh als root aus und verweigert das, solange ein anderer Benutzer den Code ändern kann."
        say "  Beheben (als root): $TRUST_FIX"
        say "  Bis dahin Updates von Hand: sudo bash $repo/update.sh"
    fi
}

cmd_uninstall_helper() {
    if have_systemd; then
        systemctl disable --now hessenbot-hostupdate.path 2>/dev/null || true
    fi
    rm -f "$PATH_UNIT" "$SERVICE_UNIT" "$HELPER" "$REPO_FILE" "$LOCK_FILE"
    rm -rf -- "$REQUEST_DIR/repo" "$REQUEST_DIR/lock"
    rmdir "$REQUEST_DIR" 2>/dev/null || true
    rmdir "$(dirname "$REPO_FILE")" 2>/dev/null || true
    if have_systemd; then systemctl daemon-reload || true; fi
    say "Host-Update-Helper entfernt."
}

run_update_script() {
    local repo="$1" log="$2" script="$3"
    # Standard update.sh behaviour (additive config.ini merge + config_new.ini).
    # Do not pass --no-merge. Never print config.ini contents here.
    (
        cd "$repo"
        /usr/bin/env bash "$script"
    ) >"$log" 2>&1
}

# refuse NONCE: the update is not started; the status tells the administrator what to fix.
refuse() {
    local nonce="$1"
    say "Update abgelehnt: $TRUST_REASON. Als root ausführen: $TRUST_FIX"
    write_status update "$nonce" false "fail" "Update abgelehnt: $TRUST_REASON. Als root ausführen: $TRUST_FIX"
    exit 0
}

cmd_apply_request() {
    local req="$REQUEST_DIR/request" line action nonce repo script log exit_code=0 bot_user
    mkdir -p "$RESULT_DIR"
    chmod 755 "$RESULT_DIR" 2>/dev/null || true
    log="$RESULT_DIR/log"

    # The request dir belongs to the bot user. Only a regular file named "request" is read from it.
    if [[ -L "$req" ]]; then
        rm -f "$req"
        write_status "invalid" "" false "fail" "Ungueltige Anfrage"
        exit 0
    fi
    if [[ -e "$req" && ! -f "$req" ]]; then
        # Directory, FIFO, socket: remove it, otherwise PathExists= starts this unit again and again.
        rm -rf -- "$req" 2>/dev/null || true
        write_status "invalid" "" false "fail" "Ungueltige Anfrage"
        exit 0
    fi
    [[ -f "$req" ]] || exit 0
    line="$(head -c 64 "$req" | head -n1 | tr -d '\r')"
    rm -f "$req"
    action="${line%% *}"
    nonce="${line#* }"
    [[ "$nonce" != "$line" ]] || nonce=""
    if [[ "$action" != "update" || ! "$nonce" =~ ^[A-Za-z0-9]{1,32}$ ]]; then
        write_status "invalid" "" false "fail" "Ungueltige Anfrage"
        exit 0
    fi
    bot_user="$(stat -c '%U' -- "$REQUEST_DIR" 2>/dev/null || true)"
    [[ -n "$bot_user" && "$bot_user" != "UNKNOWN" && "$bot_user" != "root" ]] || bot_user="$HB_USER"

    # Single-flight: non-blocking flock; fail if another update holds the lock.
    # The lock lives in the root-owned result dir, so nobody can plant a link there.
    chain_trusted "$(dirname "$LOCK_FILE")" || refuse "$nonce"
    if [[ -L "$LOCK_FILE" ]]; then
        TRUST_REASON="$LOCK_FILE ist ein symbolischer Link"
        TRUST_FIX="rm $LOCK_FILE"
        refuse "$nonce"
    fi
    exec 9>"$LOCK_FILE"
    if ! flock -n 9; then
        write_status update "$nonce" false "fail" "Update laeuft bereits"
        exit 0
    fi

    if [[ -L "$REPO_FILE" || ! -f "$REPO_FILE" ]]; then
        write_status update "$nonce" false "fail" "Repo-Pfad fehlt (install-helper erneut ausfuehren)"
        exit 0
    fi
    chain_trusted "$(dirname "$REPO_FILE")" || refuse "$nonce"
    path_trusted "$REPO_FILE" || refuse "$nonce"
    repo="$(tr -d '\r\n' <"$REPO_FILE")"
    if [[ -z "$repo" || ! -d "$repo" || ! -f "$repo/update.sh" ]]; then
        write_status update "$nonce" false "fail" "Repo-Pfad ungueltig"
        exit 0
    fi
    script="${HB_HOSTUPDATE_SCRIPT:-$repo/update.sh}"
    if [[ ! -f "$script" ]]; then
        write_status update "$nonce" false "fail" "Repo-Pfad ungueltig"
        exit 0
    fi
    repo_trusted "$repo" "$script" "$bot_user" || refuse "$nonce"

    : >"$log"
    chmod 644 "$log" 2>/dev/null || true
    write_status update "$nonce" true "running" "Update gestartet"

    set +e
    run_update_script "$repo" "$log" "$script"
    exit_code=$?
    set -e

    if [[ "$exit_code" -eq 0 ]]; then
        write_status update "$nonce" true "ok" "Update beendet" "$exit_code"
    else
        write_status update "$nonce" false "fail" "Update fehlgeschlagen" "$exit_code"
    fi
}

main() {
    local cmd="${1:-}"
    shift || true
    case "$cmd" in
        install-helper | uninstall-helper | apply-request)
            [[ "${EUID:-$(id -u)}" -eq 0 || "${HB_ALLOW_NONROOT:-0}" == "1" ]] \
                || die "Root-Rechte erforderlich (sudo)."
            ;;
    esac
    case "$cmd" in
        install-helper) cmd_install_helper "$@" ;;
        uninstall-helper) cmd_uninstall_helper ;;
        apply-request) cmd_apply_request ;;
        *)
            say "Aufruf: sudo bash $0 install-helper --user NAME --repo PATH | uninstall-helper"
            exit 2
            ;;
    esac
}

main "$@"
