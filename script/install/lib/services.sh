#!/usr/bin/env bash
# Hessenbot installer: systemd unit for mesh_bot.service.
# Also sourced by etc/install_service.sh.
# shellcheck shell=bash disable=SC2034,SC2015,SC2153

# render_mesh_bot_unit USER GROUP PROJECT_PATH EXEC_START WAIT_FOR_MESHTASTICD(1|0) [HARDENING(1|0)]
render_mesh_bot_unit() {
    local user="$1" group="$2" path="$3" exec_start="$4" wait_meshtasticd="${5:-1}" hardening="${6:-1}"
    local after="network-online.target" wants="network-online.target" pre="" harden=""
    if [[ "$wait_meshtasticd" == "1" ]]; then
        after="network-online.target meshtasticd.service"
        wants="network-online.target meshtasticd.service"
        pre="ExecStartPre=/usr/bin/bash $path/script/install/wait-for-port.sh localhost 4403 60
TimeoutStartSec=120"
    fi
    if [[ "$hardening" == "1" ]]; then
        harden="NoNewPrivileges=true
ProtectSystem=full
PrivateTmp=true"
    fi
    cat <<EOF
[Unit]
Description=MESH-BOT (Hessenbot)
After=$after
Wants=$wants

[Service]
Type=simple
User=$user
Group=$group
WorkingDirectory=$path
EnvironmentFile=-/etc/hessenbot/env
Environment=REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
Environment=SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
Environment=PYTHONUNBUFFERED=1
${pre}
ExecStart=$exec_start
KillSignal=SIGINT
Restart=on-failure
RestartSec=5
${harden}

[Install]
WantedBy=multi-user.target
EOF
}

remove_legacy_reporting_units() {
    # Old static HTML report timer (replaced by Flask portal). Safe if absent.
    # reset-failed: a unit that already failed keeps the system "degraded" after its file is gone.
    local unit
    for unit in mesh_bot_reporting.timer mesh_bot_reporting.service; do
        if [[ -e "/etc/systemd/system/$unit" ]] || systemctl cat "$unit" &>/dev/null; then
            run systemctl disable --now "$unit" || true
            run rm -f "/etc/systemd/system/$unit" \
                "/etc/systemd/system/timers.target.wants/$unit" \
                "/etc/systemd/system/multi-user.target.wants/$unit" || true
        fi
    done
    run systemctl daemon-reload || true
    if systemctl list-units --all --plain --no-legend 'mesh_bot_reporting.*' 2>/dev/null | grep -q .; then
        run systemctl reset-failed mesh_bot_reporting.timer mesh_bot_reporting.service || true
    fi
}

install_hessenbot_services() {
    CURRENT_PHASE="services"
    step "systemd: mesh_bot.service"
    render_mesh_bot_unit "$HB_USER" "$HB_USER" "$HB_DIR" "/usr/bin/bash $HB_DIR/launch.sh mesh" 1 1 |
        write_file /etc/systemd/system/mesh_bot.service 644 root:root

    remove_legacy_reporting_units

    run systemctl daemon-reload
    run systemctl enable mesh_bot.service
    manifest_add "UNIT	mesh_bot.service"
}

start_hessenbot() {
    run systemctl restart mesh_bot.service
    BOT_PAUSED=0
}
