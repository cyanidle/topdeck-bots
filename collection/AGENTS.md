# AGENTS.md — правила работы в `collection/`

## Запуск и проверки

* Бот локально: `./collection.sh` — venv по умолчанию берётся из
  `../auctions/.venv` (aiogram/aiohttp уже там), переопределяется `COLLECTION_VENV`.
  Рассчитан на супервизор: логи в stdout/stderr.
* `CARDS_API_URL` — адрес карточного API (`https://mtg.hardgrizz.art/api/bots`) + `CARDS_API_TOKEN`.
  С этими переменными все карточные данные и распознавание живут в API: своей БД у
  бота нет, движок `cards/` на этой машине не нужен. Пустой URL — локальный режим
  для разработки (`CARDS_DB_PATH`, локальный движок).
* Юнит-тесты — только unittest через venv: из `collection/` —
  `../auctions/.venv/bin/python -m unittest discover -s tests -t .`.
* В индекс не должны попасть `.env`, `data/`, `*.sqlite3*`.

## Код

* Максимальный шаринг с соседями: `cardsapi` (клиент API, DTO,
  `normalize_identity`/`normalize_number`, `LocalCardsClient` для тестов) и
  `topbot` (`plural`, `normalize`, `Card`, логи, env-парсер). Пути до них
  добавляет `collectbot/__init__.py`, дублировать их код здесь нельзя.
* Все обращения к данным — через `ctx.cards` (`init_context(settings, cards, bot)`);
  синхронного `db` в боте больше нет. Прямой SQL в боте не пишем.
* Списки: коллекция (`collection_cards`), продаю (`sale_cards`, печать
  `SET:номер` + `name_norm` для матчинга), вишлист (`watchlist`, только имя
  карты). Матч — `watchlist.name_norm == sale_cards.name_norm`; считает API.
* Регистрация пользователя и отметка «писал трейд-боту» — middleware `UserSync`
  одним вызовом `ensure_user(trade=True)` на апдейт; в хендлерах этого не делаем.
* Импорт (фото/видео/текст) ничего не пишет в БД сразу: он собирает
  `ImportSession` (`imports.py`) с лучшими догадками, даёт уточнить спорное и
  применяет пачку только по кнопке целевого списка. Логика — в `bot.py`
  (`_items_from_scan`, `_items_from_text`, `_apply_import`), тексты и кнопки —
  в `imports.py`.
* Списки рендерятся страницами (`PAGE_SIZE` в `imports.py`), под записью —
  `➖`/`➕`/`🗑` и `⇄` (перенос в другой список, `_move_item`).
* Пуш матчей — только `trade_users` (кто писал трейд-боту); фоновый
  `match_scan_loop` раз в 5 минут подхватывает хотелки, добавленные в
  аукцион-боте. `invalidate_lot_matches` бот не зовёт: аукцион-бот сам видит
  изменение вишлиста при синке зеркала.
* Внутренние DTO — dataclass'ы в `models.py` (реэкспорт из `cardsapi.models`),
  тексты матчей/подписей — в `matches.py`, тексты и кнопки импорта — в `imports.py`.
* Пользовательские медиа не храним: `TemporaryDirectory` → загрузка в API → удаление;
  в БД только идентичности печатей.
* Комментарии не пишем.

## Коммиты

Как в корневых правилах: одна законченная вещь — один коммит, сообщение
по-русски (`feat:`, `fix:`, `docs:`, `test:`), перед коммитом тесты зелёные.
