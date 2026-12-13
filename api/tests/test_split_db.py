from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from topbot.db import Database

from cardsapi.db import CardsDatabase
from tools.split_db import split


class SplitDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.source = self.dir / "shared.sqlite3"
        self._make_shared(self.source)

    def tearDown(self):
        self.tmp.cleanup()

    def _make_shared(self, path: Path) -> None:
        db = Database(str(path))
        try:
            db.ensure_user(42, "tester", "Test")
            card_id = db.upsert_card("Tarmogoyf", "tarmogoyf", name_ru="Тармогойф")
            db.add_to_watchlist(42, card_id)
            db.conn.execute(
                "INSERT INTO lots(id, title, title_hash, end_ts, start_ts, state, first_seen, last_seen)"
                " VALUES(7, 'Tarmogoyf', 'h', 4102444800, 0, 'active', 0, 0)")
            db.conn.execute("INSERT INTO lot_cards(lot_id, card_id, confidence, method)"
                            " VALUES(7, ?, 1.0, 'exact_en')", (card_id,))
            db.conn.execute(
                "CREATE TABLE IF NOT EXISTS collection_cards(id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id INTEGER NOT NULL, set_code TEXT NOT NULL, number TEXT NOT NULL,"
                " count INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL,"
                " updated_at INTEGER NOT NULL, UNIQUE(user_id, set_code, number))")
            db.conn.execute("INSERT INTO collection_cards(user_id, set_code, number, count,"
                            " created_at, updated_at) VALUES(42, 'TMT', '67', 2, 0, 0)")
            db.conn.execute(
                "CREATE TABLE IF NOT EXISTS sale_cards(id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id INTEGER NOT NULL, set_code TEXT NOT NULL, number TEXT NOT NULL,"
                " name_norm TEXT NOT NULL DEFAULT '', name_en TEXT, name_ru TEXT,"
                " count INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL,"
                " updated_at INTEGER NOT NULL, UNIQUE(user_id, set_code, number))")
            db.conn.execute("INSERT INTO sale_cards(user_id, set_code, number, name_norm, name_en,"
                            " count, created_at, updated_at)"
                            " VALUES(42, 'TMT', '67', 'tarmogoyf', 'Tarmogoyf', 1, 0, 0)")
        finally:
            db.close()

    def test_split_keeps_cards_domain_in_api_db(self):
        cards_out = self.dir / "cards.sqlite3"
        auction_out = self.dir / "auction.sqlite3"
        split(self.source, cards_out, auction_out)

        cards = CardsDatabase(str(cards_out))
        try:
            self.assertEqual([item.name_en for item in cards.watchlist(42)], ["Tarmogoyf"])
            self.assertEqual(len(cards.list_cards(42)), 1)
            self.assertEqual(cards.list_sale(42)[0].name_norm, "tarmogoyf")
            self.assertEqual(len(cards.trade_user_ids()), 0)
        finally:
            cards.close()

        auction = Database(str(auction_out))
        try:
            self.assertEqual(auction.watchlist(42)[0].name_en, "Tarmogoyf")
            self.assertEqual(auction.lot_card_ids(7), [1])
            self.assertEqual(auction.meta_int("cards_sync_rev"), 1)
            self.assertEqual(auction.meta_int("cards_sync_catalog_rev"), 1)
        finally:
            auction.close()

    def test_second_run_needs_force(self):
        cards_out = self.dir / "cards.sqlite3"
        auction_out = self.dir / "auction.sqlite3"
        split(self.source, cards_out, auction_out)
        with self.assertRaises(SystemExit):
            split(self.source, cards_out, auction_out)
        split(self.source, cards_out, auction_out, force=True)
