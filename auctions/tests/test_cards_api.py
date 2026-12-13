from __future__ import annotations

import time
import unittest

from topbot.cards_api import CardsApi, LocalCardsApi
from topbot.catalog import CardCatalog
from topbot.db import Database
from topbot.models import Card

from cardsapi.client import local_client


class RemoteCardsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        self.client = local_client(":memory:")
        self.api = CardsApi(self.db, self.client)

    async def asyncTearDown(self):
        await self.api.aclose()
        self.db.close()

    def _seed_wish(self, user_id: int = 42, name: str = "Tarmogoyf") -> int:
        api_db = self.client.db
        api_db.ensure_user(user_id, "tester")
        card_id = api_db.upsert_card(name, name.lower())
        api_db.add_to_watchlist(user_id, card_id)
        return card_id

    async def test_sync_pulls_cards_and_watchlist(self):
        card_id = self._seed_wish()
        self.assertTrue(await self.api.sync())
        self.assertEqual([item.card_id for item in self.db.watchlist(42)], [card_id])
        self.assertIsNotNone(self.db.find_card("Tarmogoyf"))
        self.assertFalse(await self.api.sync())

    async def test_sync_pulls_catalog(self):
        self.client.db.store_names(["Lightning Bolt", "Tarmogoyf"])
        self.client.db.save_sets([("2ED", "Unlimited Edition")])
        await self.api.sync()
        self.assertIn("lightning bolt", self.db.card_name_index())
        self.assertEqual(self.db.set_index().codes, frozenset({"2ed"}))
        self.assertGreater(self.db.card_name_index() and self.db.meta_int("cards_sync_catalog_rev"), 0)

    async def test_sync_refuses_to_wipe_a_non_empty_watchlist_on_first_pairing(self):
        api_db = self.client.db
        api_db.ensure_user(42, "tester")
        card_id = api_db.upsert_card("Tarmogoyf", "tarmogoyf")
        self.db.ensure_user(42, "tester")
        self.db.mirror_card(Card(name_en="Tarmogoyf", id=card_id))
        self.db.mirror_watchlist_add(42, card_id)
        with self.assertRaises(RuntimeError):
            await self.api.sync()
        self.assertEqual([item.card_id for item in self.db.watchlist(42)], [card_id])
        api_db.add_to_watchlist(42, card_id)
        self.assertFalse(await self.api.sync())
        self.assertEqual([item.card_id for item in self.db.watchlist(42)], [card_id])

    async def test_watchlist_change_invalidates_lot_matches(self):
        card_id = self._seed_wish()
        self.db.conn.execute(
            "INSERT INTO lots(id, title, title_hash, end_ts, start_ts, state, first_seen, last_seen)"
            " VALUES(1, 'Tarmogoyf', 'h', ?, 0, 'active', 0, 0)", (int(time.time()) + 3600,))
        self.db.conn.execute("UPDATE lots SET matched_hash='h'")
        self.assertTrue(await self.api.sync())
        self.assertEqual(self.db.lot_card_ids(1), [card_id])

    async def test_add_wish_updates_the_mirror_immediately(self):
        self.client.db.ensure_user(42, "tester")
        self.client.db.upsert_card("Tarmogoyf", "tarmogoyf")
        added, name = await self.api.add_wish(42, "tarmogoyf")
        self.assertTrue(added)
        self.assertEqual(name, "Tarmogoyf")
        self.assertEqual([item.name_en for item in self.db.watchlist(42)], ["Tarmogoyf"])
        added_again, _ = await self.api.add_wish(42, "tarmogoyf")
        self.assertFalse(added_again)
        self.assertEqual(len(self.db.watchlist(42)), 1)

    async def test_remove_wish_clears_the_mirror(self):
        self.client.db.ensure_user(42, "tester")
        self.client.db.upsert_card("Tarmogoyf", "tarmogoyf")
        await self.api.add_wish(42, "tarmogoyf")
        card_id = self.db.watchlist(42)[0].card_id
        self.assertTrue(await self.api.remove_wish(42, card_id))
        self.assertEqual(self.db.watchlist(42), [])
        self.assertFalse(await self.api.remove_wish(42, card_id))

    async def test_user_settings_roundtrip_through_api(self):
        user = await self.api.ensure_user(7, "tester", "Test")
        self.assertEqual(user.windows, (86400, 3600, 900, 300))
        user = await self.api.update_windows(7, (86400, 900))
        self.assertEqual(user.windows, (86400, 900))
        self.assertEqual(self.db.get_user(7).windows, (86400, 900))
        user = await self.api.update_mute(7, 10 ** 10)
        self.assertEqual(user.muted_until, 10 ** 10)
        self.assertEqual(self.db.get_user(7).muted_until, 10 ** 10)
        self.assertEqual(self.client.db.get_user(7).muted_until, 10 ** 10)


class LocalCardsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        self.api = LocalCardsApi(self.db, CardCatalog(self.db, None), None)

    async def asyncTearDown(self):
        self.db.close()

    async def test_local_mode_is_not_remote(self):
        self.assertFalse(self.api.remote)
        self.assertFalse(await self.api.sync())
        added, name = await self.api.add_wish(42, "Ghostly Prison")
        self.assertTrue(added)
        self.assertEqual(name, "Ghostly Prison")
        self.assertEqual([item.name_en for item in self.db.watchlist(42)], ["Ghostly Prison"])
