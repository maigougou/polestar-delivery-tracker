#!/usr/bin/env bash
# Run with Bash from an Unraid terminal. No executable bit is needed on a share.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
die() { echo "$*" >&2; exit 1; }
[[ $# == 1 ]] || die "Usage: bash unraid.sh {setup|status|logs|stop|demo|demo-stop|init|dry-run|chat-id|test-telegram|start|resume-login|report}"
(( EUID == 0 )) || die "Run in the Unraid root terminal."
command -v docker >/dev/null || die "Enable Docker in Unraid first."
name=polestar-tracker
image=polestar-tracker:local
appdata=${APPDATA:-/mnt/user/appdata/polestar-tracker}
config=$appdata/config/config.env
bind=${BIND_IP:-127.0.0.1}
port=${WEB_PORT:-8787}
https_port=${HTTPS_PORT:-8789}
demo_port=${DEMO_PORT:-8788}
common=(--pull=never --init --user 10001:10001 --read-only --cap-drop ALL
        --security-opt no-new-privileges --log-driver json-file --log-opt max-size=5m --log-opt max-file=3)
mounts=(--mount "type=bind,src=$appdata/config,dst=/etc/polestar-bot,readonly"
        --mount "type=bind,src=$appdata/data,dst=/var/lib/polestar-bot")

check_address() {
    local octet
    local -a parts
    [[ $bind =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "BIND_IP must be an IPv4 address."
    [[ $bind =~ ^(10|192\.168|172\.(1[6-9]|2[0-9]|3[01]))\. || $bind == 127.0.0.1 ]] ||
        die "Set BIND_IP to your server's private IPv4 address."
    IFS=. read -ra parts <<< "$bind"
    for octet in "${parts[@]}"; do
        [[ $octet == 0 || $octet != 0* ]] && (( 10#$octet <= 255 )) || die "Invalid BIND_IP."
    done
    [[ $1 =~ ^[1-9][0-9]{0,4}$ ]] && (( $1 <= 65535 )) || die "Invalid host port."
}

image_ready() {
    local source
    source=$(docker image inspect \
        -f '{{if .Config.Labels}}{{index .Config.Labels "io.polestar-tracker.image"}}{{end}}' \
        "$image" 2>/dev/null) || return 1
    [[ $source == local ]] || die "The image name belongs to another project."
}
build() {
    image_ready || true
    docker build --label io.polestar-tracker.image=local -t "$image" .
}

private_files() {
    local item
    [[ $appdata == /* && $appdata != / && $appdata != *,* && $appdata != *$'\n'* ]] ||
        die "APPDATA must be a dedicated absolute path without commas."
    for item in "$appdata" "$appdata/config" "$appdata/data" "$config"; do
        [[ ! -L $item ]] || die "Refusing to use symlinks in application storage."
    done
    if [[ $1 == init ]]; then
        mkdir -p -- "$appdata"
        install -d -m 0700 -o 10001 -g 10001 "$appdata/config" "$appdata/data"
    fi
    if [[ -e $config ]]; then
        [[ -f $config && $(stat -c %h "$config") == 1 ]] || die "Expected a regular configuration file."
        chown 10001:10001 "$config"
        chmod 0600 "$config"
    elif [[ $1 != init ]]; then
        die "Run setup first."
    fi
    for item in "$appdata/config" "$appdata/data"; do
        [[ $(stat -c %u:%g:%a "$item") == 10001:10001:700 ]] ||
            die "Use a local APPDATA directory with Unix ownership and permissions."
    done
}

owned_id() {
    local row
    row=$(docker ps -a --no-trunc --filter "name=^/$1$" \
        --format '{{.ID}} {{.Label "io.polestar-tracker.managed-by"}}') || die "Docker unavailable."
    if [[ -n $row ]]; then
        [[ $row =~ ^([0-9a-f]{64})\ unraid-sh$ ]] || die "Refusing to replace an unrelated container."
        echo "${BASH_REMATCH[1]}"
    fi
}
once() {
    image_ready || die "Run setup or init first."
    docker run --rm "${common[@]}" "${mounts[@]}" "$image" "$@"
}

launch() {
    local target=$1 host_port=$2 mode=$3 old
    local -a options args
    local webui='http://[IP]:[PORT:8787]/'
    check_address "$host_port"
    old=$(owned_id "$target")
    if [[ $mode == demo ]]; then
        image_ready || build
        options=(--restart no -p "$bind:$host_port:8787")
        args=(--demo --lan)
    elif [[ $mode == setup ]]; then
        private_files init
        build
        local -a terminal=()
        if [[ ! -f $config ]]; then terminal=(-it); fi
        docker run --rm "${terminal[@]}" "${common[@]}" --network none -e "BIND_IP=$bind" \
            --mount "type=bind,src=$appdata/config,dst=/etc/polestar-bot" \
            --entrypoint python "$image" -B -m polestar_bot.bootstrap
        once --validate-setup
        options=(--restart unless-stopped "${mounts[@]}" -p "$bind:$host_port:8789"
                 -e "POLESTAR_HTTPS_PORT=$host_port" -e "BIND_IP=$bind")
        webui='https://[IP]:[PORT:8789]/'
        args=(--setup)
    else
        [[ $bind == 127.0.0.1 ]] || die "Use setup for LAN access. Legacy HTTP is local only."
        private_files start
        once --validate
        options=(--restart unless-stopped "${mounts[@]}" -p "$bind:$host_port:8787")
        args=(--daemon)
    fi
    if [[ -n $old ]]; then
        docker stop "$old" >/dev/null
        docker rm "$old" >/dev/null
    fi
    docker run -d --name "$target" "${common[@]}" "${options[@]}" \
        --label io.polestar-tracker.managed-by=unraid-sh \
        --label "net.unraid.docker.webui=$webui" "$image" "${args[@]}" >/dev/null
    if [[ $mode == setup ]]; then
        echo "Open https://$bind:$host_port/ and compare the certificate fingerprint."
    else
        echo "Open http://$bind:$host_port/."
    fi
}

case $1 in
    setup) launch "$name" "$https_port" setup ;;
    init)
        private_files init
        build
        if [[ ! -e $config ]]; then install -m 0600 -o 10001 -g 10001 config.env.example "$config"; fi
        echo "For manual mode, edit $config on your server."
        ;;
    start) launch "$name" "$port" start ;;
    demo) launch "$name-demo" "$demo_port" demo ;;
    stop|logs|status|demo-stop)
        if [[ $1 == demo-stop ]]; then name=$name-demo; fi
        id=$(owned_id "$name")
        if [[ -z $id ]]; then echo "No managed container found."; exit 0; fi
        case $1 in
            stop) docker stop "$id" >/dev/null ;;
            demo-stop) docker stop "$id" >/dev/null; docker rm "$id" >/dev/null ;;
            logs) docker logs --tail 100 --follow "$id" ;;
            status) docker inspect -f 'State {{.State.Status}} / started {{.State.StartedAt}} / restarts {{.RestartCount}}' "$id" ;;
        esac
        ;;
    dry-run|chat-id|test-telegram|resume-login|report)
        private_files start
        case $1 in
            dry-run) once --once --dry-run ;;
            chat-id) once --chat-id ;;
            test-telegram) once --test-telegram ;;
            resume-login) once --resume-login ;;
            report) once --report-now ;;
        esac
        ;;
    *) die "Unknown action. Run bash unraid.sh for help." ;;
esac
