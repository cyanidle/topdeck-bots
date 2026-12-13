from __future__ import annotations

import asyncio
import contextlib
import logging

from aiohttp import ClientSession

from aiogram import Dispatcher

from cardsapi.client import http_client, local_client
from topbot.clients.scryfall import ScryfallClient
from topbot.logs import setup_logging

from .bot import (UserSync, create_bot, init_context, match_scan_loop, router,
                  setup_bot_commands)
from .config import Settings


async def main() -> None:
    settings = Settings.from_env()
    setup_logging(settings.log_level, settings.log_format, settings.log_file or None)
    log = logging.getLogger("collectbot")
    if not settings.bot_token:
        raise SystemExit("BOT_TOKEN is empty: fill .env")
    if settings.remote and not settings.cards_api_token:
        raise SystemExit("CARDS_API_TOKEN is empty: fill .env")
    log.info("starting collectbot", extra={**settings.redacted(), "cards": settings.source()})

    session = ClientSession()
    if settings.remote:
        cards = http_client(settings.cards_api_url, settings.cards_api_token, session)
    else:
        scryfall = (ScryfallClient(session, base=settings.scryfall_base,
                                   user_agent=settings.user_agent,
                                   proxy=settings.scryfall_proxy or None)
                    if settings.scryfall_enabled else None)
        cards = local_client(settings.cards_db_path, scryfall=scryfall)
    bot = create_bot(settings)
    init_context(settings, cards, bot)
    dispatcher = Dispatcher()
    dispatcher.update.outer_middleware(UserSync())
    dispatcher.include_router(router)

    tasks = [asyncio.create_task(match_scan_loop(), name="match-scan")]

    try:
        await setup_bot_commands(bot)
        await dispatcher.start_polling(bot)
    except Exception:
        log.exception("polling crashed")
    finally:
        log.info("stopping collectbot")
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await bot.session.close()
        await cards.aclose()
        with contextlib.suppress(Exception):
            await session.close()
        log.info("collectbot stopped")


if __name__ == "__main__":
    asyncio.run(main())
