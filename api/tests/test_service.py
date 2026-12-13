from __future__ import annotations

import unittest

from topbot.models import Card

from cardsapi.config import Settings
from cardsapi.db import CardsDatabase
from cardsapi.service import CardsApi

NINJA = Card(name_en="Ninja Teen", name_ru="Ниндзя-подросток", set_code="TMT", collector_no="67",
             scryfall_id="ninja-id")
FIRE = Card(name_en="Fire // Ice", set_code="APC", collector_no="128", scryfall_id="fire-id")


class FakeScryfall:
    def __init__(self, names=None):
        self.names = names or {"ninja teen": NINJA}

    async def named_exact(self, query):
        return self.names.get(query.strip().lower())

    async def named_fuzzy(self, query):
        return self.names.get(query.strip().lower())

    async def localized_name(self, name_en):
        return NINJA.name_ru if name_en == NINJA.name_en else None

    async def autocomplete(self, query):
        return [card.name_en for card in self.names.values()
                if card.name_en.lower().startswith(query.lower())]

    async def search_multilingual(self, query, limit=5):
        return [card for card in self.names.values() if card.name_en.lower() in query.lower()]

    async def card_names(self):
        return ["Ninja Teen", "Fire // Ice"]

    async def card_sets(self):
        return [("TMT", "Teenage Mutant Ninja Turtles")]

    async def collection(self, identifiers):
        return [NINJA if item["collector_number"] == "67" else FIRE for item in identifiers
                if item["collector_number"] in ("67", "128")]


class ServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = CardsDatabase(":memory:")
        self.db.ensure_user(7, "tester", "Test")
        self.scryfall = FakeScryfall()
        self.api = CardsApi(self.db, Settings(token="t"), self.scryfall)

    def tearDown(self):
        self.db.close()

    async def test_suggest_local_then_remote(self):
        names = await self.api.suggest("ninja")
        self.assertEqual(names, ["Ninja Teen"])

    async def test_resolve_card_keeps_russian_name(self):
        before = self.db.rev()
        card = await self.api.resolve_card("ninja teen")
        self.assertEqual(card.name_en, "Ninja Teen")
        self.assertEqual(card.name_ru, "Ниндзя-подросток")
        self.assertEqual(self.db.rev(), before)

    async def test_add_wish_is_idempotent(self):
        first = await self.api.add_wish(7, query="ninja teen")
        self.assertTrue(first["added"])
        self.assertEqual(first["card"].id, 1)
        second = await self.api.add_wish(7, query="ninja teen")
        self.assertFalse(second["added"])
        self.assertEqual(len(self.db.watchlist(7)), 1)

    async def test_add_wish_without_scryfall_falls_back_to_name(self):
        api = CardsApi(self.db, Settings(token="t"), None)
        result = await api.add_wish(7, card=Card(name_en="Ghostly Prison"))
        self.assertTrue(result["added"])
        self.assertEqual(result["card"].name_norm, "ghostly prison")

    async def test_resolve_prints_caches_negative_and_positive(self):
        resolved = await self.api.resolve_prints([("TMT", "67"), ("QQQ", "1")])
        self.assertEqual(resolved[("TMT", "67")].name_en, "Ninja Teen")
        self.assertNotIn(("QQQ", "1"), resolved)
        self.assertTrue(self.db.print_lookup_fresh("QQQ", "1"))
        self.assertEqual((await self.api.resolve_prints([("TMT", "67")]))[("TMT", "67")].name_en,
                         "Ninja Teen")

    async def test_refresh_catalog_and_sets(self):
        self.assertEqual(await self.api.refresh_catalog(), 2)
        self.assertEqual(self.db.card_names_count(), 2)
        self.assertEqual(await self.api.refresh_sets(), 1)
        self.assertEqual(self.db.sets_count(), 1)
        self.assertEqual(await self.api.refresh_catalog(), 0)

    async def test_fill_russian_names(self):
        await self.api.add_wish(7, card=Card(name_en="Ninja Teen"))
        self.assertEqual(await self.api.fill_russian_names(), 1)
        self.assertEqual(self.db.find_card("ninja teen").name_ru, "Ниндзя-подросток")

    async def test_sync_core_reports_changes(self):
        snapshot = self.api.sync_core(None)
        self.assertTrue(snapshot["changed"])
        rev = snapshot["rev"]
        self.assertFalse(self.api.sync_core(rev)["changed"])
        await self.api.add_wish(7, card=Card(name_en="Ghostly Prison"))
        self.assertTrue(self.api.sync_core(rev)["changed"])

    def test_scanner_unavailable_without_engine(self):
        api = CardsApi(self.db, Settings(token="t", scan_enabled=False), None)
        with self.assertRaises(Exception):
            api.scan("/nonexistent")
