#!/usr/bin/env bash
# Hessenbot: RAK13302 full-power profile for meshtasticd (SX1262 at 22 dBm -> about 30 dBm at the antenna connector).
#
#   sudo bash script/install/fullpower.sh on  --accept-illegal-power [--no-restart]
#   sudo bash script/install/fullpower.sh off [--no-restart]
#   sudo bash script/install/fullpower.sh status
#   sudo bash script/install/fullpower.sh ensure       (called by systemd before every meshtasticd start)
#
# How it works: EU_868 limits lora.tx_power to 27 dBm in the firmware (outside HAM mode). The firmware then subtracts the
# PA gain from TX_GAIN_LORA (index = SX1262 dBm). The official curve maps a setting of 27 to 15 dBm at the chip. The
# full-power curve is identical up to a setting of 26 and maps 27 (= region maximum, also 0/28..30) to 22 dBm at the chip
# (SX126x maximum), which the SKY66122 raises to about 30 dBm. No HAM mode (channel encryption stays on), no firmware build.
#
# Persistence: the marker file in the Hessenbot state dir is not owned by any package. A systemd drop-in re-applies the
# curve to the LoRa YAML before every meshtasticd start, so a package update that rewrites the YAML cannot undo it.
#
# THIS IS NOT LEGAL IN GERMANY/EU (868 MHz: max 27 dBm ERP in 869.4-869.65 MHz, 14 dBm in 868.0-868.6 MHz). Own risk.
set -Eeuo pipefail

MESHTASTICD_ETC="${MESHTASTICD_ETC:-/etc/meshtasticd}"
RADIO_PRESET_FILE="${RADIO_PRESET_FILE:-lora-hat-rak-6421-pi-hat.yaml}"
HB_STATE_DIR="${HB_STATE_DIR:-/var/lib/hessenbot-install}"
HB_DIR="${HB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
MARKER="$HB_STATE_DIR/fullpower"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
DROPIN="$SYSTEMD_DIR/meshtasticd.service.d/hessenbot-fullpower.conf"
SELF="$HB_DIR/script/install/fullpower.sh"

OFFICIAL_TABLE="[9, 9, 10, 11, 9, 8, 9, 10, 10, 10, 11, 12, 12, 12, 12, 12, 12, 12, 12, 10, 9, 8]"
FULL_TABLE="[9, 9, 10, 11, 9, 8, 9, 10, 10, 10, 11, 12, 12, 12, 12, 12, 11, 10, 9, 8, 7, 5]"

say() { printf '%s\n' "$*" >&2; }
die() { say "FEHLER: $*"; exit 1; }

WARNING="WARNUNG - NICHT LEGAL (Deutschland/EU):
  Auf 868 MHz sind in Deutschland hoechstens 27 dBm ERP (869,4-869,65 MHz, 10 % Duty Cycle) bzw. 14 dBm ERP
  (868,0-868,6 MHz, 1 %) zulaessig (Allgemeinzuteilung der Bundesnetzagentur). Das Volllast-Profil sendet am
  Antennenanschluss mit ca. 30 dBm; der Antennengewinn kommt dazu. Das ueberschreitet die Grenzwerte, kann Funkdienste
  stoeren und als Ordnungswidrigkeit verfolgt werden. Betrieb nur auf eigene Verantwortung, nur mit Antenne bzw. 50-Ohm-Last."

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

install_dropin() {
    mkdir -p "$(dirname "$DROPIN")"
    cat >"$DROPIN" <<EOF
# Hessenbot: setzt das RAK13302-Volllast-Profil vor jedem meshtasticd-Start erneut (ueberlebt Paket-Updates).
# Entfernen: sudo bash $SELF off
[Service]
ExecStartPre=-/usr/bin/env bash $SELF ensure
EOF
    chmod 644 "$DROPIN"
    command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]] && systemctl daemon-reload || true
}

remove_dropin() {
    rm -f "$DROPIN"
    rmdir "$(dirname "$DROPIN")" 2>/dev/null || true
    command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]] && systemctl daemon-reload || true
}

restart_daemon() {
    if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]] && systemctl list-unit-files meshtasticd.service >/dev/null 2>&1; then
        say "meshtasticd wird neu gestartet ..."
        systemctl restart meshtasticd.service
    fi
}

cmd_on() {
    local accept=0 restart=1 a
    for a in "$@"; do
        case "$a" in
            --accept-illegal-power) accept=1 ;;
            --no-restart) restart=0 ;;
            *) die "Unbekannte Option: $a" ;;
        esac
    done
    say "$WARNING"
    if ((accept == 0)); then
        [[ -t 0 ]] || die "Ohne Terminal nur mit --accept-illegal-power."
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
    while IFS= read -r f; do
        [[ -n "$f" ]] || continue
        t="$(current_table "$f")"
        say "$f: TX_GAIN_LORA: ${t:-<fehlt>}"
        if [[ "$t" == "$FULL_TABLE" ]]; then say "  -> Volllast-Kurve"; elif [[ "$t" == "$OFFICIAL_TABLE" ]]; then say "  -> offizielle Kurve"; else say "  -> eigene Kurve"; fi
    done < <(target_files)
}

main() {
    local cmd="${1:-}"
    shift || true
    case "$cmd" in
        on | off | ensure) [[ "${EUID:-$(id -u)}" -eq 0 || "${HB_ALLOW_NONROOT:-0}" == "1" ]] || die "Root-Rechte erforderlich (sudo)." ;;
    esac
    case "$cmd" in
        on) cmd_on "$@" ;;
        off) cmd_off "$@" ;;
        ensure) cmd_ensure ;;
        status) cmd_status ;;
        *) say "Aufruf: sudo bash $0 on --accept-illegal-power | off | status | ensure"; exit 2 ;;
    esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
