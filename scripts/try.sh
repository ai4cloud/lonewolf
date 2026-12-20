#!/bin/bash -p
# macOS Bash 3.2 and Linux. Keep preflight usable without any project tools.
set -eu
umask 077
fail() { printf '错误：%s\n' "$1" >&2; exit 1; }
mode=demo
reset=no
browser=yes
port=8765
while [ "$#" -gt 0 ]; do
    case "$1" in
        -h|--help)
            printf '%s\n' '用法：./scripts/try.sh [--m3] [--reset] [--no-open] [--port 端口]' \
                '默认 M1b 离线演示，--m3 使用满样本，--reset 重建当前模式并清空其反馈。' \
                '--no-open 不打开浏览器，--port 指定起始端口（默认 8765）。'
            exit 0 ;;
        --m3) mode=m3 ;;
        --reset) reset=yes ;;
        --no-open) browser=no ;;
        --port)
            shift
            [[ ${1-} =~ ^[0-9]{1,5}$ ]] && (( 10#$1 >= 1 && 10#$1 <= 65535 )) ||
                fail '--port 需要 1 到 65535 的端口号'
            port=$((10#$1)) ;;
        *) fail '未知参数，请运行 ./scripts/try.sh --help' ;;
    esac
    shift
done

case $0 in */*) directory=${0%/*} ;; *) directory=. ;; esac
here=$(CDPATH= cd -P -- "$directory" && pwd -P)
cd /
clean=(/usr/bin/env -i "PATH=$PATH" HOME=/dev/null TMPDIR=/dev/null NODE_DISABLE_COMPILE_CACHE=1)
"${clean[@]}" uv --version >/dev/null 2>&1 ||
    fail '需要 uv，请用 brew install uv 或按 https://docs.astral.sh/uv/ 安装'
node_error='需要可用的 Node.js，建议 nvm install 24 或从 https://nodejs.org/ 安装'
version=$("${clean[@]}" node --version 2>/dev/null) || fail "$node_error"
[[ $version =~ ^v([0-9]+)\.([0-9]+)\.[0-9]+$ ]] || fail "$node_error"
major=${BASH_REMATCH[1]}
minor=${BASH_REMATCH[2]}
(( (major == 20 && minor >= 19) || (major == 22 && minor >= 13) || major >= 24 )) || fail "$node_error"
"${clean[@]}" npm_config_cache=/dev/null npm_config_logs_max=0 npm_config_update_notifier=false \
    npm_config_userconfig=/dev/null npm_config_globalconfig=/dev/null/none npm --version >/dev/null 2>&1 ||
    fail '需要 npm，请用 nvm install 24 或从 https://nodejs.org/ 安装含 npm 的 Node.js'

# Forward signals received by the shell alone. Node waits for its own children.
pid=
stop() {
    trap '' INT TERM
    if [ -n "$pid" ]; then
        kill -TERM "$pid" 2>/dev/null || :
        wait "$pid" 2>/dev/null || :
    fi
}
trap stop EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
/usr/bin/env -i "PATH=$PATH" "HOME=${HOME-}" \
    "DISPLAY=${DISPLAY-}" "WAYLAND_DISPLAY=${WAYLAND_DISPLAY-}" "XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR-}" \
    "DBUS_SESSION_BUS_ADDRESS=${DBUS_SESSION_BUS_ADDRESS-}" \
    "UV_CACHE_DIR=${UV_CACHE_DIR-}" "npm_config_cache=${npm_config_cache-}" \
    "LONEWOLF_TRY_OFFLINE=${LONEWOLF_TRY_OFFLINE-}" \
    "LONEWOLF_TRY_HOME=${LONEWOLF_TRY_HOME-${HOME-}/.local/share/lonewolf-try}" \
    node "$here/try.mjs" "$mode" "$reset" "$browser" "$port" &
pid=$!
result=0
wait "$pid" || result=$?
pid=
exit "$result"
