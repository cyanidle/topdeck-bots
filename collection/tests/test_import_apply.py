from __future__ import annotations

import asyncio
import unittest

from topbot.catalog import CardCatalog
from topbot.models import Card

from collectbot import bot as trade_bot
from collectbot.config import Settings
from collectbot.db import CollectDatabase
from collectbot.imports import ImportItem, ImportSession
from collectbot.resolver import PrintResolver


class ApplyImportTest(unittest.TestCase):
    def setUp(self):
        self.db = CollectDatabase(":memory:")
        self.db.ensure_user(7, "trader", "Trader")
        print_card = Card(name_en="Ninja Teen", name_ru="Ниндзя-подросток", set_code="TMT",
                          collector_no="67")
        self.db.cache_print("TMT", "67", print_card)
        trade_bot.init_context(Settings(), self.db, PrintResolver(self.db, None), [], None,
                               CardCatalog(self.db, None))
        trade_bot.ctx.bot = None

    def tearDown(self):
        trade_bot._imports.clear()
        self.db.close()

    def session(self, *items: ImportItem) -> ImportSession:
        return ImportSession(token="0f", user_id=7, source="списка", items=list(items))

    def test_collection_target_adds_counts(self):
        session = self.session(ImportItem(query="TMT:67", identity="TMT:67", name="Ninja Teen",
                                          count=3))
        text = asyncio.run(trade_bot._apply_import(session, "collection"))
        entry = self.db.get_card(7, "TMT", "67")
        self.assertEqual(entry.count, 3)
        self.assertIn("Добавил в 📦 Коллекция: 3 карты, 1 запись.", text)

    def test_sale_target_fills_name_for_matching(self):
        session = self.session(ImportItem(query="TMT:67", identity="TMT:67", name="Ninja Teen"))
        text = asyncio.run(trade_bot._apply_import(session, "sale"))
        entry = self.db.sale_by_key(7, "TMT", "67")
        self.assertEqual(entry.name_norm, "ninja teen")
        self.assertIn("🏷 Продаю", text)

    def test_want_target_uses_card_name(self):
        session = self.session(ImportItem(query="TMT:67", identity="TMT:67", name="Ninja Teen"))
        asyncio.run(trade_bot._apply_import(session, "want"))
        names = [item.name_en for item in self.db.watchlist(7)]
        self.assertEqual(names, ["Ninja Teen"])

    def test_want_duplicate_is_reported(self):
        self.db.add_wish(7, self.db.cached_print("TMT", "67"))
        session = self.session(ImportItem(query="TMT:67", identity="TMT:67", name="Ninja Teen"))
        text = asyncio.run(trade_bot._apply_import(session, "want"))
        self.assertIn("Добавил в ⭐ Хочу: 0 карт", text)
        self.assertIn("уже в вишлисте", text)

    def test_unresolved_item_is_skipped_not_lost(self):
        session = self.session(ImportItem(query="TMT:67", identity="TMT:67", note="печати нет в Scryfall"))
        text = asyncio.run(trade_bot._apply_import(session, "collection"))
        self.assertIsNone(self.db.get_card(7, "TMT", "67"))
        self.assertIn("Не добавил: TMT:67", text)
        self.assertIn("Добавил в 📦 Коллекция: 0 карт", text)

    def test_session_is_dropped_after_apply(self):
        trade_bot._imports[7] = self.session(ImportItem(query="TMT:67", identity="TMT:67",
                                                        name="Ninja Teen"))
        asyncio.run(trade_bot._apply_import(trade_bot._imports[7], "collection"))
        self.assertIsNone(trade_bot._imports.get(7))
