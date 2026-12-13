#!/usr/bin/env bash
# Установка user-юнитов боевого хоста: один topdeck-bots.service поднимает оба бота
# (topbot + collectbot через deploy/run_bots.sh). Ожидает репозиторий в ~/topdeck-bots
# (пути в юнитах — %h/topdeck-bots/...). Ставится только то, что есть на хосте:
# xray.service — при найденном бинарнике Xray. Бэкапов здесь нет: карточная БД
# живёт на хосте с API, аукционная собирается поллингом заново.
#   ./deploy/systemd/install.sh        — поставить и включить
#   ./deploy/systemd/install.sh --now  — плюс сразу перезапустить
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TARGET="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT="topdeck-bots.service"
DROPIN="$TARGET/$UNIT.d"

if [ $# -gt 0 ] && [ "${1:-}" != "--now" ]; then
    echo "usage: $0 [--now]" >&2
    exit 2
fi

find_xray() {
    local candidates=("${XRAY_BIN:-}" "$ROOT/vendor/xray" "/usr/local/bin/xray" "$(command -v xray || true)")
    for candidate in "${candidates[@]}"; do
        if [ -n "$candidate" ] && [ -x "$candidate" ]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

UNITS=("$UNIT")
ENABLE=("$UNIT")
STOPPED=(topbot.service)

if find_xray >/dev/null; then
    UNITS+=(xray.service)
    ENABLE+=(xray.service)
    mkdir -p "$DROPIN"
    printf '[Unit]\nAfter=xray.service\nWants=xray.service\n' > "$DROPIN/xray.conf"
    echo "xray найден: ставлю xray.service и зависимость в $UNIT"
else
    rm -f "$DROPIN/xray.conf"
    rmdir "$DROPIN" 2>/dev/null || true
    STOPPED+=(xray.service)
    echo "xray не найден: xray.service не ставится, боты ходят напрямую"
fi

STOPPED+=(topbot-backup.timer auction-backup.timer topdeck-pull.timer)

mkdir -p "$TARGET"
for unit in "${UNITS[@]}"; do
    cp "$ROOT/deploy/systemd/$unit" "$TARGET/$unit"
done

rm -f "$TARGET/topbot.service" "$TARGET/topbot-backup.service" "$TARGET/topbot-backup.timer" \
      "$TARGET/auction-backup.service" "$TARGET/auction-backup.timer" \
      "$TARGET/topdeck-pull.service" "$TARGET/topdeck-pull.timer"
systemctl --user daemon-reload
systemctl --user enable "${ENABLE[@]}"
if [ ${#STOPPED[@]} -gt 0 ]; then
    systemctl --user disable --now "${STOPPED[@]}" 2>/dev/null || true
fi

loginctl enable-linger "$USER" || echo "WARN: не удалось включить linger — юниты остановятся после logout" >&2

if [ "${1:-}" = "--now" ]; then
    if [ -f "$TARGET/xray.service" ]; then
        systemctl --user restart xray.service
    fi
    systemctl --user restart "$UNIT"
fi

systemctl --user --no-pager list-units 'topdeck-bots*' 'xray*' || true
