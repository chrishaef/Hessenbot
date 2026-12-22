#!/usr/bin/env bash
# Install or refresh fail2ban filter/jail/action for Hessenbot Admin login failures.
#
#   sudo bash script/install/fail2ban-webadmin.sh install [--repo /path/to/Hessenbot]
#   sudo bash script/install/fail2ban-webadmin.sh uninstall
#   sudo bash script/install/fail2ban-webadmin.sh status
#
# Idempotent. Ban action writes client IPs to logs/web_auth_deny.list (Flask enforces).
# Never uses iptables against cloudflared/loopback.
set -Eeuo pipefail

REPO_ROOT=""
FAIL2BAN_DIR="${FAIL2BAN_DIR:-/etc/fail2ban}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$SCRIPT_DIR/fail2ban"

say() { printf '%s\n' "$*" >&2; }
die() { say "FEHLER: $*"; exit 1; }

have_fail2ban() {
    command -v fail2ban-client >/dev/null 2>&1 && [[ -d "$FAIL2BAN_DIR" ]]
}

resolve_repo() {
    if [[ -n "$REPO_ROOT" ]]; then
        REPO_ROOT="$(cd "$REPO_ROOT" && pwd)"
        return
    fi
    REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
}

log_path() { printf '%s/logs/web_auth.log' "$REPO_ROOT"; }
deny_path() { printf '%s/logs/web_auth_deny.list' "$REPO_ROOT"; }

cmd_install() {
    local a logf denyf filter_dst action_dst jail_dst tmp
    while (($#)); do
        a="$1"
        case "$a" in
            --repo) [[ $# -ge 2 ]] || die "--repo braucht einen Pfad."; REPO_ROOT="$2"; shift ;;
            *) die "Unbekannte Option: $a" ;;
        esac
        shift
    done
    resolve_repo
    [[ -d "$REPO_ROOT" ]] || die "Repo nicht gefunden: $REPO_ROOT"
    [[ -f "$SRC_DIR/filter.d/hessenbot-webadmin.conf" ]] || die "Vorlagen fehlen unter $SRC_DIR"
    mkdir -p "$REPO_ROOT/logs"
    logf="$(log_path)"
    denyf="$(deny_path)"
    touch "$logf" "$denyf"
    chmod 664 "$logf" "$denyf" 2>/dev/null || true

    if ! have_fail2ban; then
        say "fail2ban nicht installiert — Vorlagen nicht nach $FAIL2BAN_DIR kopiert."
        say "Logpfad vorbereitet: $logf"
        say "Deny-Liste: $denyf"
        say "Später: apt install fail2ban && sudo bash $0 install --repo $REPO_ROOT"
        return 0
    fi

    [[ "${EUID:-$(id -u)}" -eq 0 ]] || die "Root-Rechte erforderlich (sudo)."

    filter_dst="$FAIL2BAN_DIR/filter.d/hessenbot-webadmin.conf"
    action_dst="$FAIL2BAN_DIR/action.d/hessenbot-webadmin-deny.conf"
    jail_dst="$FAIL2BAN_DIR/jail.d/hessenbot-webadmin.conf"

    install -d "$FAIL2BAN_DIR/filter.d" "$FAIL2BAN_DIR/action.d" "$FAIL2BAN_DIR/jail.d"
    install -m 644 "$SRC_DIR/filter.d/hessenbot-webadmin.conf" "$filter_dst"

    tmp="$(mktemp)"
    sed "s|__DENY_FILE__|${denyf}|g" "$SRC_DIR/action.d/hessenbot-webadmin-deny.conf" >"$tmp"
    install -m 644 "$tmp" "$action_dst"
    rm -f "$tmp"

    tmp="$(mktemp)"
    sed "s|__LOG_PATH__|${logf}|g" "$SRC_DIR/jail.d/hessenbot-webadmin.conf.in" >"$tmp"
    install -m 644 "$tmp" "$jail_dst"
    rm -f "$tmp"

    if fail2ban-client -t >/dev/null 2>&1; then
        fail2ban-client reload 2>/dev/null || systemctl reload fail2ban 2>/dev/null || true
    else
        say "WARN: fail2ban-client -t meldete Fehler — Dateien liegen unter $FAIL2BAN_DIR"
    fi
    say "fail2ban hessenbot-webadmin installiert (log=$logf, deny=$denyf)."
    say "Status: sudo fail2ban-client status hessenbot-webadmin"
}

cmd_uninstall() {
    [[ "${EUID:-$(id -u)}" -eq 0 ]] || die "Root-Rechte erforderlich (sudo)."
    if ! have_fail2ban; then
        say "fail2ban nicht installiert — nichts zu entfernen."
        return 0
    fi
    rm -f \
        "$FAIL2BAN_DIR/filter.d/hessenbot-webadmin.conf" \
        "$FAIL2BAN_DIR/action.d/hessenbot-webadmin-deny.conf" \
        "$FAIL2BAN_DIR/jail.d/hessenbot-webadmin.conf"
    fail2ban-client reload 2>/dev/null || systemctl reload fail2ban 2>/dev/null || true
    say "hessenbot-webadmin fail2ban-Dateien entfernt."
}

cmd_status() {
    resolve_repo
    say "Repo: $REPO_ROOT"
    say "Auth-Log: $(log_path) ($( [[ -f "$(log_path)" ]] && echo vorhanden || echo fehlt ))"
    say "Deny-Liste: $(deny_path) ($( [[ -f "$(deny_path)" ]] && echo vorhanden || echo fehlt ))"
    if have_fail2ban; then
        fail2ban-client status hessenbot-webadmin 2>/dev/null \
            || say "Jail hessenbot-webadmin noch nicht aktiv (install ausführen / fail2ban reload)."
    else
        say "fail2ban-client nicht gefunden."
    fi
}

main() {
    local cmd="${1:-}"
    shift || true
    case "$cmd" in
        install) cmd_install "$@" ;;
        uninstall) cmd_uninstall ;;
        status) cmd_status ;;
        *)
            say "Aufruf: sudo bash $0 install [--repo PATH] | uninstall | status"
            exit 2
            ;;
    esac
}

main "$@"
