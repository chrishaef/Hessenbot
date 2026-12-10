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
set -Eeuo pipefail

HB_USER="${HB_USER:-meshbot}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
HELPER="${HB_HOSTUPDATE_HELPER:-/usr/local/sbin/hessenbot-hostupdate}"
REQUEST_DIR="${HB_HOSTUPDATE_REQUEST_DIR:-/var/lib/hessenbot-hostupdate}"
RESULT_DIR="${HB_HOSTUPDATE_RESULT_DIR:-/run/hessenbot-hostupdate}"
REPO_FILE="${HB_HOSTUPDATE_REPO_FILE:-$REQUEST_DIR/repo}"
LOCK_FILE="${HB_HOSTUPDATE_LOCK_FILE:-$REQUEST_DIR/lock}"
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
    repo="$(cd "$repo" && pwd)" || die "Repo-Pfad ungültig: $repo"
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
    # Root-owned repo pointer (bot must not rewrite the path).
    printf '%s\n' "$repo" >"$REPO_FILE"
    chown root:root "$REPO_FILE" 2>/dev/null || true
    chmod 644 "$REPO_FILE"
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
}

cmd_uninstall_helper() {
    if have_systemd; then
        systemctl disable --now hessenbot-hostupdate.path 2>/dev/null || true
    fi
    rm -f "$PATH_UNIT" "$SERVICE_UNIT" "$HELPER" "$REPO_FILE" "$LOCK_FILE"
    rmdir "$REQUEST_DIR" 2>/dev/null || true
    if have_systemd; then systemctl daemon-reload || true; fi
    say "Host-Update-Helper entfernt."
}

run_update_script() {
    local repo="$1" log="$2" script
    script="${HB_HOSTUPDATE_SCRIPT:-$repo/update.sh}"
    [[ -f "$script" ]] || {
        say "update script missing: $script"
        return 1
    }
    # Standard update.sh behaviour (additive config.ini merge + config_new.ini).
    # Do not pass --no-merge. Never print config.ini contents here.
    (
        cd "$repo"
        /usr/bin/env bash "$script"
    ) >"$log" 2>&1
}

cmd_apply_request() {
    local req="$REQUEST_DIR/request" line action nonce repo log exit_code=0
    mkdir -p "$RESULT_DIR"
    chmod 755 "$RESULT_DIR" 2>/dev/null || true
    log="$RESULT_DIR/log"

    if [[ -L "$req" ]]; then
        rm -f "$req"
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

    # Single-flight: non-blocking flock; fail if another update holds the lock.
    exec 9>"$LOCK_FILE"
    if ! flock -n 9; then
        write_status update "$nonce" false "fail" "Update laeuft bereits"
        exit 0
    fi

    if [[ ! -f "$REPO_FILE" ]]; then
        write_status update "$nonce" false "fail" "Repo-Pfad fehlt (install-helper erneut ausfuehren)"
        exit 0
    fi
    repo="$(tr -d '\r\n' <"$REPO_FILE")"
    if [[ -z "$repo" || ! -d "$repo" || ! -f "$repo/update.sh" ]]; then
        write_status update "$nonce" false "fail" "Repo-Pfad ungueltig"
        exit 0
    fi

    : >"$log"
    chmod 644 "$log" 2>/dev/null || true
    write_status update "$nonce" true "running" "Update gestartet"

    set +e
    run_update_script "$repo" "$log"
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
