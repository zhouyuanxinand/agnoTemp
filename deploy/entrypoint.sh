#!/bin/bash
set -euo pipefail

declare -A services=()

stop_services() {
    trap '' TERM INT
    local attempt
    local pids=("${!services[@]}")
    if (( ${#pids[@]} )) && kill -TERM "${pids[@]}" 2>/dev/null; then
        # 最多等待 5 秒，防止剩余服务无响应时容器一直挂起。
        for ((attempt = 0; attempt < 50; attempt++)); do
            kill -0 "${pids[@]}" 2>/dev/null || break
            sleep 0.1
        done
        if kill -KILL "${pids[@]}" 2>/dev/null; then
            echo "Shutdown timed out, killed remaining services" >&2
        fi
    fi
    wait
}

trap stop_services EXIT
trap 'exit 0' TERM INT

cd /app
# 同一份 --env-file 可带本机开发端口。容器内始终与 Nginx 上游保持一致。
export AGENT_HOST=127.0.0.1 AGENT_PORT=7777
export AGENT_LOG_ROOT=/opt/logs
python -m app.main &
services[$!]=AgentOS
nginx -g 'daemon off;' &
services[$!]=Nginx

# 任一服务自行退出都视为故障，保留其非零退出码。
status=0
pid=
# 部分 Bash 版本的 wait -n 会跳过启动期间已经结束的任务。
for child in "${!services[@]}"; do
    if ! kill -0 "$child" 2>/dev/null; then
        pid=$child
        wait "$pid" || status=$?
        break
    fi
done
if [[ -z "$pid" ]]; then
    wait -n -p pid || status=$?
fi
echo "${services[${pid:-0}]:-Unknown service} exited (status $status)" >&2
if (( status == 0 )); then
    status=1
fi
exit "$status"
