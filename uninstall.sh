#!/bin/bash
# Preserve the service user, configuration and history.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
if (( EUID != 0 )) || [[ ! -d /run/systemd/system ]]; then
    echo "Run sudo bash uninstall.sh on a Linux system with systemd." >&2
    exit 1
fi
units=/etc/systemd/system
services=(polestar-bot.service polestar-bot-web.service)
timers=(polestar-bot-check.timer polestar-bot-report.timer)
jobs=(polestar-bot-check.service polestar-bot-report.service)
for unit in "${timers[@]}" "${services[@]}"; do
    if [[ -f $units/$unit ]]; then systemctl disable --now "$unit"; fi
done
for unit in "${jobs[@]}"; do
    if [[ -f $units/$unit ]]; then systemctl stop "$unit"; fi
done
for unit in "${jobs[@]}" "${services[@]}"; do
    rm -f -- "$units/$unit" "$units/$unit.d/80-polestar.conf"
    rmdir --ignore-fail-on-non-empty "$units/$unit.d" 2>/dev/null || true
done
for unit in "${timers[@]}"; do
    rm -f -- "$units/$unit"
done
systemctl daemon-reload
rm -f -- /usr/local/bin/polestar-bot
if [[ -d /opt/polestar-bot && ! -L /opt/polestar-bot ]]; then
    rm -rf -- /opt/polestar-bot/polestar_bot
    rmdir --ignore-fail-on-non-empty /opt/polestar-bot
fi
echo "Removed services and application. Kept the service user, /etc/polestar-bot and /var/lib/polestar-bot."
