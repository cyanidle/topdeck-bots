from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Sequence

from topbot.matching import normalize
from topbot.models import Card, User, WatchlistItem

from .models import CollectionEntry, MatchedCard, MatchGroup, SaleCard

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
RELAY_TTL_S = 24 * 3600
NEGATIVE_TTL_S = 7 * 86400
SETS_SYNCED_KEY = "sets_synced_at"
CARD_NAMES_SYNCED_KEY = "card_names_synced_at"
NO_RU_KEY = "cards_without_ru"
CARDS_REV_KEY = "cards_rev"
CATALOG_REV_KEY = "catalog_rev"
WINDOWS_MIGRATION_KEY = "windows_migration_version"
WINDOWS_MIGRATION_VERSION = 1
RETIRED_WINDOWS = {10800: 300}

IDENTITY_SPLIT = re.compile(r"[:\s]+")
CODE_RE = re.compile(r"[A-Z0-9]{2,6}")
NUMBER_RE = re.compile(r"\d{1,4}[a-zA-Z★]?")

WATCH_MATCH_SQL = """
SELECT s.id AS sale_id, s.user_id AS seller_id, s.set_code AS set_code, s.number AS number,
       c.name_en AS name_en, c.name_ru AS name_ru, s.count AS sale_count,
       u.username AS seller_username, u.first_name AS seller_first_name
FROM watchlist AS w
JOIN cards AS c ON c.id = w.card_id
JOIN sale_cards AS s ON s.name_norm = c.name_norm AND s.name_norm != ''
JOIN users AS u ON u.id = s.user_id
WHERE w.user_id = ? AND s.user_id != w.user_id
ORDER BY s.user_id, c.name_en
"""

BUYERS_SQL = """
SELECT DISTINCT w.user_id AS buyer_id
FROM watchlist AS w
JOIN cards AS c ON c.id = w.card_id
JOIN sale_cards AS s ON s.name_norm = c.name_norm AND s.name_norm != ''
JOIN trade_users AS t ON t.user_id = w.user_id
WHERE s.id IN ({marks}) AND w.user_id != s.user_id
"""

log = logging.getLogger(__name__)


def normalize_number(number: str) -> str:
    text = number.strip()
    head = text.partition("/")[0].strip()
    digits = head.lstrip("0")
    return digits or text


def natural_number_key(number: str) -> tuple[int, str]:
    index = 0
    while index < len(number) and number[index].isdigit():
        index += 1
    return int(number[:index] or 0), number[index:]


def normalize_identity(text: str) -> tuple[str, str] | None:
    parts = IDENTITY_SPLIT.split(text.strip(), maxsplit=1)
    if len(parts) != 2:
        return None
    code = parts[0].strip().upper()
    number = normalize_number(parts[1])
    if not CODE_RE.fullmatch(code) or not NUMBER_RE.fullmatch(number):
        return None
    return code, number


def match_signature(cards: list[MatchedCard]) -> str:
    return ",".join(str(sale_id) for sale_id in sorted(card.sale_id for card in cards))


def score(name_norm: str, query_norm: str) -> int:
    if not query_norm:
        return 0
    if name_norm == query_norm:
        return 0
    if name_norm.startswith(query_norm):
        return 1
    if any(word.startswith(query_norm) for word in name_norm.split()):
        return 2
    if query_norm in name_norm:
        return 3
    return 99


class CardsDatabase:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        self._migrate()

    def close(self) -> None:
        self.conn.close()

    def _migrate(self) -> None:
        watchlist_columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(watchlist)")}
        if "price_threshold" in watchlist_columns:
            self.conn.execute("ALTER TABLE watchlist DROP COLUMN price_threshold")
        user_columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(users)")}
        for column in ("quiet_from", "quiet_to"):
            if column in user_columns:
                self.conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
        self._migrate_windows()

    def _migrate_windows(self) -> None:
        if self.meta_int(WINDOWS_MIGRATION_KEY) >= WINDOWS_MIGRATION_VERSION:
            return
        retired = set(RETIRED_WINDOWS)
        added = set(RETIRED_WINDOWS.values())
        for row in self.conn.execute("SELECT id, windows_json FROM users").fetchall():
            windows = {int(window) for window in json.loads(row["windows_json"])}
            migrated = (windows - retired) | added
            if migrated == windows:
                continue
            self.conn.execute("UPDATE users SET windows_json=? WHERE id=?",
                              (json.dumps(sorted(migrated, reverse=True)), row["id"]))
        self.set_meta(WINDOWS_MIGRATION_KEY, str(WINDOWS_MIGRATION_VERSION))

    def meta_int(self, key: str) -> int:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return int(row["value"]) if row else 0

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def _bump(self, key: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, '1') "
            "ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER) + 1",
            (key,),
        )

    def rev(self) -> int:
        return self.meta_int(CARDS_REV_KEY)

    def catalog_rev(self) -> int:
        return self.meta_int(CATALOG_REV_KEY)

    def ensure_user(self, user_id: int, username: str | None = None,
                    first_name: str | None = None) -> User:
        now = int(time.time())
        row = self.conn.execute("SELECT username, first_name FROM users WHERE id=?",
                                (user_id,)).fetchone()
        self.conn.execute(
            "INSERT INTO users(id, username, first_name, created_at, last_seen_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET username=COALESCE(excluded.username, users.username), "
            "first_name=COALESCE(excluded.first_name, users.first_name), last_seen_at=excluded.last_seen_at",
            (user_id, username, first_name, now, now),
        )
        if (row is None
                or (username if username is not None else row["username"]) != row["username"]
                or (first_name if first_name is not None else row["first_name"]) != row["first_name"]):
            self._bump(CARDS_REV_KEY)
        return self.get_user(user_id)

    def get_user(self, user_id: int) -> User:
        row = self.conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            raise KeyError(f"unknown user {user_id}")
        return User(
            id=row["id"],
            username=row["username"],
            windows=tuple(json.loads(row["windows_json"])),
            muted_until=row["muted_until"],
        )

    def user_rows(self) -> list[dict]:
        return [dict(row) for row in self.conn.execute(
            "SELECT id, username, first_name, tz, lang, windows_json, new_lot_alerts, muted_until,"
            " created_at, last_seen_at FROM users ORDER BY id")]

    def update_windows(self, user_id: int, windows: tuple[int, ...]) -> User:
        self.conn.execute("UPDATE users SET windows_json=? WHERE id=?",
                          (json.dumps(sorted(windows, reverse=True)), user_id))
        self._bump(CARDS_REV_KEY)
        return self.get_user(user_id)

    def update_mute(self, user_id: int, muted_until: int | None) -> User:
        self.conn.execute("UPDATE users SET muted_until=? WHERE id=?", (muted_until, user_id))
        self._bump(CARDS_REV_KEY)
        return self.get_user(user_id)

    def upsert_card(self, name_en: str, name_norm: str, *, name_ru: str | None = None,
                    oracle_id: str | None = None, scryfall_id: str | None = None,
                    set_code: str | None = None, collector_no: str | None = None,
                    image_url: str | None = None, source: str = "scryfall") -> int:
        now = int(time.time())
        self.conn.execute(
            "INSERT INTO cards(name_en, name_ru, name_norm, oracle_id, scryfall_id, set_code, collector_no,"
            " image_url, scryfall_ts, source) VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(name_norm) DO UPDATE SET name_en=excluded.name_en, "
            "name_ru=COALESCE(excluded.name_ru, cards.name_ru), image_url=COALESCE(excluded.image_url, cards.image_url)",
            (name_en, name_ru, name_norm, oracle_id, scryfall_id, set_code, collector_no, image_url, now, source),
        )
        self._bump(CARDS_REV_KEY)
        row = self.conn.execute("SELECT id FROM cards WHERE name_norm=?", (name_norm,)).fetchone()
        return int(row["id"])

    @staticmethod
    def _card(row: sqlite3.Row) -> Card:
        return Card(
            name_en=row["name_en"],
            name_ru=row["name_ru"],
            oracle_id=row["oracle_id"],
            scryfall_id=row["scryfall_id"],
            set_code=row["set_code"],
            collector_no=row["collector_no"],
            image_url=row["image_url"],
            id=int(row["id"]),
        )

    def card_rows(self) -> list[dict]:
        return [dict(row) for row in self.conn.execute(
            "SELECT id, name_en, name_ru, name_norm, oracle_id, scryfall_id, set_code, collector_no,"
            " image_url, scryfall_ts, source FROM cards ORDER BY id")]

    def find_card(self, query: str) -> Card | None:
        norm = normalize(query)
        if not norm:
            return None
        for sql in ("SELECT * FROM cards WHERE name_norm=?",
                    "SELECT * FROM cards WHERE name_norm LIKE ? ORDER BY length(name_norm)"):
            row = self.conn.execute(sql, (norm,) if "=?" in sql else (norm + "%",)).fetchone()
            if row is not None:
                return self._card(row)
        return None

    def add_to_watchlist(self, user_id: int, card_id: int) -> bool:
        try:
            self.conn.execute("INSERT INTO watchlist(user_id, card_id, created_at) VALUES(?,?,?)",
                              (user_id, card_id, int(time.time())))
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" not in str(exc):
                raise
            return False
        self._bump(CARDS_REV_KEY)
        return True

    def remove_from_watchlist(self, user_id: int, card_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM watchlist WHERE user_id=? AND card_id=?", (user_id, card_id))
        if cur.rowcount > 0:
            self._bump(CARDS_REV_KEY)
        return cur.rowcount > 0

    def watchlist(self, user_id: int) -> list[WatchlistItem]:
        rows = self.conn.execute(
            "SELECT w.id, c.id AS card_id, c.name_en, c.name_ru, c.image_url "
            "FROM watchlist w JOIN cards c ON c.id = w.card_id WHERE w.user_id=? ORDER BY c.name_en",
            (user_id,),
        ).fetchall()
        return [WatchlistItem(id=int(row["id"]), card_id=int(row["card_id"]), name_en=row["name_en"],
                              name_ru=row["name_ru"], image_url=row["image_url"]) for row in rows]

    def watchlist_rows(self) -> list[dict]:
        return [dict(row) for row in self.conn.execute(
            "SELECT id, user_id, card_id, note, created_at FROM watchlist ORDER BY id")]

    def counts(self) -> dict[str, int]:
        return {name: int(self.conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])
                for name, table in (("users", "users"), ("cards", "cards"), ("card_names", "card_names"),
                                    ("watchlist", "watchlist"), ("collection_cards", "collection_cards"),
                                    ("sale_cards", "sale_cards"), ("prints_cache", "prints_cache"))}

    def card_names_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) AS n FROM card_names").fetchone()["n"])

    def card_names_synced_at(self) -> int:
        return self.meta_int(CARD_NAMES_SYNCED_KEY)

    def store_names(self, names: Sequence[str], lang: str = "en") -> int:
        rows = [(name, normalize(name), lang) for name in names if name and name.strip()]
        try:
            self.conn.execute("BEGIN")
            self.conn.executemany("INSERT OR IGNORE INTO card_names(name, name_norm, lang) VALUES(?,?,?)", rows)
            self.conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (CARD_NAMES_SYNCED_KEY, str(int(time.time()))),
            )
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise
        self._bump(CATALOG_REV_KEY)
        return len(rows)

    def add_local_card(self, name_en: str, name_ru: str | None = None) -> None:
        rows = [(name_en, normalize(name_en), "en")]
        if name_ru:
            rows.append((name_ru, normalize(name_ru), "ru"))
        cur = self.conn.executemany("INSERT OR IGNORE INTO card_names(name, name_norm, lang) VALUES(?,?,?)", rows)
        if cur.rowcount > 0:
            self._bump(CATALOG_REV_KEY)

    def remember_card_name(self, name_en: str, name_ru: str | None) -> None:
        if not name_ru:
            return
        cur = self.conn.execute(
            "UPDATE cards SET name_ru=? WHERE name_norm=? AND (name_ru IS NULL OR name_ru='')",
            (name_ru, normalize(name_en)),
        )
        if cur.rowcount > 0:
            self._bump(CARDS_REV_KEY)
        self.add_local_card(name_en, name_ru)

    def search_names(self, query: str, limit: int = 8) -> list[str]:
        query_norm = normalize(query)
        if len(query_norm) < 2:
            return []
        rows = self.conn.execute(
            "SELECT name, name_norm FROM card_names WHERE name_norm LIKE ? LIMIT 400",
            (f"%{query_norm}%",),
        ).fetchall()
        ranked = sorted(((score(row["name_norm"], query_norm), len(row["name_norm"]), row["name"])
                         for row in rows))
        return [name for rank, _, name in ranked if rank < 99][:limit]

    def sets_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) AS n FROM sets").fetchone()["n"])

    def sets_synced_at(self) -> int:
        return self.meta_int(SETS_SYNCED_KEY)

    def save_sets(self, rows: Sequence[tuple[str, str]]) -> int:
        self.conn.executemany(
            "INSERT OR REPLACE INTO sets(code, name, name_norm) VALUES(?,?,?)",
            [(code, name, normalize(name)) for code, name in rows],
        )
        self.set_meta(SETS_SYNCED_KEY, str(int(time.time())))
        self._bump(CATALOG_REV_KEY)
        return len(rows)

    def card_name_rows(self) -> list[dict]:
        return [dict(row) for row in self.conn.execute(
            "SELECT name, name_norm, lang FROM card_names ORDER BY name")]

    def sets_rows(self) -> list[dict]:
        return [dict(row) for row in self.conn.execute("SELECT code, name, name_norm FROM sets ORDER BY code")]

    def without_ru(self) -> set[str]:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (NO_RU_KEY,)).fetchone()
        return set(json.loads(row["value"])) if row else set()

    def store_without_ru(self, names: set[str]) -> None:
        self.set_meta(NO_RU_KEY, json.dumps(sorted(names), ensure_ascii=False))

    def watchlist_cards_without_ru(self) -> list[tuple[int, str]]:
        rows = self.conn.execute(
            "SELECT DISTINCT c.id, c.name_en FROM cards c JOIN watchlist w ON w.card_id = c.id"
            " WHERE c.name_ru IS NULL OR c.name_ru = '' ORDER BY c.name_en").fetchall()
        return [(int(row["id"]), row["name_en"]) for row in rows]

    def get_card(self, user_id: int, set_code: str, number: str) -> CollectionEntry | None:
        row = self.conn.execute(
            "SELECT * FROM collection_cards WHERE user_id=? AND set_code=? AND number=?",
            (user_id, set_code, number),
        ).fetchone()
        return self._entry(row) if row else None

    @staticmethod
    def _entry(row: sqlite3.Row) -> CollectionEntry:
        return CollectionEntry(id=int(row["id"]), user_id=int(row["user_id"]), set_code=row["set_code"],
                               number=row["number"], count=int(row["count"]),
                               created_at=int(row["created_at"]), updated_at=int(row["updated_at"]))

    def entry_by_id(self, user_id: int, entry_id: int) -> CollectionEntry | None:
        row = self.conn.execute("SELECT * FROM collection_cards WHERE user_id=? AND id=?",
                                (user_id, entry_id)).fetchone()
        return self._entry(row) if row else None

    def change_count(self, user_id: int, set_code: str, number: str, delta: int) -> CollectionEntry | None:
        entry = self.get_card(user_id, set_code, number)
        now = int(time.time())
        if entry is None:
            if delta <= 0:
                return None
            self.conn.execute(
                "INSERT INTO collection_cards(user_id, set_code, number, count, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?)", (user_id, set_code, number, delta, now, now))
            log.info("collection insert", extra={"user": user_id, "set": set_code,
                                                 "number": number, "count": delta})
            return self.get_card(user_id, set_code, number)
        updated = entry.count + delta
        if updated <= 0:
            self.conn.execute("DELETE FROM collection_cards WHERE id=?", (entry.id,))
            log.info("collection delete", extra={"user": user_id, "set": set_code,
                                                 "number": number, "count": entry.count,
                                                 "reason": "count reached zero"})
            return None
        self.conn.execute("UPDATE collection_cards SET count=?, updated_at=? WHERE id=?",
                          (updated, now, entry.id))
        log.info("collection update", extra={"user": user_id, "set": set_code, "number": number,
                                             "count": updated, "delta": delta})
        return self.entry_by_id(user_id, entry.id)

    def remove_card(self, user_id: int, set_code: str, number: str) -> bool:
        cursor = self.conn.execute(
            "DELETE FROM collection_cards WHERE user_id=? AND set_code=? AND number=?",
            (user_id, set_code, number))
        log.info("collection delete", extra={"user": user_id, "set": set_code,
                                             "number": number, "found": cursor.rowcount > 0})
        return cursor.rowcount > 0

    def remove_by_id(self, user_id: int, entry_id: int) -> bool:
        cursor = self.conn.execute("DELETE FROM collection_cards WHERE user_id=? AND id=?",
                                   (user_id, entry_id))
        log.info("collection delete", extra={"user": user_id, "entry": entry_id,
                                             "found": cursor.rowcount > 0})
        return cursor.rowcount > 0

    def list_cards(self, user_id: int) -> list[CollectionEntry]:
        rows = self.conn.execute("SELECT * FROM collection_cards WHERE user_id=?", (user_id,)).fetchall()
        entries = [self._entry(row) for row in rows]
        entries.sort(key=lambda entry: (entry.set_code, natural_number_key(entry.number)))
        return entries

    def collection_total(self, user_id: int) -> int:
        row = self.conn.execute("SELECT COALESCE(SUM(count), 0) AS total FROM collection_cards"
                                " WHERE user_id=?", (user_id,)).fetchone()
        return int(row["total"])

    def cache_print(self, set_code: str, number: str, card: Card | None) -> None:
        self.conn.execute(
            "INSERT INTO prints_cache(set_code, number, name_en, name_ru, scryfall_id, image_url, resolved_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(set_code, number) DO UPDATE SET "
            "name_en=excluded.name_en, name_ru=excluded.name_ru, "
            "scryfall_id=excluded.scryfall_id, image_url=excluded.image_url, "
            "resolved_at=excluded.resolved_at",
            (set_code, number, card.name_en if card else None, card.name_ru if card else None,
             card.scryfall_id if card else None, card.image_url if card else None, int(time.time())),
        )
        log.debug("prints cache write", extra={"set": set_code, "number": number,
                                               "hit": card is not None})

    def cached_print(self, set_code: str, number: str) -> Card | None:
        row = self.conn.execute(
            "SELECT * FROM prints_cache WHERE set_code=? AND number=? AND name_en IS NOT NULL",
            (set_code, number)).fetchone()
        if row is None:
            return None
        return Card(name_en=row["name_en"], name_ru=row["name_ru"], scryfall_id=row["scryfall_id"],
                    set_code=set_code, collector_no=number, image_url=row["image_url"])

    def print_lookup_fresh(self, set_code: str, number: str, now: int | None = None) -> bool:
        row = self.conn.execute(
            "SELECT name_en, resolved_at FROM prints_cache WHERE set_code=? AND number=?",
            (set_code, number)).fetchone()
        if row is None:
            return False
        if row["name_en"]:
            return True
        now = int(time.time()) if now is None else now
        return now - int(row["resolved_at"]) < NEGATIVE_TTL_S

    def add_sale(self, user_id: int, set_code: str, number: str, *, name_norm: str = "",
                 name_en: str | None = None, name_ru: str | None = None,
                 count: int = 1) -> SaleCard:
        if count < 1:
            raise ValueError("count must be >= 1")
        now = int(time.time())
        self.conn.execute(
            "INSERT INTO sale_cards(user_id, set_code, number, name_norm, name_en, name_ru, count,"
            " created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id, set_code, number) DO UPDATE SET "
            "count=sale_cards.count+excluded.count, "
            "name_en=COALESCE(excluded.name_en, sale_cards.name_en), "
            "name_ru=COALESCE(excluded.name_ru, sale_cards.name_ru), "
            "name_norm=CASE WHEN excluded.name_norm != '' THEN excluded.name_norm"
            " ELSE sale_cards.name_norm END, "
            "updated_at=excluded.updated_at",
            (user_id, set_code, number, name_norm or "", name_en, name_ru, count, now, now),
        )
        entry = self.sale_by_key(user_id, set_code, number)
        log.info("sale insert", extra={"user": user_id, "key": entry.identity, "count": entry.count,
                                       "name": entry.name_norm or None})
        return entry

    @staticmethod
    def _sale(row: sqlite3.Row) -> SaleCard:
        return SaleCard(id=int(row["id"]), user_id=int(row["user_id"]), set_code=row["set_code"],
                        number=row["number"], name_norm=row["name_norm"] or "",
                        name_en=row["name_en"], name_ru=row["name_ru"], count=int(row["count"]),
                        created_at=int(row["created_at"]), updated_at=int(row["updated_at"]))

    def sale_by_key(self, user_id: int, set_code: str, number: str) -> SaleCard | None:
        row = self.conn.execute("SELECT * FROM sale_cards WHERE user_id=? AND set_code=? AND number=?",
                                (user_id, set_code, number)).fetchone()
        return self._sale(row) if row else None

    def sale_by_id(self, user_id: int, entry_id: int) -> SaleCard | None:
        row = self.conn.execute("SELECT * FROM sale_cards WHERE user_id=? AND id=?",
                                (user_id, entry_id)).fetchone()
        return self._sale(row) if row else None

    def change_sale_count(self, user_id: int, entry_id: int, delta: int) -> SaleCard | None:
        entry = self.sale_by_id(user_id, entry_id)
        if entry is None:
            return None
        updated = entry.count + delta
        if updated <= 0:
            self.remove_sale(user_id, entry_id)
            return None
        self.conn.execute("UPDATE sale_cards SET count=?, updated_at=? WHERE id=?",
                          (updated, int(time.time()), entry_id))
        log.info("sale update", extra={"user": user_id, "key": entry.identity,
                                       "count": updated, "delta": delta})
        return self.sale_by_id(user_id, entry_id)

    def remove_sale(self, user_id: int, entry_id: int) -> SaleCard | None:
        entry = self.sale_by_id(user_id, entry_id)
        if entry is None:
            return None
        self.conn.execute("DELETE FROM sale_cards WHERE user_id=? AND id=?", (user_id, entry_id))
        log.info("sale delete", extra={"user": user_id, "key": entry.identity})
        return entry

    def list_sale(self, user_id: int) -> list[SaleCard]:
        rows = self.conn.execute("SELECT * FROM sale_cards WHERE user_id=?", (user_id,)).fetchall()
        entries = [self._sale(row) for row in rows]
        entries.sort(key=lambda entry: (entry.set_code, natural_number_key(entry.number), entry.name_norm))
        return entries

    def sale_total(self, user_id: int) -> int:
        row = self.conn.execute("SELECT COALESCE(SUM(count), 0) AS total FROM sale_cards"
                                " WHERE user_id=?", (user_id,)).fetchone()
        return int(row["total"])

    def fill_sale_names(self, user_id: int, names: dict[tuple[str, str], Card]) -> int:
        filled = 0
        for (set_code, number), card in names.items():
            if card is None or not card.name_en:
                continue
            cursor = self.conn.execute(
                "UPDATE sale_cards SET name_norm=?, name_en=?, name_ru=? "
                "WHERE user_id=? AND set_code=? AND number=? AND name_norm=''",
                (card.name_norm, card.name_en, card.name_ru, user_id, set_code, number))
            filled += cursor.rowcount
        if filled:
            log.info("sale names filled", extra={"user": user_id, "entries": filled})
        return filled

    def sales_without_name(self, user_id: int) -> list[tuple[str, str]]:
        rows = self.conn.execute(
            "SELECT set_code, number FROM sale_cards WHERE user_id=? AND name_norm=''",
            (user_id,)).fetchall()
        return [(row["set_code"], row["number"]) for row in rows]

    def find_trade_matches(self, buyer_id: int) -> list[MatchGroup]:
        rows = self.conn.execute(WATCH_MATCH_SQL, (buyer_id,)).fetchall()
        ignored = self.ignored_sellers(buyer_id)
        groups: dict[int, dict] = {}
        for row in rows:
            seller_id = int(row["seller_id"])
            group = groups.setdefault(seller_id, {"username": row["seller_username"],
                                                  "first_name": row["seller_first_name"],
                                                  "cards": {}})
            sale_id = int(row["sale_id"])
            group["cards"][sale_id] = MatchedCard(
                sale_id=sale_id, set_code=row["set_code"], number=row["number"],
                name_en=row["name_en"], name_ru=row["name_ru"], count=int(row["sale_count"]))
        result: list[MatchGroup] = []
        for seller_id, group in groups.items():
            cards = sorted(group["cards"].values(),
                           key=lambda card: (card.name_en or "", card.set_code or "", card.number or ""))
            result.append(MatchGroup(seller_id=seller_id, username=group["username"],
                                     first_name=group["first_name"], cards=tuple(cards),
                                     signature=match_signature(cards),
                                     ignored=seller_id in ignored))
        result.sort(key=lambda item: (-item.count, item.seller_id))
        return result

    def matching_buyers(self, sale_ids: list[int]) -> list[int]:
        if not sale_ids:
            return []
        marks = ",".join("?" for _ in sale_ids)
        rows = self.conn.execute(BUYERS_SQL.format(marks=marks), tuple(sale_ids)).fetchall()
        return [int(row["buyer_id"]) for row in rows]

    def mark_trade_user(self, user_id: int) -> None:
        self.conn.execute("INSERT OR IGNORE INTO trade_users(user_id, created_at) VALUES(?,?)",
                          (user_id, int(time.time())))

    def trade_user_ids(self) -> list[int]:
        return [int(row["user_id"]) for row in self.conn.execute(
            "SELECT user_id FROM trade_users ORDER BY user_id")]

    def match_updates(self, buyer_id: int) -> list[MatchGroup]:
        groups = self.find_trade_matches(buyer_id)
        stored = {int(row["seller_id"]): row["signature"] for row in self.conn.execute(
            "SELECT seller_id, signature FROM trade_match_pushes WHERE user_id=?", (buyer_id,))}
        current = {group.seller_id for group in groups}
        for seller_id in [sid for sid in stored if sid not in current]:
            self.conn.execute("DELETE FROM trade_match_pushes WHERE user_id=? AND seller_id=?",
                              (buyer_id, seller_id))
        updates: list[MatchGroup] = []
        for group in groups:
            if group.ignored:
                continue
            known = set(filter(None, (stored.get(group.seller_id) or "").split(",")))
            if any(str(card.sale_id) not in known for card in group.cards):
                updates.append(group)
        return updates

    def record_match_push(self, buyer_id: int, seller_id: int, signature: str) -> None:
        self.conn.execute(
            "INSERT INTO trade_match_pushes(user_id, seller_id, signature, pushed_at) VALUES(?,?,?,?) "
            "ON CONFLICT(user_id, seller_id) DO UPDATE SET signature=excluded.signature, "
            "pushed_at=excluded.pushed_at",
            (buyer_id, seller_id, signature, int(time.time())))

    def ignored_sellers(self, user_id: int) -> set[int]:
        return {int(row["seller_id"]) for row in self.conn.execute(
            "SELECT seller_id FROM trade_ignores WHERE user_id=?", (user_id,))}

    def ignore_seller(self, user_id: int, seller_id: int) -> bool:
        cursor = self.conn.execute(
            "INSERT OR IGNORE INTO trade_ignores(user_id, seller_id, created_at) VALUES(?,?,?)",
            (user_id, seller_id, int(time.time())))
        added = cursor.rowcount > 0
        log.info("trade match ignored", extra={"user": user_id, "seller": seller_id, "new": added})
        return added

    def unignore_all(self, user_id: int) -> int:
        cursor = self.conn.execute("DELETE FROM trade_ignores WHERE user_id=?", (user_id,))
        if cursor.rowcount:
            log.info("trade ignores cleared", extra={"user": user_id, "count": cursor.rowcount})
        return cursor.rowcount

    def record_contact(self, user_id: int, other_id: int) -> None:
        now = int(time.time())
        self.conn.execute("INSERT OR IGNORE INTO trade_contacts(user_id, other_id, created_at)"
                          " VALUES(?,?,?)", (user_id, other_id, now))
        self.conn.execute("INSERT OR IGNORE INTO trade_contacts(user_id, other_id, created_at)"
                          " VALUES(?,?,?)", (other_id, user_id, now))

    def contact_known(self, user_id: int, other_id: int) -> bool:
        row = self.conn.execute("SELECT 1 FROM trade_contacts WHERE user_id=? AND other_id=?",
                                (user_id, other_id)).fetchone()
        return row is not None

    def set_relay(self, from_id: int, to_id: int) -> None:
        self.conn.execute(
            "INSERT INTO trade_relays(from_id, to_id, created_at) VALUES(?,?,?) "
            "ON CONFLICT(from_id) DO UPDATE SET to_id=excluded.to_id, created_at=excluded.created_at",
            (from_id, to_id, int(time.time())))

    def relay_target(self, from_id: int, now: int | None = None) -> int | None:
        row = self.conn.execute("SELECT to_id, created_at FROM trade_relays WHERE from_id=?",
                                (from_id,)).fetchone()
        if row is None:
            return None
        now = int(time.time()) if now is None else now
        if now - int(row["created_at"]) > RELAY_TTL_S:
            self.clear_relay(from_id)
            return None
        return int(row["to_id"])

    def clear_relay(self, from_id: int) -> None:
        self.conn.execute("DELETE FROM trade_relays WHERE from_id=?", (from_id,))
