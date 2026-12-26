#!/bin/bash
# Hessenbot shell script for sysinfo
# runShell.sh
cd "$(dirname "$0")"
program_path=$(pwd)

# get basic telemetry data. Free space, CPU, RAM, and temperature for a raspberry pi
free_space=$(df -h | grep ' /$' | awk '{print $4}')
cpu_usage=$(top -bn1 | grep "Cpu(s)" | sed "s/.*, *\([0-9.]*\)%* id.*/\1/" | awk '{print 100 - $1}')
ram_usage=$(free | grep Mem | awk '{print $3/$2 * 100.0}')
ram_free=$(echo "scale=2; 100 - $ram_usage" | bc)

# if command vcgencmd is found, part of raspberrypi tools, use it to get temperature
if command -v vcgencmd &> /dev/null
then
    # get temperature (°C only)
    temp=$(vcgencmd measure_temp | sed "s/temp=//" | sed "s/'C//")
else
    # get temperature from thermal zone
    temp=$(paste <(cat /sys/class/thermal/thermal_zone*/type) <(cat /sys/class/thermal/thermal_zone*/temp) | grep "temp" | awk '{print $2/1000}' | awk '{s+=$1} END {print s/NR}')
fi

# print telemetry data rounded to 2 decimal places
printf "Disk:%s RAM:%.2f%% CPU:%.2f%% CPU-T:%.2f°C\n" "$free_space" "$ram_usage" "$cpu_usage" "$temp"

# Kein Update-Check mehr: "git fetch" je !sysinfo war ein Netzwerkzugriff pro Funkanfrage,
# und die Zeile "Bot Update Available!" verriet jedem im Mesh einen ungepatchten Bot.
# Updates zeigt das Admin-Portal.

# Local IP only (public portal URL comes from [webAdmin] publicUrl in Python)
local_ip=$(hostname -I 2>/dev/null | awk '{print $1}')
local_ip=${local_ip:-""}
if [ -n "$local_ip" ]; then
    echo "Local IP: $local_ip"
fi
