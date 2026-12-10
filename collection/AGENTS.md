# AGENTS.md — правила работы в `collection/`

## Запуск и проверки

* Бот локально: `./collection.sh` — venv по умолчанию берётся из
  `../auctions/.venv` (aiogram/aiohttp уже там), переопределяется `COLLECTION_VENV`.
  Рассчитан на супервизор: логи в stdout/stderr.
* `DB_PATH` — общая БД с ботом аукционов (`../auctions/data/topbot.sqlite3`):
  один `users`, один `watchlist` (вишлист), общий `cards`/`card_names`. Отдельную
  БД заводить нельзя — иначе матчи не увидят хотелки из аукцион-бота.
* Юнит-тесты — только unittest через venv: из `collection/` —
  `../auctions/.venv/bin/python -m unittest discover -s tests -t .`.
* Живые проверки движка — `CARDSCAN_SAMPLE_IMAGE=~/Documents/cards.jpg` даёт
  live-скан в `tests/test_scanner.py` (скипается без файла).
* В индекс не должны попасть `.env`, `data/`, `*.sqlite3*`.

## Код

* Максимальный шаринг с соседями: `topbot` (БД-базовый класс, `watchlist`,
  `upsert_card`, `CardCatalog`, Scryfall-клиент, `Card`, `normalize`, `plural`,
  логи, env-парсер) и ctypes-биндинг `cardscan` — пути до них добавляет
  `collectbot/__init__.py`, дублировать их код здесь нельзя.
* Списки: коллекция (`collection_cards`), продаю (`sale_cards`, печать
  `SET:номер` + `name_norm` для матчинга), вишлист (`watchlist` топбота, только
  имя карты). Матч — `watchlist.name_norm == sale_cards.name_norm`.
* Импорт (фото/видео/текст) ничего не пишет в БД сразу: он собирает
  `ImportSession` (`imports.py`) с лучшими догадками, даёт уточнить спорное и
  применяет пачку только по кнопке целевого списка. Логика — в `bot.py`
  (`_items_from_scan`, `_items_from_text`, `_apply_import`), тексты и кнопки —
  в `imports.py`.
* Списки рендерятся страницами (`PAGE_SIZE` в `imports.py`), под записью —
  `➖`/`➕`/`🗑` и `⇄` (перенос в другой список, `_move_item`).
* Пуш матчей — только `trade_users` (кто писал трейд-боту); фоновый
  `match_scan_loop` раз в 5 минут подхватывает хотелки, добавленные в
  аукцион-боте. Добавление хотелки обязано звать `invalidate_lot_matches`.
* Внутренние DTO — dataclass'ы в `models.py`, тексты матчей/подписей — в
  `matches.py`, тексты и кнопки импорта — в `imports.py`.
* Пользовательские медиа не храним: `TemporaryDirectory` → скан → удаление;
  в БД только идентичности печатей.
* Комментарии не пишем.

## Коммиты

Как в корневых правилах: одна законченная вещь — один коммит, сообщение
по-русски (`feat:`, `fix:`, `docs:`, `test:`), перед коммитом тесты зелёные.
