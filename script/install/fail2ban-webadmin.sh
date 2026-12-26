#!/usr/bin/env bash
# Install or refresh fail2ban filter/jail/action for Hessenbot Admin login failures.
#
#   sudo bash script/install/fail2ban-webadmin.sh install [--repo /path/to/Hessenbot] [--user BOTUSER]
#   sudo bash script/install/fail2ban-webadmin.sh uninstall
#   sudo bash script/install/fail2ban-webadmin.sh status
#
# Idempotent. Ban action writes client IPs to /var/lib/hessenbot-fail2ban/web_auth_deny.list (Flask enforces).
# Never uses iptables against cloudflared/loopback.
#
# The ban action runs as root. Its list, lock and temp file therefore live in a root-owned directory that the bot
# user can read but not write, not in the bot-owned logs/ directory. A list left in logs/ by older versions is
# migrated on install.
set -Eeuo pipefail

REPO_ROOT=""
BOT_USER=""
FAIL2BAN_DIR="${FAIL2BAN_DIR:-/etc/fail2ban}"
# Test hook only: the bot reads the fixed default path (modules/web_security.py).
DENY_DIR="${HB_FAIL2BAN_DENY_DIR:-/var/lib/hessenbot-fail2ban}"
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

# resolve_bot_user: --user, else the user of mesh_bot.service, else the owner of logs/.
resolve_bot_user() {
    local u=""
    [[ -z "$BOT_USER" ]] || return 0
    if command -v systemctl >/dev/null 2>&1; then
        u="$(systemctl show mesh_bot.service -p User --value 2>/dev/null || true)"
    fi
    if [[ -z "$u" ]]; then
        u="$(stat -c '%U' -- "$REPO_ROOT/logs" 2>/dev/null || true)"
    fi
    [[ "$u" != "UNKNOWN" ]] || u=""
    BOT_USER="$u"
}

log_path() { printf '%s/logs/web_auth.log' "$REPO_ROOT"; }
deny_path() { printf '%s/web_auth_deny.list' "$DENY_DIR"; }
legacy_deny_path() { printf '%s/logs/web_auth_deny.list' "$REPO_ROOT"; }

# ensure_plain_file PATH: create PATH in logs/ when it is missing, without following a link. logs/ belongs to the
# bot user, so root creates the file with the rights of the directory owner, or exclusively (O_EXCL).
ensure_plain_file() {
    local f="$1" dir owner
    dir="$(dirname "$f")"
    if [[ -L "$dir" || -L "$f" ]]; then
        say "WARN: $f ist ein symbolischer Link (oder liegt hinter einem) - nicht angelegt."
        return 0
    fi
    [[ ! -e "$f" ]] || return 0
    owner="$(stat -c '%U' -- "$dir" 2>/dev/null || true)"
    if [[ "${EUID:-$(id -u)}" -eq 0 && -n "$owner" && "$owner" != "root" && "$owner" != "UNKNOWN" ]] \
        && command -v runuser >/dev/null 2>&1; then
        # shellcheck disable=SC2016
        runuser -u "$owner" -- sh -c 'umask 002; set -C; : >"$1"' sh "$f" 2>/dev/null \
            || say "WARN: $f konnte nicht als $owner angelegt werden."
    else
        (set -C; : >"$f") 2>/dev/null || say "WARN: $f konnte nicht angelegt werden."
    fi
}

# setup_deny_list: root:<bot group> 750 directory with a 640 list; entries of the old list in logs/ are taken over.
setup_deny_list() {
    local denyf legacy group="root" ip
    denyf="$(deny_path)"
    legacy="$(legacy_deny_path)"
    if [[ "$BOT_USER" == "root" ]]; then
        group="root"
    elif [[ -n "$BOT_USER" ]] && id "$BOT_USER" >/dev/null 2>&1; then
        group="$(id -gn "$BOT_USER")"
    else
        say "WARN: Bot-Benutzer nicht ermittelbar - die Deny-Liste ist nur für root lesbar, Sperren greifen nicht."
        say "      Erneut ausführen mit: sudo bash $0 install --repo $REPO_ROOT --user <Bot-Benutzer>"
    fi
    install -d -m 750 -o root -g "$group" "$DENY_DIR"
    if [[ -L "$denyf" ]]; then rm -f -- "$denyf"; fi
    [[ -f "$denyf" ]] || install -m 640 -o root -g "$group" /dev/null "$denyf"
    chown root:"$group" "$denyf"
    chmod 640 "$denyf"
    # The old list is bot-writable: take over nothing but lines that look like an IP address.
    if [[ -f "$legacy" && ! -L "$legacy" ]]; then
        while IFS= read -r ip; do
            [[ "$ip" =~ ^[0-9A-Fa-f:.]{2,45}$ ]] || continue
            grep -qxF -- "$ip" "$denyf" || printf '%s\n' "$ip" >>"$denyf"
        done < <(head -c 1048576 -- "$legacy" | tr -d '\r')
        say "Deny-Liste aus $legacy nach $denyf übernommen."
    fi
    rm -rf -- "$legacy" "$legacy.tmp" "$legacy.lock" 2>/dev/null || true
}

cmd_install() {
    local a logf denyf filter_dst action_dst jail_dst tmp
    while (($#)); do
        a="$1"
        case "$a" in
            --repo) [[ $# -ge 2 ]] || die "--repo braucht einen Pfad."; REPO_ROOT="$2"; shift ;;
            --user) [[ $# -ge 2 ]] || die "--user braucht einen Namen."; BOT_USER="$2"; shift ;;
            *) die "Unbekannte Option: $a" ;;
        esac
        shift
    done
    resolve_repo
    [[ -d "$REPO_ROOT" ]] || die "Repo nicht gefunden: $REPO_ROOT"
    [[ -f "$SRC_DIR/filter.d/hessenbot-webadmin.conf" ]] || die "Vorlagen fehlen unter $SRC_DIR"
    mkdir -p "$REPO_ROOT/logs"
    resolve_bot_user
    logf="$(log_path)"
    denyf="$(deny_path)"
    ensure_plain_file "$logf"

    if ! have_fail2ban; then
        # Without fail2ban nothing runs as root on the list: the list in logs/ stays for manual entries.
        ensure_plain_file "$(legacy_deny_path)"
        say "fail2ban nicht installiert — Vorlagen nicht nach $FAIL2BAN_DIR kopiert."
        say "Logpfad vorbereitet: $logf"
        say "Deny-Liste (von Hand pflegbar): $(legacy_deny_path)"
        say "Später: apt install fail2ban && sudo bash $0 install --repo $REPO_ROOT"
        return 0
    fi

    [[ "${EUID:-$(id -u)}" -eq 0 ]] || die "Root-Rechte erforderlich (sudo)."

    setup_deny_list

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
    rm -f -- "$(deny_path)" "$(deny_path).lock"
    rmdir "$DENY_DIR" 2>/dev/null || true
    say "hessenbot-webadmin fail2ban-Dateien entfernt."
}

cmd_status() {
    resolve_repo
    say "Repo: $REPO_ROOT"
    say "Auth-Log: $(log_path) ($( [[ -f "$(log_path)" ]] && echo vorhanden || echo fehlt ))"
    say "Deny-Liste (fail2ban): $(deny_path) ($( [[ -f "$(deny_path)" ]] && echo vorhanden || echo fehlt ))"
    say "Deny-Liste (von Hand): $(legacy_deny_path) ($( [[ -f "$(legacy_deny_path)" ]] && echo vorhanden || echo fehlt ))"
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
            say "Aufruf: sudo bash $0 install [--repo PATH] [--user BOTUSER] | uninstall | status"
            exit 2
            ;;
    esac
}

main "$@"
