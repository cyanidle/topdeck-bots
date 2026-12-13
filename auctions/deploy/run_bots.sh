#!/usr/bin/env bash
# Один супервизор на оба бота: процесс живёт, пока живы оба, и падает вместе с
# первым упавшим — целиком перезапускает его `topdeck-bots.service`
# (Restart=always). SIGTERM от systemd передаётся обоим ботам.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
pids=()

stop_children() {
    trap - TERM INT
    for pid in "${pids[@]}"; do
        kill -TERM "$pid" 2>/dev/null || true
    done
    for pid in "${pids[@]}"; do
        wait "$pid" 2>/dev/null || true
    done
}
trap stop_children TERM INT

"$ROOT/auctions/topbot.sh" &
pids+=($!)
"$ROOT/collection/collection.sh" &
pids+=($!)

wait -n
status=$?
echo "бот завершился (код $status), останавливаю второго" >&2
stop_children
exit "$status"
