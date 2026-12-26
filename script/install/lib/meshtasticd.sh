#!/usr/bin/env bash
# Hessenbot installer: meshtasticd from the OBS repository (native apt), RAK6421/RAK13302 slot 1 LoRa config (SMLunchen).
# shellcheck shell=bash disable=SC2034,SC2015,SC2153

MESHTASTICD_CHANNEL="${MESHTASTICD_CHANNEL:-}"
# Fingerprint of the OBS project key (network:Meshtastic), checked via HTTPS on first use.
OBS_KEY_FPR="${OBS_KEY_FPR:-426AA6B0285C2096B70D9FC2528423A469A77D9A}"
RADIO_PROFILE="rak6421-13302-slot1"
RADIO_PRESET_FILE="${RADIO_PRESET_FILE:-lora-hat-rak-6421-pi-hat.yaml}"
MESHTASTICD_ETC="${MESHTASTICD_ETC:-/etc/meshtasticd}"

install_base_packages() {
    CURRENT_PHASE="phase-a"
    step "Basispakete"
    apt_run update
    apt_run install --no-install-recommends \
        ca-certificates curl gnupg git openssl sqlite3 \
        python3 python3-venv python3-dev build-essential libffi-dev
}

backup_node_identity() {
    local dirs=() d archive
    for d in /var/lib/meshtasticd /var/lib/meshtasticd-*; do
        [[ -d "$d" ]] && dirs+=("$d")
    done
    if [[ ${#dirs[@]} -eq 0 ]]; then
        log "Keine bestehende Node-Identitaet (/var/lib/meshtasticd) gefunden."
        return 0
    fi
    archive="$HB_BACKUP_DIR/meshtasticd-identity-$TS.tar.gz"
    log "Sichere Node-Identitaet (Keys/Prefs) nach $archive (0600)."
    if [[ "$DRY_RUN" == "1" ]]; then
        _emit INFO "[dry-run] tar czf $archive ${dirs[*]}"
        return 0
    fi
    mkdir -p "$HB_BACKUP_DIR"
    chmod 700 "$HB_BACKUP_DIR"
    (umask 077 && tar czf "$archive" "${dirs[@]}")
    manifest_add "BACKUP	$archive"
}

# check_obs_key_fingerprint KEYFILE: compare against the pinned fingerprint; unknown key needs explicit consent
check_obs_key_fingerprint() {
    local fpr
    fpr="$(gpg --show-keys --with-colons "$1" 2>/dev/null | awk -F: '/^fpr/ {print $10; exit}')"
    [[ -n "$fpr" ]] || die "Fingerprint des OBS-Schluessels nicht lesbar."
    if [[ "$fpr" == "$OBS_KEY_FPR" ]]; then
        log "OBS-Schluessel-Fingerprint: $fpr (wie erwartet)"
        return 0
    fi
    warn "OBS-Schluessel-Fingerprint weicht ab: $fpr (erwartet: $OBS_KEY_FPR). Schluessel rotiert oder Quelle manipuliert."
    confirm "Diesem Schluessel trotzdem vertrauen?" n || die "Abgebrochen (OBS-Schluessel nicht vertrauenswuerdig)."
}

setup_meshtasticd_repo() {
    local distro url keyring list tmpdir tmpkey
    : "${MESHTASTICD_CHANNEL:=beta}"
    distro="$(obs_distro)"
    url="https://download.opensuse.org/repositories/network:/Meshtastic:/${MESHTASTICD_CHANNEL}/${distro}/"
    keyring="/etc/apt/keyrings/meshtastic-${MESHTASTICD_CHANNEL}.gpg"
    list="/etc/apt/sources.list.d/meshtastic-${MESHTASTICD_CHANNEL}.sources"

    case "$MESHTASTICD_CHANNEL" in
        beta | alpha | daily) ;;
        *) die "Unbekannter meshtasticd-Kanal '$MESHTASTICD_CHANNEL' (beta|alpha|daily)." ;;
    esac

    log "meshtasticd-Quelle: $url"
    if ls /etc/apt/sources.list.d/*Meshtastic*.list >/dev/null 2>&1; then
        warn "Alte Meshtastic-.list-Quelle gefunden; bitte nach der Installation manuell entfernen, um Duplikate zu vermeiden."
    fi

    if [[ "$DRY_RUN" == "1" ]]; then
        _emit INFO "[dry-run] curl -fsSL ${url}Release.key | gpg --dearmor > $keyring"
    else
        mkdir -p /etc/apt/keyrings
        # Private directory: no predictable name next to the temp file for the download.
        tmpdir="$(mktemp -d)"
        tmpkey="$tmpdir/key.gpg"
        curl -fsSL --retry 3 "${url}Release.key" -o "$tmpdir/key.asc" || die "Release.key von OBS nicht ladbar."
        gpg --dearmor --yes -o "$tmpkey" "$tmpdir/key.asc"
        [[ -s "$tmpkey" ]] || die "Leerer OBS-Schluessel."
        check_obs_key_fingerprint "$tmpkey"
        if [[ ! -f "$keyring" ]]; then
            manifest_add "CREATED	$keyring"
        elif ! cmp -s "$tmpkey" "$keyring"; then
            backup_file "$keyring"
        fi
        install -m 644 "$tmpkey" "$keyring"
        rm -rf "$tmpdir"
    fi

    write_file "$list" 644 root:root <<EOF
Types: deb
URIs: $url
Suites: /
Signed-By: $keyring
EOF
}

install_meshtasticd_package() {
    CURRENT_PHASE="phase-b"
    step "meshtasticd (apt, OBS ${MESHTASTICD_CHANNEL})"
    backup_node_identity
    setup_meshtasticd_repo
    apt_run update
    apt_run install meshtasticd
    manifest_add "APT	meshtasticd"
}

# mac_source_iface: Ethernet interface for General.MACAddressSource (Pi OS Bookworm/Trixie: end0; older images: eth0)
mac_source_iface() {
    local net="${HB_NET_DIR:-/sys/class/net}"
    if [[ -e "$net/end0" ]]; then
        echo end0
    elif [[ -e "$net/eth0" ]]; then
        echo eth0
    else
        echo end0
    fi
}

# _general_yaml_int FILE KEY DEFAULT — first matching scalar under a YAML key (shell-grep, not a full parser).
_general_yaml_int() {
    local file="$1" key="$2" default="$3" val
    [[ -f "$file" ]] || { echo "$default"; return 0; }
    # grep exit 1 = no match; keep going under set -e / pipefail
    val="$(grep -E "^[[:space:]]+${key}:" "$file" 2>/dev/null | head -1 | awk '{print $2}' | tr -d '\r' || true)"
    if [[ "$val" =~ ^[0-9]+$ ]]; then
        echo "$val"
    else
        echo "$default"
    fi
}

# _general_yaml_scalar FILE KEY — non-empty scalar or empty string.
_general_yaml_scalar() {
    local file="$1" key="$2" val
    [[ -f "$file" ]] || { echo ""; return 0; }
    val="$(grep -E "^[[:space:]]+${key}:" "$file" 2>/dev/null | head -1 | awk '{print $2}' | tr -d '\r' || true)"
    echo "$val"
}

# ensure_general_config: write config.d/hessenbot.yaml with MACAddressSource.
# IMPORTANT: meshtasticd merges config.d by *replacing* whole top-level keys (firmware #6102).
# A file with only `General: MACAddressSource:` silently drops MaxNodes from config.yaml
# (default 200). Always include MaxNodes + MaxMessageQueue in the same General block.
ensure_general_config() {
    local cfg="$MESHTASTICD_ETC/config.yaml" target="$MESHTASTICD_ETC/config.d/hessenbot.yaml"
    local iface max_nodes max_queue mac_cfg mac_hb need_write=0

    max_nodes="$(_general_yaml_int "$cfg" MaxNodes 1000)"
    max_queue="$(_general_yaml_int "$cfg" MaxMessageQueue 100)"
    # Prefer values already in hessenbot.yaml if someone raised them there.
    if [[ -f "$target" ]]; then
        local hb_nodes hb_queue
        hb_nodes="$(_general_yaml_int "$target" MaxNodes 0)"
        hb_queue="$(_general_yaml_int "$target" MaxMessageQueue 0)"
        if [[ "$hb_nodes" -gt "$max_nodes" ]]; then
            max_nodes="$hb_nodes"
        fi
        if [[ "$hb_queue" -gt "$max_queue" ]]; then
            max_queue="$hb_queue"
        fi
    fi

    mac_cfg="$(_general_yaml_scalar "$cfg" MACAddressSource)"
    [[ -z "$mac_cfg" ]] && mac_cfg="$(_general_yaml_scalar "$cfg" MACAddress)"
    mac_hb="$(_general_yaml_scalar "$target" MACAddressSource)"

    if [[ -n "$mac_cfg" ]]; then
        # MAC already in config.yaml — only rewrite/repair an existing incomplete hessenbot.yaml.
        if [[ ! -f "$target" ]]; then
            log "config.yaml: MACAddress/MACAddressSource bereits gesetzt."
            return 0
        fi
        iface="$mac_hb"
        [[ -z "$iface" ]] && iface="$(mac_source_iface)"
        if grep -qE '^[[:space:]]+MaxNodes:' "$target" \
            && grep -qE '^[[:space:]]+MaxMessageQueue:' "$target" \
            && grep -qE '^[[:space:]]+MACAddressSource:' "$target"; then
            log "config.d/hessenbot.yaml: General-Block bereits vollständig."
            return 0
        fi
        need_write=1
        log "meshtasticd: repariere config.d/hessenbot.yaml (MaxNodes/$max_nodes — sonst überschreibt General den Wert aus config.yaml, Default 200)."
    else
        iface="$mac_hb"
        [[ -z "$iface" ]] && iface="$(mac_source_iface)"
        need_write=1
        log "meshtasticd: setze General (MACAddressSource: $iface, MaxNodes: $max_nodes) → $target"
    fi

    [[ "$need_write" == "1" ]] || return 0
    write_file "$target" 644 root:root <<EOF
# Hessenbot: full General block required — meshtasticd replaces (does not merge) General
# from config.d over config.yaml (see meshtastic/firmware#6102).
General:
  MaxNodes: $max_nodes
  MaxMessageQueue: $max_queue
  MACAddressSource: $iface
EOF
}

# install_radio_config: write the shipped pin config to available.d (HAT autoconf name). It must keep Enable_Pins 12/13
# (GPIO13 low leaves the SKY66122 in shutdown: no LNA, no PA) and must not set SX126X_MAX_POWER (init result -13).
install_radio_config() {
    local src="$INSTALL_LIB_DIR/../radios.d/$RADIO_PRESET_FILE" avail="$MESHTASTICD_ETC/available.d/$RADIO_PRESET_FILE"
    [[ -f "$src" ]] || die "LoRa-Konfiguration $src fehlt im Installer."
    write_file "$avail" 644 root:root <"$src"
    if [[ "${FULL_POWER:-0}" == "1" ]]; then
        if [[ "$DRY_RUN" == "1" ]]; then
            _emit INFO "[dry-run] fullpower.sh on (Full gain: PA-Kurve aus + systemd-Drop-in)"
        else
            MESHTASTICD_ETC="$MESHTASTICD_ETC" RADIO_PRESET_FILE="$RADIO_PRESET_FILE" HB_STATE_DIR="$HB_STATE_DIR" HB_DIR="${HB_DIR:-/opt/Hessenbot}" \
                bash "$INSTALL_LIB_DIR/../fullpower.sh" on --accept-high-power --no-restart
        fi
    fi
}

link_radio_preset() {
    local avail="$MESHTASTICD_ETC/available.d/$RADIO_PRESET_FILE"
    local confd="$MESHTASTICD_ETC/config.d" link f dest
    link="$confd/$RADIO_PRESET_FILE"

    if [[ ! -f "$avail" && "$DRY_RUN" == "1" ]]; then
        log "[dry-run] $avail wuerde in config.d verlinkt."
        return 0
    fi
    [[ -f "$avail" ]] || die "LoRa-Konfiguration $avail fehlt."

    run mkdir -p "$confd"
    if [[ -d "$confd" ]]; then
        for f in "$confd"/lora-*.yaml; do
            [[ -e "$f" || -L "$f" ]] || continue
            [[ "$(basename "$f")" == "$RADIO_PRESET_FILE" ]] && continue
            warn "Anderes LoRa-Profil in config.d: $(basename "$f") (es darf nur ein lora-*.yaml aktiv sein)."
            if confirm "Nach $HB_BACKUP_DIR verschieben?" y; then
                dest="$HB_BACKUP_DIR/config.d-$TS"
                if [[ "$DRY_RUN" != "1" ]]; then
                    mkdir -p "$dest"
                    mv "$f" "$dest/"
                    manifest_add "MOVED	$f	$dest/$(basename "$f")"
                else
                    _emit INFO "[dry-run] mv $f $dest/"
                fi
            else
                die "Konflikt mit bestehendem LoRa-Profil; manuell aufloesen."
            fi
        done
    fi

    if [[ -L "$link" && "$(readlink "$link")" == "$avail" ]]; then
        log "Preset bereits verlinkt: $link"
    else
        run ln -sfn "$avail" "$link"
        manifest_add "SYMLINK	$link"
    fi
}

guard_existing_node() {
    [[ "${ANTENNA_OK:-0}" == "1" ]] && return 0
    [[ "${NODE_GATE_VERIFIED:-}" == "1" ]] && return 0
    existing_node_prefs || return 0
    if [[ "$DRY_RUN" == "1" ]]; then
        warn "[dry-run] Bestehende Node-Prefs gefunden: meshtasticd wuerde sofort senden koennen (Antenne nicht bestaetigt)."
        return 0
    fi
    [[ "${EXISTING_NODE_ACK:-0}" == "1" ]] || die "Bestehende Node-Prefs und keine bestaetigte Antenne: meshtasticd wird nicht gestartet (Antenne anschliessen und mit 'Antenne: ja' erneut starten, oder --accept-tx-window)."
    warn "meshtasticd startet mit bestehenden Prefs ohne bestaetigte Antenne (von dir bestaetigt)."
}

start_meshtasticd() {
    guard_existing_node
    run systemctl enable meshtasticd.service
    run systemctl restart meshtasticd.service
    manifest_add "UNIT	meshtasticd.service"
    [[ "$DRY_RUN" == "1" ]] && return 0
    if ! wait_for_port localhost 4403 90; then
        warn "meshtasticd antwortet nicht auf Port 4403. Log: journalctl -u meshtasticd -n 50"
        return 1
    fi
    log "meshtasticd lauscht auf 4403."
}

configure_meshtasticd() {
    CURRENT_PHASE="phase-b"
    step "meshtasticd: Radio-Profil ($RADIO_PROFILE)"
    ensure_general_config
    install_radio_config
    link_radio_preset
    start_meshtasticd || die "meshtasticd startet nicht (SPI/Preset pruefen: journalctl -u meshtasticd)."
}
