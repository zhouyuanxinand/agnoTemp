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

# Bash 的 wait -n 可能跳过启动时已经结束的任务。按 PID 检查并读取退出码，
# 再由 EXIT 钩子关闭另一个服务。任一服务自行正常退出也视为容器故障。
while true; do
    for child in "${!services[@]}"; do
        kill -0 "$child" 2>/dev/null && continue
        status=0
        wait "$child" || status=$?
        echo "${services[$child]} exited (status $status)" >&2
        unset "services[$child]"
        exit "$((status == 0 ? 1 : status))"
    done
    sleep 1
done
