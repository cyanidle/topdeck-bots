from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter

from .db import Database

log = logging.getLogger(__name__)

HEADER = "📢 Сообщение от администратора"
PACE_S = 0.05

Sender = Callable[[int, str], Awaitable[None]]


@dataclass(slots=True)
class BroadcastReport:
    total: int
    sent: int
    blocked: int
    failed: int


def broadcast_text(text: str) -> str:
    return f"{HEADER}\n\n{text.strip()}"


async def broadcast(db: Database, sender: Sender, text: str, *, pace_s: float = PACE_S,
                    sleep=asyncio.sleep) -> BroadcastReport:
    recipients = db.user_ids()
    message = broadcast_text(text)
    report = BroadcastReport(total=len(recipients), sent=0, blocked=0, failed=0)
    for index, user_id in enumerate(recipients):
        if index:
            await sleep(pace_s)
        outcome = await _deliver(sender, user_id, message, pace_s=pace_s, sleep=sleep)
        if outcome == "sent":
            report.sent += 1
        elif outcome == "blocked":
            report.blocked += 1
            log.info("broadcast recipient blocked the bot", extra={"user_id": user_id})
        else:
            report.failed += 1
    log.info("broadcast finished", extra={"total": report.total, "delivered": report.sent,
                                          "blocked": report.blocked, "failed": report.failed,
                                          "chars": len(text)})
    return report


async def _deliver(sender: Sender, user_id: int, message: str, *, pace_s: float, sleep) -> str:
    for attempt in (1, 2):
        try:
            await sender(user_id, message)
            return "sent"
        except TelegramRetryAfter as error:
            if attempt == 2:
                log.warning("broadcast still rate limited", extra={"user_id": user_id})
                return "failed"
            await sleep(max(pace_s, float(error.retry_after)))
        except TelegramForbiddenError:
            return "blocked"
        except Exception:
            log.exception("broadcast delivery failed", extra={"user_id": user_id})
            return "failed"
