from __future__ import annotations

import asyncio
import logging

import aiohttp
import uvicorn

from topbot.clients.scryfall import ScryfallClient
from topbot.logs import setup_logging

from .app import build_app
from .config import Settings
from .db import CardsDatabase


async def _serve(settings: Settings) -> None:
    log = logging.getLogger("cardsapi")
    db = CardsDatabase(settings.db_path)
    async with aiohttp.ClientSession() as session:
        scryfall = (ScryfallClient(session, base=settings.scryfall_base,
                                   user_agent=settings.user_agent,
                                   proxy=settings.scryfall_proxy or None)
                    if settings.scryfall_enabled else None)
        app = build_app(settings, db, scryfall)
        config = uvicorn.Config(app, host=settings.bind, port=settings.port,
                                log_level=settings.log_level.lower(), access_log=False)
        server = uvicorn.Server(config)
        log.info("starting cardsapi", extra={"bind": settings.bind, "port": settings.port,
                                             "db": settings.db_path,
                                             "scryfall": bool(scryfall),
                                             "scan": settings.scan_enabled})
        try:
            await server.serve()
        finally:
            db.close()
            log.info("cardsapi stopped")


def main() -> None:
    settings = Settings.from_env()
    setup_logging(settings.log_level, settings.log_format, settings.log_file or None)
    asyncio.run(_serve(settings))


if __name__ == "__main__":
    main()
