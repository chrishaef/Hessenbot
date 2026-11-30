#!/usr/bin/env bash
# Hessenbot: RAK13302 full-power profile for meshtasticd (SX1262 at 22 dBm -> about 30 dBm at the antenna connector).
#
#   sudo bash script/install/fullpower.sh on  --accept-high-power [--no-restart]
#   sudo bash script/install/fullpower.sh off [--no-restart]
#   sudo bash script/install/fullpower.sh status
#   sudo bash script/install/fullpower.sh install-helper [--user NAME]   (root helper for the web admin switch)
#   sudo bash script/install/fullpower.sh uninstall-helper
#
# Internal (called by systemd as root): ensure (before every meshtasticd start), apply-request (web admin request).
#
# How it works: EU_868 limits lora.tx_power to 27 dBm in the firmware (outside HAM mode). The firmware then subtracts the
# PA gain from TX_GAIN_LORA (index = SX1262 dBm). The official curve maps a setting of 27 to 15 dBm at the chip. The
# full-power curve is identical up to a setting of 26 and maps 27 (= region maximum, also 0/28..30) to 22 dBm at the chip
# (SX126x maximum), which the SKY66122 raises to about 30 dBm. No HAM mode (channel encryption stays on), no firmware build.
#
# Persistence: the marker file in the Hessenbot state dir is not owned by any package. A systemd drop-in re-applies the
# curve to the LoRa YAML before every meshtasticd start, so a package update that rewrites the YAML cannot undo it.
#
# Web admin switch (no sudo, works with NoNewPrivileges): the bot user writes "on|off <nonce>" to a request file in a
# directory it owns; a root-owned systemd path unit starts a root oneshot service that runs the root-owned helper copy
# (/usr/local/sbin/hessenbot-fullpower, never the bot-writable repo script), validates the request and reports the result
# in /run/hessenbot-fullpower/result (root-owned).
#
# High chip/connector power is your own responsibility: what counts legally is the power actually radiated (ERP/EIRP).
set -Eeuo pipefail

MESHTASTICD_ETC="${MESHTASTICD_ETC:-/etc/meshtasticd}"
RADIO_PRESET_FILE="${RADIO_PRESET_FILE:-lora-hat-rak-6421-pi-hat.yaml}"
HB_STATE_DIR="${HB_STATE_DIR:-/var/lib/hessenbot-install}"
HB_USER="${HB_USER:-meshbot}"
MARKER="$HB_STATE_DIR/fullpower"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
DROPIN="$SYSTEMD_DIR/meshtasticd.service.d/hessenbot-fullpower.conf"
HELPER="${HB_FULLPOWER_HELPER:-/usr/local/sbin/hessenbot-fullpower}"
REQUEST_DIR="${HB_FULLPOWER_REQUEST_DIR:-/var/lib/hessenbot-fullpower}"
RESULT_DIR="${HB_FULLPOWER_RESULT_DIR:-/run/hessenbot-fullpower}"
PATH_UNIT="$SYSTEMD_DIR/hessenbot-fullpower.path"
SERVICE_UNIT="$SYSTEMD_DIR/hessenbot-fullpower.service"

OFFICIAL_TABLE="[9, 9, 10, 11, 9, 8, 9, 10, 10, 10, 11, 12, 12, 12, 12, 12, 12, 12, 12, 10, 9, 8]"
FULL_TABLE="[9, 9, 10, 11, 9, 8, 9, 10, 10, 10, 11, 12, 12, 12, 12, 12, 11, 10, 9, 8, 7, 5]"

say() { printf '%s\n' "$*" >&2; }
die() { say "FEHLER: $*"; exit 1; }

WARNING="HINWEIS - hohe Sendeleistung (Verantwortung liegt bei dir):
  Das Volllast-Profil treibt den SX1262 mit 22 dBm; die PA der RAK13302 liefert damit ca. 30 dBm am Antennenanschluss
  (Schaetzung, ohne Antennengewinn). Gesetzlich zaehlt die tatsaechlich abgestrahlte Leistung (ERP/EIRP) an der Antenne,
  nicht die Chip- oder Anschlussleistung: Antennengewinn erhoeht sie, Kabel-, Stecker- und Filterverluste (z. B. Bandpass)
  senken sie. Zur Orientierung (keine Rechtsberatung): 869,4-869,65 MHz bis 27 dBm ERP bei 10 % Duty Cycle,
  868,0-868,6 MHz bis 14 dBm ERP bei 1 %. Pruefe Antenne, Filter und Duty Cycle selbst. Nur mit Antenne oder 50-Ohm-Last senden."

target_files() {
    local f
    for f in "$MESHTASTICD_ETC/available.d/$RADIO_PRESET_FILE" "$MESHTASTICD_ETC/config.d/$RADIO_PRESET_FILE"; do
        [[ -f "$f" && ! -L "$f" ]] && printf '%s\n' "$f"
    done
    return 0
}

# set_table FILE TABLE: replace the TX_GAIN_LORA line (or add it below "Lora:"); returns 0 when the file changed
set_table() {
    local file="$1" table="$2" tmp
    tmp="$(mktemp)"
    if grep -qE '^[[:space:]]*TX_GAIN_LORA:' "$file"; then
        awk -v table="$table" '/^[[:space:]]*TX_GAIN_LORA:/ { if (!done) { print "  TX_GAIN_LORA: " table; done = 1 } next } { print }' "$file" >"$tmp"
    else
        awk -v table="$table" '{ print } /^Lora:[[:space:]]*$/ && !done { print "  TX_GAIN_LORA: " table; done = 1 }' "$file" >"$tmp"
    fi
    if cmp -s "$tmp" "$file"; then
        rm -f "$tmp"
        return 1
    fi
    cat "$tmp" >"$file"
    rm -f "$tmp"
    return 0
}

current_table() {
    local f="${1:-}"
    [[ -n "$f" ]] || return 0
    sed -n 's/^[[:space:]]*TX_GAIN_LORA:[[:space:]]*//p' "$f" | head -n1 | sed 's/[[:space:]]*#.*$//'
}

apply_all() {
    local table="$1" changed=1 f
    while IFS= read -r f; do
        [[ -n "$f" ]] || continue
        if set_table "$f" "$table"; then
            say "TX_GAIN_LORA in $f gesetzt: $table"
            changed=0
        fi
    done < <(target_files)
    return "$changed"
}

have_systemd() { [[ "${HB_SKIP_SYSTEMCTL:-0}" != "1" ]] && command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; }
daemon_reload() { if have_systemd; then systemctl daemon-reload; fi; }

# install_helper_copy: root-owned copy of this script (the units must never run the bot-writable repo script)
install_helper_copy() {
    mkdir -p "$(dirname "$HELPER")"
    if [[ "$(readlink -f "${BASH_SOURCE[0]}")" != "$(readlink -f "$HELPER")" ]]; then
        install -m 755 "${BASH_SOURCE[0]}" "$HELPER"
    fi
}

install_dropin() {
    install_helper_copy
    mkdir -p "$(dirname "$DROPIN")"
    cat >"$DROPIN" <<EOF
# Hessenbot: setzt das RAK13302-Volllast-Profil vor jedem meshtasticd-Start erneut (ueberlebt Paket-Updates).
# Entfernen: sudo bash $HELPER off
[Service]
ExecStartPre=-/usr/bin/env bash $HELPER ensure
EOF
    chmod 644 "$DROPIN"
    daemon_reload
}

remove_dropin() {
    rm -f "$DROPIN"
    rmdir "$(dirname "$DROPIN")" 2>/dev/null || true
    daemon_reload
}

restart_daemon() {
    if have_systemd && systemctl list-unit-files meshtasticd.service >/dev/null 2>&1; then
        say "meshtasticd wird neu gestartet ..."
        systemctl restart meshtasticd.service
    fi
}

cmd_on() {
    local accept=0 restart=1 a
    for a in "$@"; do
        case "$a" in
            --accept-high-power | --accept-illegal-power) accept=1 ;;
            --no-restart) restart=0 ;;
            *) die "Unbekannte Option: $a" ;;
        esac
    done
    say "$WARNING"
    if ((accept == 0)); then
        [[ -t 0 ]] || die "Ohne Terminal nur mit --accept-high-power."
        local reply
        read -r -p "Zum Aktivieren exakt 'JA ICH HAFTE' eingeben: " reply
        [[ "$reply" == "JA ICH HAFTE" ]] || die "Abgebrochen (nichts geaendert)."
    fi
    [[ -n "$(target_files)" ]] || die "Keine LoRa-Konfiguration $RADIO_PRESET_FILE unter $MESHTASTICD_ETC gefunden (Installer zuerst ausfuehren)."
    mkdir -p "$HB_STATE_DIR"
    printf 'profile=fullpower\ntable=%s\n' "$FULL_TABLE" >"$MARKER"
    chmod 600 "$MARKER"
    local changed=0
    apply_all "$FULL_TABLE" && changed=1
    install_dropin
    say "Volllast-Profil aktiv (bleibt nach meshtasticd-Updates erhalten). lora.tx_power 27 (oder 0/max) = ca. 30 dBm am Anschluss."
    if ((restart == 1)) && ((changed == 1)); then restart_daemon; fi
    if ((restart == 1)) && ((changed == 0)); then say "Profil war bereits geschrieben; kein Neustart noetig."; fi
}

cmd_off() {
    local restart=1 a
    for a in "$@"; do
        case "$a" in
            --no-restart) restart=0 ;;
            *) die "Unbekannte Option: $a" ;;
        esac
    done
    rm -f "$MARKER"
    remove_dropin
    local changed=0
    apply_all "$OFFICIAL_TABLE" && changed=1
    say "Volllast-Profil aus (offizielle PA-Kurve, 27 dBm Einstellung = 15 dBm am Chip)."
    if ((restart == 1)) && ((changed == 1)); then restart_daemon; fi
}

cmd_ensure() {
    [[ -f "$MARKER" ]] || exit 0
    apply_all "$FULL_TABLE" || true
}

cmd_status() {
    local f t state="aus (offizielle PA-Kurve)"
    [[ -f "$MARKER" ]] && state="AN (Marker $MARKER)"
    say "Volllast-Profil: $state"
    say "Drop-in: $([[ -f "$DROPIN" ]] && echo "$DROPIN" || echo "fehlt")"
    say "Web-Admin-Schalter: $([[ -f "$PATH_UNIT" && -x "$HELPER" ]] && echo "installiert ($HELPER)" || echo "nicht installiert (install-helper)")"
    while IFS= read -r f; do
        [[ -n "$f" ]] || continue
        t="$(current_table "$f")"
        say "$f: TX_GAIN_LORA: ${t:-<fehlt>}"
        if [[ "$t" == "$FULL_TABLE" ]]; then say "  -> Volllast-Kurve"; elif [[ "$t" == "$OFFICIAL_TABLE" ]]; then say "  -> offizielle Kurve"; else say "  -> eigene Kurve"; fi
    done < <(target_files)
}

# install-helper: lets the web admin switch the profile. Request dir owned by the bot user, everything else root-owned.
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
    if [[ "${HB_SKIP_USER_CHECK:-0}" != "1" ]]; then id "$user" >/dev/null 2>&1 || die "Benutzer '$user' existiert nicht."; fi
    install_helper_copy
    mkdir -p "$REQUEST_DIR"
    if [[ "${HB_SKIP_USER_CHECK:-0}" != "1" ]]; then chown "$user:$(id -gn "$user")" "$REQUEST_DIR"; fi
    chmod 750 "$REQUEST_DIR"
    mkdir -p "$SYSTEMD_DIR"
    cat >"$PATH_UNIT" <<EOF
[Unit]
Description=Hessenbot: Volllast-Profil Anfrage aus dem Web-Admin

[Path]
PathExists=$REQUEST_DIR/request

[Install]
WantedBy=multi-user.target
EOF
    cat >"$SERVICE_UNIT" <<EOF
[Unit]
Description=Hessenbot: Volllast-Profil schalten (Root-Helper)

[Service]
Type=oneshot
RuntimeDirectory=hessenbot-fullpower
RuntimeDirectoryPreserve=yes
ExecStart=/usr/bin/env bash $HELPER apply-request
EOF
    chmod 644 "$PATH_UNIT" "$SERVICE_UNIT"
    if have_systemd; then
        systemctl daemon-reload
        systemctl enable --now hessenbot-fullpower.path
    fi
    say "Web-Admin-Schalter fuer das Volllast-Profil installiert (Benutzer $user, Helper $HELPER)."
}

cmd_uninstall_helper() {
    if have_systemd; then systemctl disable --now hessenbot-fullpower.path 2>/dev/null || true; fi
    rm -f "$PATH_UNIT" "$SERVICE_UNIT" "$HELPER"
    rmdir "$REQUEST_DIR" 2>/dev/null || true
    daemon_reload
    say "Web-Admin-Schalter entfernt (das Profil selbst bleibt; 'off' setzt es zurueck)."
}

write_result() {
    local action="$1" nonce="$2" ok="$3" message="$4" tmp
    mkdir -p "$RESULT_DIR"
    chmod 755 "$RESULT_DIR"
    tmp="$(mktemp "$RESULT_DIR/.result.XXXXXX")"
    printf '{"action": "%s", "nonce": "%s", "ok": %s, "message": "%s"}\n' "$action" "$nonce" "$ok" "$message" >"$tmp"
    chmod 644 "$tmp"
    mv -f "$tmp" "$RESULT_DIR/result"
}

# apply-request: root only. Reads "on|off <nonce>" from the bot-owned request dir; the content is validated strictly and
# never executed or echoed back. Results go to a root-owned dir (the bot cannot pre-create symlinks there).
cmd_apply_request() {
    local req="$REQUEST_DIR/request" line action nonce
    if [[ -L "$req" ]]; then
        rm -f "$req"
        write_result "invalid" "" false "Ungueltige Anfrage"
        exit 0
    fi
    [[ -f "$req" ]] || exit 0
    line="$(head -c 64 "$req" | head -n1 | tr -d '\r')"
    rm -f "$req"
    action="${line%% *}"
    nonce="${line#* }"
    [[ "$nonce" != "$line" ]] || nonce=""
    if [[ ! "$action" =~ ^(on|off)$ || ! "$nonce" =~ ^[A-Za-z0-9]{1,32}$ ]]; then
        write_result "invalid" "" false "Ungueltige Anfrage"
        exit 0
    fi
    if [[ "$action" == "on" ]]; then
        if (cmd_on --accept-high-power); then
            write_result on "$nonce" true "Volllast-Profil aktiviert, meshtasticd neu gestartet"
        else
            write_result on "$nonce" false "Aktivieren fehlgeschlagen (journalctl -u hessenbot-fullpower)"
        fi
    elif (cmd_off); then
        write_result off "$nonce" true "Volllast-Profil deaktiviert, meshtasticd neu gestartet"
    else
        write_result off "$nonce" false "Deaktivieren fehlgeschlagen (journalctl -u hessenbot-fullpower)"
    fi
}

main() {
    local cmd="${1:-}"
    shift || true
    case "$cmd" in
        on | off | ensure | install-helper | uninstall-helper | apply-request)
            [[ "${EUID:-$(id -u)}" -eq 0 || "${HB_ALLOW_NONROOT:-0}" == "1" ]] || die "Root-Rechte erforderlich (sudo)."
            ;;
    esac
    case "$cmd" in
        on) cmd_on "$@" ;;
        off) cmd_off "$@" ;;
        ensure) cmd_ensure ;;
        install-helper) cmd_install_helper "$@" ;;
        uninstall-helper) cmd_uninstall_helper ;;
        apply-request) cmd_apply_request ;;
        status) cmd_status ;;
        *)
            say "Aufruf: sudo bash $0 on --accept-high-power | off | status | install-helper [--user NAME] | uninstall-helper"
            exit 2
            ;;
    esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
