# AGENTS.md — правила работы в репозитории topbot

## Коммиты

* **Каждая фича — отдельный коммит.** Одна законченная вещь (новая кнопка, новая команда, рефакторинг, правка доков по фиче) — один коммит. Не сваливай несколько несвязанных изменений в один коммит.
* Сообщение коммита: первая строка — короткое повелительное описание по-русски (`feat: …`, `fix: …`, `refactor: …`, `docs: …`, `test: …`), ниже — тело: что и зачем, если из первой строки это не очевидно.
* **Любую законченную и проверенную работу коммитим и пушим сразу**: `git add -A` → коммит → `git push origin main`. Готовые изменения не оставляем локально «на потом». `git commit --amend`/`rebase`/force-push опубликованных веток — только по прямой просьбе.
* Перед коммитом прогоняй тесты: `.venv/bin/python -m unittest discover -s tests -t .` (все зелёные) и `git status` — в индекс не должны попасть `.env`, `data/`, `deploy/xray.config.json`, `*.egg-info/`.

## Деплой

* **Закончил работу — на сервере должен крутиться актуальный код.** Прод живёт на боевом хосте (адрес — вне репо, `~/.ssh/config`) в `~/topdeck-bots`; один user-юнит `topdeck-bots.service` поднимает **оба** бота (`auctions/topbot.sh` и `collection/collection.sh` через `auctions/deploy/run_bots.sh`): Telegram и Scryfall доступны напрямую, туннель и `xray.service` там не нужны. После пуша: `ssh <prod-host> 'cd ~/topdeck-bots && git pull --ff-only && systemctl --user restart topdeck-bots.service'`, затем `systemctl --user is-active topdeck-bots.service` и `curl -sS http://127.0.0.1:8085/healthz` **на самом сервере**. Соединение до него флапает — для серии команд держите `ssh -M -S /tmp/cm-td -o ControlPersist=3600 -fN <prod-host>` и дальше ходите через `-S /tmp/cm-td`.
* **Карточные данные — в API на домашнем сервере** (`api/`, для ботов `https://mtg.hardgrizz.art/api/bots`; адрес и ssh-алиас — вне репо). Карточная БД живёт только там (`api/data/cards.sqlite3`); у бота в `.env` должны быть `CARDS_API_URL` и `CARDS_API_TOKEN`; каталог карт, вишлист и пользователи ходят через API, локальная `auction.sqlite3` держит лоты/уведомления/цены и зеркало карточных таблиц (`sync` раз в `CARDS_SYNC_INTERVAL_S`). Изменение вишлиста (в том числе из трейд-бота) подхватывается синком и сбрасывает `matched_hash` — перезапуск для этого не нужен. Обновляя API, не забудьте `cd api && git pull` + `systemctl --user restart mtgapi.service`. Если API лежит, бот продолжает работать по последнему зеркалу, а записи в вишлист падают с ошибкой в логе.
* Бэкапов на боевом хосте нет: он stateless — карточная БД живёт только на хосте с API (`cards-backup.timer`, каждый час в `/data/backups/topdeck-bots/api/`, отдельный диск), а `auction.sqlite3` (лоты, уведомления, цены, зеркало) собирается поллингом заново. Рядом с ней остаётся локальный снимок `data/auction.sqlite3.hourly` (`BACKUP_INTERVAL_S`) — просто для разбора инцидентов, наружу его никто не забирает. Юниты `topbot.service`, `topbot-backup.*`, `auction-backup.*`, `topdeck-pull.*` из репозитория удалены, `install.sh` снимает их с хоста.
* Правки схемы/данных (миграции в `Database._migrate`) тоже требуют рестарта: процесс держит старую схему в памяти. Перед рестартом с миграцией можно снять снимок: `cp data/auction.sqlite3.hourly` после старта бота или `tools/backup_db.py --db data/auction.sqlite3 --out /root/backups`. Копировать сырые `data/auction.sqlite3*` нельзя: часть данных в `-wal`.
* `/healthz` отвечает не сразу (15–30 с на старт), а изменения в кэше цен видны только после первого прогона `PricePoller` (запускается сразу после старта).

## Тесты и проверки

* Юнит-тесты — только `unittest` через venv, без pytest-фикстур: `.venv/bin/python -m unittest discover -s tests -t .`
* Живые проверки внешних API — через `run_command` и heredoc с `.venv/bin/python` (не через `run_python`: он запускает системный python3 без aiogram).
* Бот локально: `./topbot.sh` — тонкая обёртка (`exec .venv/bin/python -m topbot`, проверка `.venv`/`.env`, `cd` в корень), рассчитан на супервизор: без pid-файлов и демонизации, логи в stdout/stderr. Внутри — aiogram polling + поллеры аукционов/цен + планировщик окон + web-UI на `127.0.0.1:8080`; файл-лог приложения (JSON Lines) — `data/logs/bot.jsonl`.

## Код

* Внутренние DTO (лоты, предложения, карты, строки watchlist, счётчики, опросы) — **dataclass'ы в `topbot/models.py`**, а не plain dict; `sqlite3.Row` допустим только как сырой результат SQL.
* `models.py` импортирует `matching.normalize`, поэтому `matching.py` не должен импортировать `models` во время выполнения (только `if TYPE_CHECKING`).
* В `logging`-вызовах `extra={...}` нельзя использовать имена атрибутов `LogRecord` (`name`, `msg`, `args`, `module`, `filename`, `message`, `asctime`, `levelname`, `process`, `threadName`, `taskName`, …): `Logger.makeRecord` бросает `KeyError` и хендлер молча падает. Страж — `tests/test_log_extra.py`.
* Комментарии не пишем: код и сообщения коммитов должны быть понятны без них.
* Меняешь правила матчинга лотов (`topbot/matching.py`) — подними `MATCH_VERSION`: `Database` при старте сбрасывает `lots.matched_hash` при расхождении версии, иначе уже лежащие лоты останутся со старыми привязками.

## Документация

* Поведение бота описано в `docs/spec-product.md` (команды, кнопки, тексты), поллер — в `docs/spec-poller.md`, схема БД — в `docs/spec-data-model.md`. Меняешь поведение — правь соответствующий документ тем же коммитом.
