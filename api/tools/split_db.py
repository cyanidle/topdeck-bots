"""Разделяет общую БД ботов на карточную (API) и аукционную (боевой хост).

Было: один `topbot.sqlite3`, где оба бота жили в одних таблицах. Стало:
* `cards.sqlite3` — источник истины карточных данных (каталог, вишлист,
  коллекция, продажа, трейд, пользователи) для `api/`;
* `auction.sqlite3` — локальная БД аукцион-бота: лоты, уведомления, цены плюс
  зеркало карточных таблиц (cards, card_names, sets, watchlist, users), чтобы
  матчинг и уведомления продолжали работать локальными SQL-джойнами.

Пример:

    cd api
    ../auctions/.venv/bin/python -m tools.split_db \
        --source /path/to/topbot.sqlite3 --cards-out data/cards.sqlite3 \
        --auction-out /path/to/auction.sqlite3
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

from cardsapi.db import CATALOG_REV_KEY, CARDS_REV_KEY, CardsDatabase
from topbot.db import CARDS_SYNC_REV_KEY, CATALOG_SYNC_REV_KEY, CATALOG_SYNC_TS_KEY, Database

CARDS_TABLES = ("users", "cards", "card_names", "sets", "watchlist", "collection_cards",
                "prints_cache", "sale_cards", "trade_users", "trade_ignores",
                "trade_match_pushes", "trade_contacts", "trade_relays")
AUCTION_TABLES = ("users", "cards", "card_names", "sets", "watchlist",
                  "lots", "lot_items", "lot_cards", "notifications", "lot_ignores",
                  "poll_runs", "card_offers", "card_price_sync")


def table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    return row is not None


def copy_tables(conn: sqlite3.Connection, source: Path, tables) -> dict[str, int]:
    conn.execute("ATTACH DATABASE ? AS src", (str(source),))
    counts: dict[str, int] = {}
    try:
        for table in tables:
            if not table_exists(conn, table):
                counts[table] = 0
                continue
            src_cols = {row[1] for row in conn.execute(f"PRAGMA src.table_info({table})")}
            dst_cols = table_columns(conn, table)
            cols = [name for name in dst_cols if name in src_cols]
            if not cols:
                counts[table] = 0
                continue
            column_list = ", ".join(cols)
            conn.execute(f"INSERT OR REPLACE INTO {table}({column_list})"
                         f" SELECT {column_list} FROM src.{table}")
            counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        conn.execute("DETACH DATABASE src")
    return counts


def split(source: Path, cards_out: Path, auction_out: Path, force: bool = False) -> dict:
    if not source.is_file():
        raise SystemExit(f"source db not found: {source}")
    for path in (cards_out, auction_out):
        if path.exists():
            if not force:
                raise SystemExit(f"{path} already exists (use --force)")
            for suffix in ("", "-wal", "-shm"):
                Path(str(path) + suffix).unlink(missing_ok=True)
    cards_out.parent.mkdir(parents=True, exist_ok=True)
    auction_out.parent.mkdir(parents=True, exist_ok=True)

    cards = CardsDatabase(str(cards_out))
    auction = Database(str(auction_out))
    try:
        cards_counts = copy_tables(cards.conn, source, CARDS_TABLES)
        auction_counts = copy_tables(auction.conn, source, AUCTION_TABLES)
        cards.set_meta(CARDS_REV_KEY, "1")
        cards.set_meta(CATALOG_REV_KEY, "1")
        auction.set_meta(CARDS_SYNC_REV_KEY, "1")
        auction.set_meta(CATALOG_SYNC_REV_KEY, "1")
        auction.set_meta(CATALOG_SYNC_TS_KEY, str(int(time.time())))
        return {"cards": cards_counts, "auction": auction_counts}
    finally:
        cards.close()
        auction.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Разделить общую БД ботов на карточную и аукционную")
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--cards-out", required=True, type=Path)
    parser.add_argument("--auction-out", required=True, type=Path)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    result = split(args.source, args.cards_out, args.auction_out, args.force)
    for target, counts in result.items():
        print(f"== {target}")
        for table, rows in counts.items():
            print(f"   {table:20} {rows}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
