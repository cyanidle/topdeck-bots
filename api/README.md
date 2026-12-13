# cardsapi — карточный API MTG

Отдельный сервис (FastAPI) с карточной БД: каталог карт, печати Scryfall,
коллекция/продажа/вишлист, матчи трейд-бота, пользователи и распознавание
медиа движком [`cards/`](../cards/). Оба бота ходят сюда по HTTP; на боевом
хосте с ботами не остаётся карточных данных и не тратится CPU на распознавание
видео.

Публикуется на отдельном домашнем сервере (адрес и ssh-алиас — вне репо) как
**https://mtg.hardgrizz.art/api**, для TG-ботов — **https://mtg.hardgrizz.art/api/bots**
(тот же процесс и токен) через Apache (reverse proxy на `127.0.0.1:8090`);
DNS — запись `A mtg` в зоне `hardgrizz.art` (Cloudflare, dns-only), TLS —
существующий wildcard `*.hardgrizz.art`.

## Запуск

```bash
cd api
cp .env.example .env          # CARDS_TOKEN, пути, Scryfall
chmod 600 .env
./api.sh                      # venv по умолчанию ../auctions/.venv (CARDS_VENV — свой)
```

Сервис без `CARDS_TOKEN` не стартует: все `/v1/*` требуют
`Authorization: Bearer <token>`, открыт только `/healthz` (без данных).

## Устройство

```
cardsapi/
  config.py   — .env → Settings (CARDS_*)
  db.py       — CardsDatabase: схема карточной БД и вся логика (SQLite, WAL)
  service.py  — CardsApi: Scryfall-резолв имён/печатей, подсказки, скан, синк
  app.py      — FastAPI: auth, /v1/*, /healthz, фоновая синхронизация каталога
  client.py   — HttpCardsClient (aiohttp) и LocalCardsClient (in-process), общий
                интерфейс для ботов; Tools: tools/split_db.py
  schema.sql  — DDL карточной БД
```

Данные: `cards` (одна строка на имя, unique `name_norm`), `card_names` (каталог
подсказок), `sets`, `watchlist` (= вишлист аукцион-бота), `collection_cards`,
`sale_cards`, `prints_cache`, `trade_*` (матчи, скрытия, релеи), `users`.

### Эндпоинты `/v1`

| Группа | Что |
|---|---|
| `POST /users`, `GET /users/{id}`, `/users/{id}/windows`, `/users/{id}/mute` | регистрация и настройки уведомлений (`trade=true` — отметить участие в трейд-боте) |
| `GET /catalog/suggest` | подсказки: локальный каталог + Scryfall (кириллица — multilingual) |
| `POST /cards/resolve`, `GET /cards/find` | имя → карта (Scryfall exact/fuzzy/ru), локальный поиск |
| `POST /watchlist`, `GET /watchlist/{user}`, `DELETE /watchlist/{user}/{card}` | вишлист: добавить по запросу или готовой карте |
| `GET /prints/{set}/{number}`, `POST /prints/resolve` | печати Scryfall с кэшем (батчи ≤75, негативный кэш 7 дней) |
| `collection/*`, `sale/*` | коллекция и «продаю» (количества, переносы) |
| `trade/*` | матчи продавец↔вишлист, пуши, скрытия, контакты, релеи |
| `GET /sync/core`, `GET /sync/catalog` | зеркало для аукцион-бота: `rev`, карты/вишлист/пользователи, каталог |
| `POST /scan` | медиа в теле запроса → отчёт движка (503, если движок не собран) |

`/sync/core?since=<rev>` отдаёт `{"changed": false}`, если ничего не менялось:
ревизия растёт на каждой записи в карточные таблицы.

## Распознавание

`POST /v1/scan?name=media.mp4&stride=2` — тело запроса это сам файл. Нужен
собранный движок и индекс артов:

```bash
cmake -S ../cards -B ../cards/build -DCMAKE_BUILD_TYPE=Release && cmake --build ../cards/build -j
```

Без движка эндпоинт отвечает 503, остальное работает.

## Деплой

```bash
ssh <api-host>
cd ~/topdeck-bots && git pull --ff-only
cd api && ./deploy/install.sh          # юнит mtgapi.service + vhost (sudo) + проверка
```

`install.sh` создаёт `.env` (и генерирует `CARDS_TOKEN`), ставит
user-юнит `mtgapi.service`, кладёт `deploy/apache/mtg.conf` в
`/etc/apache2/sites-available`, включает сайт и перезагружает Apache. При
наличии `/data` ставит ещё `cards-backup.timer` — часовой бэкап
`api/data/cards.sqlite3` в `/data/backups/topdeck-bots/api/` (`--keep 48`).

OCR движка берёт `eng.traineddata` из системного tessdata (`tesseract-ocr-eng`);
если пакета нет, файл кладут в `~/.local/share/tessdata` — юнит уже передаёт
`TESSDATA_PREFIX=%h/.local/share/tessdata`.

Проверки:

```bash
systemctl --user is-active mtgapi.service
curl -sS http://127.0.0.1:8090/healthz
curl -sS https://mtg.hardgrizz.art/api/healthz
curl -sS https://mtg.hardgrizz.art/api/bots/healthz          # путь, которым ходят боты
journalctl --user -u mtgapi -n 50 --no-pager
```

Префикс срезается в двух местах, и это не конфликтует: vhost проксирует
`/api/bots/` и `/api/` на корень приложения (сам префикс до него не доходит), а
обёртка `MountPrefix` в `cardsapi/app.py` срезает те же префиксы, если запрос
пришёл целиком — поэтому эндпоинты доступны даже с ещё не обновлённым vhost.

## Переезд данных с общей БД ботов

Прод-БД ботов (`topbot.sqlite3`) разделяется один раз:

```bash
cd api
../auctions/.venv/bin/python -m tools.split_db \
    --source /path/to/topbot.sqlite3 \
    --cards-out data/cards.sqlite3 \
    --auction-out /path/to/auction.sqlite3
```

В `cards.sqlite3` уезжают карточные таблицы, в `auction.sqlite3` — лоты,
уведомления, цены и зеркало карточных таблиц (`cards`, `card_names`, `sets`,
`watchlist`, `users`), чтобы матчинг и уведомления работали сразу. Ревизии
синка проставляются так, что первый `sync` бота ничего не инвалидирует.

Дальше на ботах в `.env`: `CARDS_API_URL=https://mtg.hardgrizz.art/api/bots` и
`CARDS_API_TOKEN` (значение `CARDS_TOKEN` из `api/.env`), у аукцион-бота
`DB_PATH` указывает на разделённую `auction.sqlite3`. Оба бота на боевом хосте
поднимает один user-юнит `topdeck-bots.service`
(`auctions/deploy/run_bots.sh` → `topbot.sh` + `collection.sh`).

## Тесты

```bash
cd api && ../auctions/.venv/bin/python -m unittest discover -s tests -t .
```
