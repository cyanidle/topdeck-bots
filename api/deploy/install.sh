#!/usr/bin/env bash
# Установка карточного API на хосте с API: юнит systemd + vhost Apache.
# Запускать на сервере из ~/topdeck-bots/api. Для Apache нужен sudo.
set -euo pipefail
DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"

if [[ ! -f .env ]]; then
  cp .env.example .env
  chmod 600 .env
  echo "создан .env из .env.example"
fi
mkdir -p data/logs

if ! grep -Eq '^CARDS_TOKEN=[^r]' .env || grep -Eq '^CARDS_TOKEN=replace-me$' .env || ! grep -q '^CARDS_TOKEN=' .env; then
  token="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  if grep -q '^CARDS_TOKEN=' .env; then
    sed -i "s|^CARDS_TOKEN=.*|CARDS_TOKEN=${token}|" .env
  else
    printf '\nCARDS_TOKEN=%s\n' "$token" >> .env
  fi
  echo "CARDS_TOKEN сгенерирован в $DIR/.env"
fi

echo "== юнит mtgapi.service"
install -m 644 deploy/mtgapi.service "$HOME/.config/systemd/user/mtgapi.service"
systemctl --user daemon-reload
systemctl --user enable --now mtgapi.service

if [[ -d /data ]]; then
  echo "== юниты часового бэкапа карточной БД"
  install -m 644 deploy/cards-backup.service deploy/cards-backup.timer "$HOME/.config/systemd/user/"
  systemctl --user daemon-reload
  systemctl --user enable --now cards-backup.timer
else
  echo "нет /data: часовой бэкап cards-backup.timer не ставится"
fi

echo "== vhost Apache"
sudo install -m 644 deploy/apache/mtg.conf /etc/apache2/sites-available/mtg.conf
sudo a2ensite mtg >/dev/null
sudo apache2ctl configtest
sudo systemctl reload apache2

port="$(sed -n 's/^CARDS_PORT=//p' .env | head -1)"
port="${port:-8090}"
sleep 2
echo "== проверка"
systemctl --user is-active mtgapi.service || true
curl -fsS "http://127.0.0.1:${port}/healthz" && echo

cat <<'TEXT'

Готово. Дальше на ботах в их .env:

  CARDS_API_URL=https://mtg.hardgrizz.art/api/bots
  CARDS_API_TOKEN=<значение CARDS_TOKEN из api/.env>

Сам API опубликован под https://mtg.hardgrizz.art/api (корень домена закрыт).
Токен: см. api/.env на этом сервере (в логи и git не попадает).
TEXT
