from __future__ import annotations

import asyncio
import tempfile
import threading
import time
import unittest
from pathlib import Path

import uvicorn

from cardsapi.app import build_app
from cardsapi.client import CardsError, HttpCardsClient
from cardsapi.config import Settings
from cardsapi.db import CardsDatabase

TOKEN = "test-token"


class Server:
    def __init__(self, settings: Settings, db_path: str):
        self.settings = settings
        self.db_path = db_path
        self.server: uvicorn.Server | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self._wait()
        port = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"

    def _run(self) -> None:
        db = CardsDatabase(self.db_path)
        self.db = db
        app = build_app(self.settings, db, None)
        config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", access_log=False)
        self.server = uvicorn.Server(config)
        try:
            asyncio.run(self.server.serve())
        finally:
            db.close()

    def _wait(self) -> None:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.server is not None and self.server.started:
                return
            time.sleep(0.02)
        raise RuntimeError("api server did not start")

    def stop(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
        self.thread.join(timeout=10)


class ApiHttpTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(token=TOKEN, scan_enabled=False,
                                 db_path=str(Path(self.tmp.name) / "cards.sqlite3"))
        self.server = Server(self.settings, self.settings.db_path)
        self.client = HttpCardsClient(self.server.url, TOKEN)

    async def asyncTearDown(self):
        await self.client.aclose()
        self.server.stop()
        self.tmp.cleanup()

    async def test_health_is_open(self):
        public = HttpCardsClient(self.server.url, "wrong")
        try:
            self.assertEqual((await public.health())["status"], "ok")
        finally:
            await public.aclose()

    async def test_api_prefix(self):
        client = HttpCardsClient(self.server.url + "/api", TOKEN)
        try:
            self.assertEqual((await client.health())["status"], "ok")
            self.assertEqual((await client._call("GET", "/v1/version"))["api"], "cardsapi")
            anonymous = HttpCardsClient(self.server.url + "/api", "wrong")
            try:
                with self.assertRaises(CardsError) as caught:
                    await anonymous.ensure_user(1)
            finally:
                await anonymous.aclose()
            self.assertEqual(caught.exception.status, 401)
        finally:
            await client.aclose()

    async def test_retired_bots_prefix_is_404(self):
        retired = HttpCardsClient(self.server.url + "/api/bots", TOKEN)
        try:
            with self.assertRaises(CardsError) as caught:
                await retired.health()
            self.assertEqual(caught.exception.status, 404)
        finally:
            await retired.aclose()

    async def test_requests_need_token(self):
        anonymous = HttpCardsClient(self.server.url, "wrong")
        try:
            with self.assertRaises(CardsError) as caught:
                await anonymous.ensure_user(1)
            self.assertEqual(caught.exception.status, 401)
        finally:
            await anonymous.aclose()

    async def test_version_needs_token(self):
        anonymous = HttpCardsClient(self.server.url, "wrong")
        try:
            with self.assertRaises(CardsError) as caught:
                await anonymous._call("GET", "/v1/version")
            self.assertEqual(caught.exception.status, 401)
        finally:
            await anonymous.aclose()
        self.assertEqual((await self.client._call("GET", "/v1/version"))["api"], "cardsapi")

    async def test_unknown_user_settings_are_404(self):
        with self.assertRaises(CardsError) as caught:
            await self.client.update_windows(999, (86400,))
        self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(CardsError) as caught:
            await self.client.update_mute(999, None)
        self.assertEqual(caught.exception.status, 404)

    async def test_user_watchlist_and_sync(self):
        user = await self.client.ensure_user(7, "tester", "Test")
        self.assertEqual(user.windows, (86400, 3600, 900, 300))
        added, card = await self.client.add_wish(7, query="Lightning Bolt")
        self.assertTrue(added)
        self.assertEqual(card.name_en, "Lightning Bolt")
        self.assertEqual([item.name_en for item in await self.client.watchlist(7)], ["Lightning Bolt"])
        core = await self.client.sync_core(None)
        self.assertTrue(core["changed"])
        self.assertEqual(len(core["cards"]), 1)
        self.assertFalse((await self.client.sync_core(core["rev"]))["changed"])
        self.assertTrue(await self.client.remove_wish(7, card.id))
        self.assertFalse(await self.client.remove_wish(7, card.id))

    async def test_collection_and_sale(self):
        await self.client.ensure_user(8, "trader", "Trader")
        entry = await self.client.change_count(8, "TMT", "67", 2)
        self.assertEqual(entry.count, 2)
        self.assertEqual(await self.client.collection_total(8), 2)
        sale = await self.client.add_sale(8, "TMT", "67", name_norm="ninja teen", count=2)
        self.assertEqual(sale.count, 2)
        self.assertEqual((await self.client.change_sale_count(8, sale.id, -1)).count, 1)
        self.assertIsNotNone(await self.client.remove_sale(8, sale.id))
        self.assertEqual(await self.client.sale_total(8), 0)
        self.assertTrue(await self.client.remove_collection_entry(8, entry.id))

    async def test_trade_flow(self):
        await self.client.ensure_user(9, "buyer", "Buyer")
        await self.client.ensure_user(10, "seller", "Seller")
        await self.client.add_wish(9, query="Ninja Teen")
        await self.client.add_sale(10, "TMT", "67", name_norm="ninja teen")
        await self.client.mark_trade_user(9)
        groups = await self.client.find_trade_matches(9)
        self.assertEqual([group.seller_id for group in groups], [10])
        self.assertEqual(groups[0].cards[0].name_en, "Ninja Teen")
        updates = await self.client.match_updates(9)
        self.assertEqual(len(updates), 1)
        await self.client.record_match_push(9, 10, updates[0].signature)
        self.assertEqual(await self.client.match_updates(9), [])
        self.assertEqual(await self.client.matching_buyers([groups[0].cards[0].sale_id]), [9])
        self.assertTrue(await self.client.ignore_seller(9, 10))
        self.assertEqual(await self.client.ignored_sellers(9), {10})
        self.assertEqual(await self.client.match_updates(9), [])
        self.assertEqual(await self.client.unignore_all(9), 1)
        await self.client.set_relay(9, 10)
        self.assertEqual(await self.client.relay_target(9), 10)
        await self.client.clear_relay(9)
        self.assertIsNone(await self.client.relay_target(9))

    async def test_scan_is_unavailable_without_engine(self):
        path = Path(self.tmp.name) / "frames.mp4"
        path.write_bytes(b"not a video")
        with self.assertRaises(CardsError) as caught:
            await self.client.scan(path, stride=2)
        self.assertEqual(caught.exception.status, 503)
