from __future__ import annotations

import time
import unittest

try:
    import aiogram  # noqa: F401
    HAS_AIOGRAM = True
except ImportError:  # pragma: no cover
    HAS_AIOGRAM = False

from topbot.db import Database


@unittest.skipUnless(HAS_AIOGRAM, "aiogram is not installed")
class BroadcastTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        from topbot import broadcast as module

        self.module = module
        self.db = Database(":memory:")
        self.sent: list[tuple[int, str]] = []
        self.sleeps: list[float] = []

    def tearDown(self) -> None:
        self.db.close()

    async def _sender(self, user_id: int, text: str) -> None:
        self.sent.append((user_id, text))

    async def _sleep(self, delay: float) -> None:
        self.sleeps.append(delay)

    async def _broadcast(self, text: str = "Сайт topdeck.ru недоступен"):
        return await self.module.broadcast(self.db, self._sender, text, sleep=self._sleep)

    async def test_empty_database_sends_nothing(self):
        report = await self._broadcast()
        self.assertEqual((report.total, report.sent, report.blocked, report.failed), (0, 0, 0, 0))
        self.assertEqual(self.sent, [])

    async def test_every_recipient_gets_the_header_and_the_text(self):
        for user_id in (42, 7, 314):
            self.db.ensure_user(user_id, f"u{user_id}")
        report = await self._broadcast("  Сайт topdeck.ru недоступен.\n")
        self.assertEqual((report.total, report.sent), (3, 3))
        self.assertEqual([user_id for user_id, _ in self.sent], [7, 42, 314])
        expected = f"{self.module.HEADER}\n\nСайт topdeck.ru недоступен."
        self.assertEqual([text for _, text in self.sent], [expected] * 3)

    async def test_muted_user_still_receives_the_broadcast(self):
        self.db.ensure_user(1)
        self.db.update_mute(1, int(time.time()) + 3600)
        report = await self._broadcast()
        self.assertEqual(report.sent, 1)
        self.assertEqual([user_id for user_id, _ in self.sent], [1])

    async def test_blocked_bot_counts_and_does_not_stop_the_rest(self):
        from aiogram.exceptions import TelegramForbiddenError

        for user_id in (1, 2, 3):
            self.db.ensure_user(user_id)

        async def sender(user_id: int, text: str) -> None:
            if user_id == 2:
                raise TelegramForbiddenError(method=None, message="bot was blocked by the user")
            self.sent.append((user_id, text))

        report = await self.module.broadcast(self.db, sender, "текст", sleep=self._sleep)
        self.assertEqual((report.sent, report.blocked, report.failed), (2, 1, 0))
        self.assertEqual([user_id for user_id, _ in self.sent], [1, 3])

    async def test_unexpected_error_is_counted_as_failed(self):
        self.db.ensure_user(1)

        async def sender(user_id: int, text: str) -> None:
            raise RuntimeError("boom")

        report = await self.module.broadcast(self.db, sender, "текст", sleep=self._sleep)
        self.assertEqual((report.sent, report.blocked, report.failed), (0, 0, 1))

    async def test_rate_limit_is_retried_after_the_requested_delay(self):
        from aiogram.exceptions import TelegramRetryAfter

        self.db.ensure_user(1)
        attempts: list[int] = []

        async def sender(user_id: int, text: str) -> None:
            attempts.append(user_id)
            if len(attempts) == 1:
                raise TelegramRetryAfter(method=None, message="Too Many Requests", retry_after=3)
            self.sent.append((user_id, text))

        report = await self.module.broadcast(self.db, sender, "текст", pace_s=0.05, sleep=self._sleep)
        self.assertEqual(report.sent, 1)
        self.assertEqual(attempts, [1, 1])
        self.assertIn(3, self.sleeps)

    async def test_rate_limit_on_the_retry_is_counted_as_failed(self):
        from aiogram.exceptions import TelegramRetryAfter

        self.db.ensure_user(1)

        async def sender(user_id: int, text: str) -> None:
            raise TelegramRetryAfter(method=None, message="Too Many Requests", retry_after=1)

        report = await self.module.broadcast(self.db, sender, "текст", sleep=self._sleep)
        self.assertEqual((report.sent, report.failed), (0, 1))

    async def test_recipients_are_paced(self):
        for user_id in (1, 2, 3):
            self.db.ensure_user(user_id)
        await self.module.broadcast(self.db, self._sender, "текст", pace_s=0.05, sleep=self._sleep)
        self.assertEqual(self.sleeps, [0.05, 0.05])


@unittest.skipUnless(HAS_AIOGRAM, "aiogram is not installed")
class BroadcastTextTest(unittest.TestCase):
    def test_text_is_trimmed_under_the_header(self):
        from topbot.broadcast import HEADER, broadcast_text

        self.assertEqual(broadcast_text("  привет  "), f"{HEADER}\n\nпривет")


if __name__ == "__main__":
    unittest.main()
