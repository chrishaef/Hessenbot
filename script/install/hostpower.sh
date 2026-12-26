#!/usr/bin/env bash
# Hessenbot: host poweroff helper for Admin CP (works with NoNewPrivileges).
#
#   sudo bash script/install/hostpower.sh install-helper [--user NAME]
#   sudo bash script/install/hostpower.sh uninstall-helper
#   sudo bash script/install/hostpower.sh apply-request   (systemd oneshot)
#
# Web admin: bot user writes "poweroff <nonce>" or "reboot <nonce>" into the
# request dir; a root path unit runs this helper and executes systemctl.
set -Eeuo pipefail

HB_USER="${HB_USER:-meshbot}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
HELPER="${HB_HOSTPOWER_HELPER:-/usr/local/sbin/hessenbot-hostpower}"
REQUEST_DIR="${HB_HOSTPOWER_REQUEST_DIR:-/var/lib/hessenbot-hostpower}"
RESULT_DIR="${HB_HOSTPOWER_RESULT_DIR:-/run/hessenbot-hostpower}"
PATH_UNIT="$SYSTEMD_DIR/hessenbot-hostpower.path"
SERVICE_UNIT="$SYSTEMD_DIR/hessenbot-hostpower.service"

say() { printf '%s\n' "$*" >&2; }
die() { say "FEHLER: $*"; exit 1; }
have_systemd() { command -v systemctl >/dev/null 2>&1; }

install_helper_copy() {
    local src
    src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/hostpower.sh"
    install -d "$(dirname "$HELPER")"
    install -m 755 "$src" "$HELPER"
}

write_result() {
    local action="$1" nonce="$2" ok="$3" message="$4" tmp
    mkdir -p "$RESULT_DIR"
    chmod 755 "$RESULT_DIR"
    tmp="$(mktemp "$RESULT_DIR/.result.XXXXXX")"
    # Escape quotes in message for JSON
    message="${message//\\/\\\\}"
    message="${message//\"/\\\"}"
    printf '{"action": "%s", "nonce": "%s", "ok": %s, "message": "%s"}\n' \
        "$action" "$nonce" "$ok" "$message" >"$tmp"
    chmod 644 "$tmp"
    mv -f "$tmp" "$RESULT_DIR/result"
}

cmd_install_helper() {
    local user="$HB_USER" a
    while (($#)); do
        a="$1"
        case "$a" in
            --user) [[ $# -ge 2 ]] || die "--user braucht einen Namen."; user="$2"; shift ;;
            *) die "Unbekannte Option: $a" ;;
        esac
        shift
    done
    if [[ "${HB_SKIP_USER_CHECK:-0}" != "1" ]]; then
        id "$user" >/dev/null 2>&1 || die "Benutzer '$user' existiert nicht."
    fi
    install_helper_copy
    mkdir -p "$REQUEST_DIR"
    if [[ "${HB_SKIP_USER_CHECK:-0}" != "1" ]]; then
        chown "$user:$(id -gn "$user")" "$REQUEST_DIR"
    fi
    chmod 750 "$REQUEST_DIR"
    mkdir -p "$SYSTEMD_DIR"
    cat >"$PATH_UNIT" <<EOF
[Unit]
Description=Hessenbot: Host-Poweroff-Anfrage aus dem Web-Admin

[Path]
PathExists=$REQUEST_DIR/request

[Install]
WantedBy=multi-user.target
EOF
    cat >"$SERVICE_UNIT" <<EOF
[Unit]
Description=Hessenbot: Host herunterfahren (Root-Helper)

[Service]
Type=oneshot
RuntimeDirectory=hessenbot-hostpower
RuntimeDirectoryPreserve=yes
ExecStart=/usr/bin/env bash $HELPER apply-request
EOF
    chmod 644 "$PATH_UNIT" "$SERVICE_UNIT"
    if have_systemd; then
        systemctl daemon-reload
        systemctl enable --now hessenbot-hostpower.path
    fi
    say "Web-Admin Host-Poweroff installiert (Benutzer $user, Helper $HELPER)."
}

cmd_uninstall_helper() {
    if have_systemd; then
        systemctl disable --now hessenbot-hostpower.path 2>/dev/null || true
    fi
    rm -f "$PATH_UNIT" "$SERVICE_UNIT" "$HELPER"
    rmdir "$REQUEST_DIR" 2>/dev/null || true
    if have_systemd; then systemctl daemon-reload || true; fi
    say "Host-Poweroff-Helper entfernt."
}

cmd_apply_request() {
    local req="$REQUEST_DIR/request" line action nonce
    if [[ -L "$req" ]]; then
        rm -f "$req"
        write_result "invalid" "" false "Ungueltige Anfrage"
        exit 0
    fi
    if [[ -e "$req" && ! -f "$req" ]]; then
        # Directory, FIFO, socket: remove it, otherwise PathExists= starts this unit again and again.
        rm -rf -- "$req" 2>/dev/null || true
        write_result "invalid" "" false "Ungueltige Anfrage"
        exit 0
    fi
    [[ -f "$req" ]] || exit 0
    line="$(head -c 64 "$req" | head -n1 | tr -d '\r')"
    rm -f "$req"
    action="${line%% *}"
    nonce="${line#* }"
    [[ "$nonce" != "$line" ]] || nonce=""
    if [[ ! "$nonce" =~ ^[A-Za-z0-9]{1,32}$ ]]; then
        write_result "invalid" "" false "Ungueltige Anfrage"
        exit 0
    fi
    case "$action" in
        poweroff)
            write_result poweroff "$nonce" true "Herunterfahren gestartet"
            if have_systemd; then
                systemctl poweroff
            else
                /sbin/poweroff || /sbin/shutdown -h now
            fi
            ;;
        reboot)
            write_result reboot "$nonce" true "Neustart gestartet"
            if have_systemd; then
                systemctl reboot
            else
                /sbin/reboot || /sbin/shutdown -r now
            fi
            ;;
        *)
            write_result "invalid" "" false "Ungueltige Anfrage"
            exit 0
            ;;
    esac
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
            say "Aufruf: sudo bash $0 install-helper [--user NAME] | uninstall-helper"
            exit 2
            ;;
    esac
}

main "$@"
