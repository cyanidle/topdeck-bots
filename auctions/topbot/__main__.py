from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path

from .backup import HourlyBackup
from .bot import TelegramSender, build_notifier, create_bot, create_dispatcher, setup_bot_ui
from .cards_api import build_cards_api
from .catalog import CardCatalog
from .logs import setup_logging
from .clients.scryfall import ScryfallClient
from .clients.topdeck import TopdeckClient
from .config import Settings
from .db import Database
from .poller import AdminAlerter, AuctionPoller, backoff_delay
from .prices import PricePoller
from .scheduler import WindowScheduler
from .webui import make_session, serve


async def main() -> None:
    settings = Settings.from_env()
    setup_logging(settings.log_level, settings.log_format, settings.log_file or None)
    log = logging.getLogger("topbot")
    if not settings.bot_token:
        raise SystemExit("BOT_TOKEN is empty: fill .env")
    if settings.cards_api_url and not settings.cards_api_token:
        raise SystemExit("CARDS_API_TOKEN is empty: fill .env")
    log.info("starting topbot", extra={
        "db": settings.db_path,
        "web": f"{settings.web_bind}:{settings.web_port}",
        "cards": settings.cards_api_url or "local",
        "poll_interval_s": settings.poll_interval_s,
        "telegram_proxy": settings.telegram_proxy or "direct",
        "scryfall_proxy": settings.scryfall_proxy or "direct",
        "scryfall": settings.scryfall_enabled,
        "admins": list(settings.admin_usernames) or list(settings.admin_ids),
    })

    db = Database(settings.db_path)
    session = make_session()
    topdeck = TopdeckClient(session, base=settings.topdeck_base, user_agent=settings.user_agent,
                            throttle_s=settings.throttle_s)
    scryfall = None
    catalog = None
    if not settings.cards_api_url:
        scryfall = (ScryfallClient(session, base=settings.scryfall_base, user_agent=settings.user_agent,
                                   proxy=settings.scryfall_proxy)
                    if settings.scryfall_enabled else None)
        catalog = CardCatalog(db, scryfall)
    cards = build_cards_api(settings, db, session, scryfall, catalog)

    bot = create_bot(settings)
    await setup_bot_ui(bot)
    dispatcher = create_dispatcher(settings, db, topdeck, scryfall, catalog, cards)
    notifier = build_notifier(db, bot)
    poller = AuctionPoller(db, topdeck)
    scheduler = WindowScheduler(db, notifier)
    prices = PricePoller(db, topdeck)
    alerter = AdminAlerter(db, TelegramSender(bot), admin_ids=settings.admin_ids,
                           admin_usernames=settings.admin_usernames)

    tasks = [asyncio.create_task(_poll_loop(settings, poller, alerter), name="poller"),
             asyncio.create_task(scheduler.run(), name="windows"),
             asyncio.create_task(_prices_loop(settings, prices), name="prices")]
    if cards.remote:
        tasks.append(asyncio.create_task(_cards_sync_loop(settings, cards), name="cards-sync"))
    else:
        tasks.append(asyncio.create_task(_catalog_sync(catalog), name="catalog"))
    if settings.backup_interval_s > 0:
        backup = HourlyBackup(Path(settings.db_path), settings.backup_interval_s)
        tasks.append(asyncio.create_task(backup.run(), name="backup"))
    if settings.web_port:
        tasks.append(asyncio.create_task(serve(settings, db), name="webui"))

    try:
        await dispatcher.start_polling(bot)
    except Exception:
        log.exception("polling crashed")
    finally:
        log.info("stopping topbot")
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await bot.session.close()
        await cards.aclose()
        await session.close()
        db.close()
        log.info("topbot stopped")


async def _catalog_sync(catalog: CardCatalog) -> None:
    logger = logging.getLogger("catalog")
    try:
        added = await catalog.refresh()
        logger.info("card name catalog: %s new names, total %s", added, catalog.count())
    except Exception:
        logger.exception("catalog refresh failed")
    try:
        sets = await catalog.refresh_sets()
        if sets:
            logger.info("set catalog refreshed", extra={"sets": sets})
    except Exception:
        logger.exception("set catalog refresh failed")
    try:
        filled = await catalog.fill_russian_names()
        if filled:
            logger.info("russian names filled", extra={"cards": filled})
    except Exception:
        logger.exception("russian names backfill failed")


async def _cards_sync_loop(settings: Settings, cards) -> None:
    logger = logging.getLogger("cards")
    while True:
        try:
            await cards.sync()
        except Exception:
            logger.exception("cards sync failed")
        await asyncio.sleep(settings.cards_sync_interval_s)


async def _alert(logger: logging.Logger, action, *args) -> None:
    try:
        await action(*args)
    except Exception:
        logger.exception("admin alert failed")


async def _poll_loop(settings: Settings, poller: AuctionPoller, alerter: AdminAlerter) -> None:
    logger = logging.getLogger("poller")
    failures = 0
    while True:
        started = time.monotonic()
        try:
            stats = await poller.poll_once()
        except Exception as exc:
            failures += 1
            logger.exception("auction poll failed")
            await _alert(logger, alerter.on_failure, repr(exc))
            delay = backoff_delay(failures, exc)
            logger.warning("auction poll backoff", extra={"failures": failures, "delay_s": delay})
        else:
            failures = 0
            await _alert(logger, alerter.on_success, stats)
            delay = max(0.0, settings.poll_interval_s - (time.monotonic() - started))
        await asyncio.sleep(delay)


async def _prices_loop(settings: Settings, poller: PricePoller) -> None:
    logger = logging.getLogger("prices")
    while True:
        try:
            await poller.poll_once()
        except Exception:
            logger.exception("price poll failed")
        await asyncio.sleep(settings.prices_interval_s)


if __name__ == "__main__":
    asyncio.run(main())
