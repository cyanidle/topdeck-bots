from __future__ import annotations

import logging
import re
import sqlite3
import time

from topbot.db import Database as TopbotDatabase
from topbot.models import Card

from .models import CollectionEntry, MatchGroup, MatchedCard, SaleCard

RELAY_TTL_S = 24 * 3600

COLLECTION_SCHEMA = """
CREATE TABLE IF NOT EXISTS collection_cards(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    set_code TEXT NOT NULL,
    number TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE(user_id, set_code, number)
);
CREATE INDEX IF NOT EXISTS collection_cards_user ON collection_cards(user_id);
CREATE TABLE IF NOT EXISTS prints_cache(
    set_code TEXT NOT NULL,
    number TEXT NOT NULL,
    name_en TEXT,
    name_ru TEXT,
    scryfall_id TEXT,
    image_url TEXT,
    resolved_at INTEGER NOT NULL,
    PRIMARY KEY(set_code, number)
);
CREATE TABLE IF NOT EXISTS sale_cards(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    set_code TEXT NOT NULL,
    number TEXT NOT NULL,
    name_norm TEXT NOT NULL DEFAULT '',
    name_en TEXT,
    name_ru TEXT,
    count INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE(user_id, set_code, number)
);
CREATE INDEX IF NOT EXISTS sale_cards_user ON sale_cards(user_id);
CREATE INDEX IF NOT EXISTS sale_cards_name ON sale_cards(name_norm);
CREATE TABLE IF NOT EXISTS trade_users(
    user_id INTEGER PRIMARY KEY,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS trade_ignores(
    user_id INTEGER NOT NULL,
    seller_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, seller_id)
);
CREATE TABLE IF NOT EXISTS trade_match_pushes(
    user_id INTEGER NOT NULL,
    seller_id INTEGER NOT NULL,
    signature TEXT NOT NULL,
    pushed_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, seller_id)
);
CREATE TABLE IF NOT EXISTS trade_contacts(
    user_id INTEGER NOT NULL,
    other_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, other_id)
);
CREATE TABLE IF NOT EXISTS trade_relays(
    from_id INTEGER PRIMARY KEY,
    to_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
"""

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

NEGATIVE_TTL_S = 7 * 86400
IDENTITY_SPLIT = re.compile(r"[:\s]+")
CODE_RE = re.compile(r"[A-Z0-9]{2,6}")
NUMBER_RE = re.compile(r"\d{1,4}[a-zA-Z★]?")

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


class CollectDatabase(TopbotDatabase):
    def __init__(self, path: str):
        super().__init__(path)
        self.conn.executescript(COLLECTION_SCHEMA)

    @staticmethod
    def _entry(row: sqlite3.Row) -> CollectionEntry:
        return CollectionEntry(
            id=int(row["id"]),
            user_id=int(row["user_id"]),
            set_code=row["set_code"],
            number=row["number"],
            count=int(row["count"]),
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
        )

    def get_card(self, user_id: int, set_code: str, number: str) -> CollectionEntry | None:
        row = self.conn.execute(
            "SELECT * FROM collection_cards WHERE user_id=? AND set_code=? AND number=?",
            (user_id, set_code, number),
        ).fetchone()
        return self._entry(row) if row else None

    def entry_by_id(self, user_id: int, entry_id: int) -> CollectionEntry | None:
        row = self.conn.execute(
            "SELECT * FROM collection_cards WHERE user_id=? AND id=?",
            (user_id, entry_id),
        ).fetchone()
        return self._entry(row) if row else None

    def change_count(self, user_id: int, set_code: str, number: str,
                     delta: int) -> CollectionEntry | None:
        entry = self.get_card(user_id, set_code, number)
        now = int(time.time())
        if entry is None:
            if delta <= 0:
                return None
            self.conn.execute(
                "INSERT INTO collection_cards(user_id, set_code, number, count, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (user_id, set_code, number, delta, now, now),
            )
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
        self.conn.execute(
            "UPDATE collection_cards SET count=?, updated_at=? WHERE id=?",
            (updated, now, entry.id),
        )
        log.info("collection update", extra={"user": user_id, "set": set_code, "number": number,
                                             "count": updated, "delta": delta})
        return self.entry_by_id(user_id, entry.id)

    def remove_card(self, user_id: int, set_code: str, number: str) -> bool:
        cursor = self.conn.execute(
            "DELETE FROM collection_cards WHERE user_id=? AND set_code=? AND number=?",
            (user_id, set_code, number),
        )
        removed = cursor.rowcount > 0
        log.info("collection delete", extra={"user": user_id, "set": set_code,
                                             "number": number, "found": removed})
        return removed

    def remove_by_id(self, user_id: int, entry_id: int) -> bool:
        cursor = self.conn.execute(
            "DELETE FROM collection_cards WHERE user_id=? AND id=?",
            (user_id, entry_id),
        )
        removed = cursor.rowcount > 0
        log.info("collection delete", extra={"user": user_id, "entry": entry_id, "found": removed})
        return removed

    def list_cards(self, user_id: int) -> list[CollectionEntry]:
        rows = self.conn.execute(
            "SELECT * FROM collection_cards WHERE user_id=?",
            (user_id,),
        ).fetchall()
        entries = [self._entry(row) for row in rows]
        entries.sort(key=lambda entry: (entry.set_code, natural_number_key(entry.number)))
        return entries

    def collection_total(self, user_id: int) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(count), 0) AS total FROM collection_cards WHERE user_id=?",
            (user_id,),
        ).fetchone()
        return int(row["total"])

    def cache_print(self, set_code: str, number: str, card: Card | None) -> None:
        self.conn.execute(
            "INSERT INTO prints_cache(set_code, number, name_en, name_ru, scryfall_id, image_url, resolved_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(set_code, number) DO UPDATE SET "
            "name_en=excluded.name_en, name_ru=excluded.name_ru, "
            "scryfall_id=excluded.scryfall_id, image_url=excluded.image_url, "
            "resolved_at=excluded.resolved_at",
            (
                set_code,
                number,
                card.name_en if card else None,
                card.name_ru if card else None,
                card.scryfall_id if card else None,
                card.image_url if card else None,
                int(time.time()),
            ),
        )
        log.debug("prints cache write", extra={"set": set_code, "number": number,
                                               "hit": card is not None})

    def cached_print(self, set_code: str, number: str) -> Card | None:
        row = self.conn.execute(
            "SELECT * FROM prints_cache WHERE set_code=? AND number=? AND name_en IS NOT NULL",
            (set_code, number),
        ).fetchone()
        if row is None:
            return None
        return Card(
            name_en=row["name_en"],
            name_ru=row["name_ru"],
            scryfall_id=row["scryfall_id"],
            set_code=set_code,
            collector_no=number,
            image_url=row["image_url"],
        )

    def print_lookup_fresh(self, set_code: str, number: str, now: int | None = None) -> bool:
        row = self.conn.execute(
            "SELECT name_en, resolved_at FROM prints_cache WHERE set_code=? AND number=?",
            (set_code, number),
        ).fetchone()
        if row is None:
            return False
        if row["name_en"]:
            return True
        now = int(time.time()) if now is None else now
        return now - int(row["resolved_at"]) < NEGATIVE_TTL_S

    @staticmethod
    def _sale(row: sqlite3.Row) -> SaleCard:
        return SaleCard(
            id=int(row["id"]),
            user_id=int(row["user_id"]),
            set_code=row["set_code"],
            number=row["number"],
            name_norm=row["name_norm"] or "",
            name_en=row["name_en"],
            name_ru=row["name_ru"],
            count=int(row["count"]),
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
        )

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

    def sale_by_key(self, user_id: int, set_code: str, number: str) -> SaleCard | None:
        row = self.conn.execute(
            "SELECT * FROM sale_cards WHERE user_id=? AND set_code=? AND number=?",
            (user_id, set_code, number),
        ).fetchone()
        return self._sale(row) if row else None

    def sale_by_id(self, user_id: int, entry_id: int) -> SaleCard | None:
        row = self.conn.execute(
            "SELECT * FROM sale_cards WHERE user_id=? AND id=?",
            (user_id, entry_id),
        ).fetchone()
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
        rows = self.conn.execute(
            "SELECT * FROM sale_cards WHERE user_id=?",
            (user_id,),
        ).fetchall()
        entries = [self._sale(row) for row in rows]
        entries.sort(key=lambda entry: (entry.set_code, natural_number_key(entry.number),
                                        entry.name_norm))
        return entries

    def sale_total(self, user_id: int) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(count), 0) AS total FROM sale_cards WHERE user_id=?",
            (user_id,),
        ).fetchone()
        return int(row["total"])

    def fill_sale_names(self, user_id: int, names: dict[tuple[str, str], Card]) -> int:
        filled = 0
        for (set_code, number), card in names.items():
            if card is None or not card.name_en:
                continue
            cursor = self.conn.execute(
                "UPDATE sale_cards SET name_norm=?, name_en=?, name_ru=? "
                "WHERE user_id=? AND set_code=? AND number=? AND name_norm=''",
                (card.name_norm, card.name_en, card.name_ru, user_id, set_code, number),
            )
            filled += cursor.rowcount
        if filled:
            log.info("sale names filled", extra={"user": user_id, "entries": filled})
        return filled

    def add_wish(self, user_id: int, card: Card) -> bool:
        card_id = self.upsert_card(
            card.name_en,
            card.name_norm,
            name_ru=card.name_ru,
            oracle_id=card.oracle_id,
            scryfall_id=card.scryfall_id,
            set_code=card.set_code,
            collector_no=card.collector_no,
            image_url=card.image_url,
        )
        added = self.add_to_watchlist(user_id, card_id)
        if added:
            self.invalidate_lot_matches()
            log.info("watchlist add", extra={"user": user_id, "card": card.name_en,
                                             "card_id": card_id})
        return added

    def find_trade_matches(self, buyer_id: int) -> list[MatchGroup]:
        rows = self.conn.execute(WATCH_MATCH_SQL, (buyer_id,)).fetchall()
        ignored = self.ignored_sellers(buyer_id)
        groups: dict[int, dict] = {}
        for row in rows:
            seller_id = int(row["seller_id"])
            group = groups.setdefault(seller_id, {
                "username": row["seller_username"],
                "first_name": row["seller_first_name"],
                "cards": {},
            })
            sale_id = int(row["sale_id"])
            group["cards"][sale_id] = MatchedCard(
                sale_id=sale_id,
                set_code=row["set_code"],
                number=row["number"],
                name_en=row["name_en"],
                name_ru=row["name_ru"],
                count=int(row["sale_count"]),
            )
        result: list[MatchGroup] = []
        for seller_id, group in groups.items():
            cards = sorted(group["cards"].values(),
                           key=lambda card: (card.name_en or "", card.set_code or "", card.number or ""))
            result.append(MatchGroup(
                seller_id=seller_id,
                username=group["username"],
                first_name=group["first_name"],
                cards=tuple(cards),
                signature=match_signature(cards),
                ignored=seller_id in ignored,
            ))
        result.sort(key=lambda item: (-item.count, item.seller_id))
        return result

    def matching_buyers(self, sale_ids: list[int]) -> list[int]:
        if not sale_ids:
            return []
        marks = ",".join("?" for _ in sale_ids)
        rows = self.conn.execute(BUYERS_SQL.format(marks=marks), tuple(sale_ids)).fetchall()
        return [int(row["buyer_id"]) for row in rows]

    def mark_trade_user(self, user_id: int) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO trade_users(user_id, created_at) VALUES(?,?)",
            (user_id, int(time.time())),
        )

    def trade_user_ids(self) -> list[int]:
        rows = self.conn.execute("SELECT user_id FROM trade_users ORDER BY user_id").fetchall()
        return [int(row["user_id"]) for row in rows]

    def match_updates(self, buyer_id: int) -> list[MatchGroup]:
        groups = self.find_trade_matches(buyer_id)
        stored = {int(row["seller_id"]): row["signature"] for row in self.conn.execute(
            "SELECT seller_id, signature FROM trade_match_pushes WHERE user_id=?", (buyer_id,))}
        current = {group.seller_id for group in groups}
        stale = [seller_id for seller_id in stored if seller_id not in current]
        for seller_id in stale:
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
            (buyer_id, seller_id, signature, int(time.time())),
        )

    def ignored_sellers(self, user_id: int) -> set[int]:
        rows = self.conn.execute("SELECT seller_id FROM trade_ignores WHERE user_id=?",
                                 (user_id,)).fetchall()
        return {int(row["seller_id"]) for row in rows}

    def ignore_seller(self, user_id: int, seller_id: int) -> bool:
        cursor = self.conn.execute(
            "INSERT OR IGNORE INTO trade_ignores(user_id, seller_id, created_at) VALUES(?,?,?)",
            (user_id, seller_id, int(time.time())),
        )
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
        self.conn.execute(
            "INSERT OR IGNORE INTO trade_contacts(user_id, other_id, created_at) VALUES(?,?,?)",
            (user_id, other_id, now),
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO trade_contacts(user_id, other_id, created_at) VALUES(?,?,?)",
            (other_id, user_id, now),
        )

    def contact_known(self, user_id: int, other_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM trade_contacts WHERE user_id=? AND other_id=?",
            (user_id, other_id),
        ).fetchone()
        return row is not None

    def set_relay(self, from_id: int, to_id: int) -> None:
        self.conn.execute(
            "INSERT INTO trade_relays(from_id, to_id, created_at) VALUES(?,?,?) "
            "ON CONFLICT(from_id) DO UPDATE SET to_id=excluded.to_id, created_at=excluded.created_at",
            (from_id, to_id, int(time.time())),
        )

    def relay_target(self, from_id: int, now: int | None = None) -> int | None:
        row = self.conn.execute(
            "SELECT to_id, created_at FROM trade_relays WHERE from_id=?", (from_id,)).fetchone()
        if row is None:
            return None
        now = int(time.time()) if now is None else now
        if now - int(row["created_at"]) > RELAY_TTL_S:
            self.clear_relay(from_id)
            return None
        return int(row["to_id"])

    def clear_relay(self, from_id: int) -> None:
        self.conn.execute("DELETE FROM trade_relays WHERE from_id=?", (from_id,))
