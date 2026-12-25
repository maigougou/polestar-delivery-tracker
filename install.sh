#!/bin/bash
# Only --enable starts the services. Preserve existing configuration.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 022
cd -- "$(dirname -- "$0")"

die() { echo "$*" >&2; exit 1; }
[[ $# == 0 || ( $# == 1 && $1 == --enable ) ]] || die "Usage: sudo bash install.sh [--enable]"
(( EUID == 0 )) || die "Run the installer with sudo."
[[ -d /run/systemd/system ]] || die "Linux with systemd is required."

user=polestar-bot
app=/opt/polestar-bot
config=/etc/polestar-bot
data=/var/lib/polestar-bot
launcher=/usr/local/bin/polestar-bot
units=/etc/systemd/system

# Use a system interpreter in isolated mode.
find_python() {
    local candidate
    for candidate in /usr/bin/python3 /usr/bin/python3.{14,13,12,11,10}; do
        if [[ -x $candidate ]] && "$candidate" -I -B -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

dependencies_ready() {
    local tool
    for tool in getent useradd nologin runuser; do
        command -v "$tool" >/dev/null || return 1
    done
    python_bin=$(find_python) || return 1
    "$python_bin" -I -B -c '
import ssl, sys
from zoneinfo import ZoneInfo
ZoneInfo("America/Toronto")
sys.exit(not ssl.create_default_context().get_ca_certs())
' 2>/dev/null
}

if ! dependencies_ready; then
    if command -v apt-get >/dev/null; then
        apt-get update
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
            python3 tzdata ca-certificates util-linux passwd
    elif command -v dnf >/dev/null; then
        dnf install -y python3 tzdata ca-certificates util-linux shadow-utils
        if ! find_python >/dev/null; then dnf install -y python3.11; fi
    elif command -v pacman >/dev/null; then
        pacman -S --needed --noconfirm python ca-certificates tzdata util-linux shadow
    fi
    dependencies_ready || die "Install Python 3.10+, CA certificates, tzdata, runuser and useradd."
fi

if ! getent passwd "$user" >/dev/null; then
    useradd --system --user-group --no-create-home --home-dir "$data" \
        --shell "$(command -v nologin)" "$user"
fi
IFS=: read -r _ _ uid _ _ home shell < <(getent passwd "$user")
[[ $uid != 0 && $home == "$data" && $shell == */nologin && $(id -gn "$user") == "$user" \
   && $(id -G "$user") =~ ^[1-9][0-9]*$ ]] || die "The existing polestar-bot user does not meet the isolation requirements."
for path in "$app" "$app/polestar_bot" "$app/polestar_bot/static" "$config" "$config/config.env" "$data"; do
    [[ ! -L $path ]] || die "Refusing to install through symlink $path"
done
install -d -o root -g "$user" -m 0750 "$config"
if [[ ! -e $config/config.env ]]; then
    install -o "$user" -g "$user" -m 0600 config.env.example "$config/config.env"
else
    [[ -f $config/config.env && $(stat -c %h "$config/config.env") == 1 ]] || die "The configuration must be a regular file."
    chown "$user:$user" "$config/config.env"
    chmod 0600 "$config/config.env"
fi
install -d -o "$user" -g "$user" -m 0700 "$data"
runuser -u "$user" -- install -d -m 0700 "$data/snapshots" "$data/changes" "$data/previews"

install -d -o root -g root -m 0755 "$app" "$app/polestar_bot" "$app/polestar_bot/static"
install -m 0644 polestar_bot/*.py "$app/polestar_bot/"
install -m 0644 polestar_bot/static/* "$app/polestar_bot/static/"
install -D -m 0755 deploy/polestar-bot "$launcher"
sed -i "s|^exec /usr/bin/python3 |exec $python_bin |" "$launcher"

# Never source config.env. Validate the schedule before installing it.
calendar='*-*-* 08:00:00 America/Toronto'
# The first install intentionally leaves the order identifiers blank.
if [[ ${1:-} == --enable ]] || grep -Eq '^ORDER_ID=.+$' "$config/config.env"; then
    calendar=$(runuser -u "$user" -- "$launcher" --calendar)
fi
pattern='^\*-\*-\* ([01][0-9]|2[0-3]):[0-5][0-9]:00 [A-Za-z0-9_+/-]+$'
[[ $calendar =~ $pattern ]] || die "Invalid digest time or time zone."
if command -v systemd-analyze >/dev/null; then
    systemd-analyze calendar "$calendar" >/dev/null
fi
if [[ ${1:-} == --enable ]]; then
    runuser -u "$user" -- "$launcher" --validate
fi

for file in deploy/polestar-bot*.service; do
    unit=${file##*/}
    install -m 0644 "$file" "$units/$unit"
    install -D -m 0644 deploy/hardening.conf "$units/$unit.d/80-polestar.conf"
done
install -m 0644 deploy/polestar-bot-*.timer "$units/"
sed -i "s|^OnCalendar=.*|OnCalendar=$calendar|" "$units/polestar-bot-report.timer"
systemctl daemon-reload
if [[ ${1:-} == --enable ]]; then
    targets=(polestar-bot.service polestar-bot-web.service polestar-bot-check.timer polestar-bot-report.timer)
    systemctl enable "${targets[@]}"
    systemctl restart "${targets[@]}"
    systemctl list-timers --all --no-pager polestar-bot-check.timer polestar-bot-report.timer
else
    echo "Installed. Edit /etc/polestar-bot/config.env, then run sudo bash install.sh --enable."
fi
