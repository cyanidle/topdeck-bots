"""Карточные данные для аукцион-бота: через API или локально.

Общие с collectbot таблицы (cards, card_names, sets, watchlist, users) в
удалённом режиме — зеркало карточного API: чтение локальное (матчинг лотов и
уведомления — SQL-джойны), запись идёт в API, зеркало обновляется сразу после
записи и фоном (`sync`).
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import replace

from cardsapi.client import HttpCardsClient
from topbot.models import Card, User

from .catalog import CardCatalog
from .db import CARDS_SYNC_REV_KEY, CATALOG_SYNC_REV_KEY, CATALOG_SYNC_TS_KEY, Database
from .poller import ensure_matches

log = logging.getLogger(__name__)

CYRILLIC = re.compile(r"[а-яё]", re.I)
CATALOG_REFRESH_S = 6 * 3600


class CardsApi:
    remote = True

    def __init__(self, db: Database, client: HttpCardsClient,
                 catalog_interval_s: int = CATALOG_REFRESH_S):
        self.db = db
        self.client = client
        self.catalog_interval_s = catalog_interval_s

    async def aclose(self) -> None:
        await self.client.aclose()

    async def ensure_user(self, user_id: int, username: str | None = None,
                          first_name: str | None = None) -> User:
        user = await self.client.ensure_user(user_id, username, first_name)
        self.db.mirror_user(user)
        return user

    async def get_user(self, user_id: int) -> User:
        return self.db.get_user(user_id)

    async def update_windows(self, user_id: int, windows: tuple[int, ...]) -> User:
        user = await self.client.update_windows(user_id, windows)
        self.db.mirror_user(user)
        return user

    async def update_mute(self, user_id: int, until: int | None) -> User:
        user = await self.client.update_mute(user_id, until)
        self.db.mirror_user(user)
        return user

    async def suggest(self, query: str, limit: int = 5) -> list[str]:
        return await self.client.suggest(query, limit)

    async def remember_names(self, names: list[str]) -> None:
        return None

    async def resolve_name(self, query: str) -> Card | None:
        return await self.client.resolve_card(query)

    async def add_wish(self, user_id: int, name: str, card: Card | None = None) -> tuple[bool, str]:
        if card is not None:
            added, resolved = await self.client.add_wish(user_id, card=card)
        else:
            added, resolved = await self.client.add_wish(user_id, query=name)
        if resolved is not None and resolved.id is not None:
            self.db.ensure_user(user_id)
            self.db.mirror_card(resolved)
            if added:
                self.db.mirror_watchlist_add(user_id, resolved.id)
        self.db.invalidate_lot_matches()
        ensure_matches(self.db)
        log.info("wish add via api", extra={"user": user_id,
                                            "card": resolved.name_en if resolved else name,
                                            "new": added})
        return added, resolved.name_en if resolved is not None else name

    async def remove_wish(self, user_id: int, card_id: int) -> bool:
        removed = await self.client.remove_wish(user_id, card_id)
        if removed:
            self.db.remove_from_watchlist(user_id, card_id)
            self.db.invalidate_lot_matches()
            ensure_matches(self.db)
        return removed

    async def sync(self) -> bool:
        since = self.db.meta_int(CARDS_SYNC_REV_KEY) or None
        core = await self.client.sync_core(since)
        if since is None and self.db.watchlist_signature() and not core.get("watchlist"):
            raise RuntimeError(
                "cards api returned an empty watchlist while the local one is not: "
                "split the shared db with api/tools/split_db.py or check CARDS_API_URL")
        watchlist_changed = False
        if core.get("changed"):
            watchlist_changed = self.db.mirror_core(core["cards"], core["watchlist"], core["users"])
            self.db.set_meta(CARDS_SYNC_REV_KEY, str(core["rev"]))
        await self._sync_catalog()
        if watchlist_changed:
            self.db.invalidate_lot_matches()
            ensure_matches(self.db)
            log.info("watchlist changed by api, lot matches invalidated")
        return watchlist_changed

    async def _sync_catalog(self) -> None:
        last = self.db.meta_int(CATALOG_SYNC_TS_KEY)
        have_rev = self.db.meta_int(CATALOG_SYNC_REV_KEY)
        if have_rev and time.time() - last < self.catalog_interval_s:
            return
        payload = await self.client.sync_catalog()
        rev = int(payload.get("rev") or 0)
        if rev == have_rev and self.db.card_name_index():
            self.db.set_meta(CATALOG_SYNC_TS_KEY, str(int(time.time())))
            return
        names = self.db.mirror_catalog(payload["card_names"], payload["sets"], rev)
        self.db.set_meta(CATALOG_SYNC_TS_KEY, str(int(time.time())))
        log.info("catalog mirrored", extra={"names": names, "sets": len(payload["sets"]),
                                            "rev": rev})


class LocalCardsApi:
    remote = False

    def __init__(self, db: Database, catalog: CardCatalog, scryfall=None):
        self.db = db
        self.catalog = catalog
        self.scryfall = scryfall

    async def aclose(self) -> None:
        return None

    def _remember(self, cards) -> None:
        for card in cards:
            if card.name_en:
                self.catalog.remember_card_name(card.name_en, card.name_ru)

    async def ensure_user(self, user_id: int, username: str | None = None,
                          first_name: str | None = None) -> User:
        return self.db.ensure_user(user_id, username, first_name)

    async def get_user(self, user_id: int) -> User:
        return self.db.get_user(user_id)

    async def update_windows(self, user_id: int, windows: tuple[int, ...]) -> User:
        self.db.update_windows(user_id, windows)
        return self.db.get_user(user_id)

    async def update_mute(self, user_id: int, until: int | None) -> User:
        self.db.update_mute(user_id, until)
        return self.db.get_user(user_id)

    async def suggest(self, query: str, limit: int = 5) -> list[str]:
        found = list(await self.catalog.suggest(query, limit))
        if len(found) >= limit or self.scryfall is None:
            return found[:limit]
        if CYRILLIC.search(query):
            for pattern in (f"{query}*", query):
                try:
                    cards = await self.scryfall.search_multilingual(pattern, limit)
                except Exception:
                    log.warning("scryfall multilingual search failed",
                                extra={"pattern": pattern}, exc_info=True)
                    continue
                for card in cards:
                    if card.name_en and card.name_en not in found:
                        found.append(card.name_en)
                self._remember(cards)
                if len(found) >= limit:
                    break
        else:
            try:
                found += [name for name in await self.scryfall.autocomplete(query)
                          if name not in found]
            except Exception:
                log.warning("scryfall autocomplete failed", exc_info=True)
        found = list(dict.fromkeys(found))
        if not found:
            card = await self.scryfall.named_fuzzy(query)
            if card is not None:
                found = [card.name_en]
                self._remember([card])
        return found[:limit]

    async def remember_names(self, names: list[str]) -> None:
        for name in names:
            if name:
                self.catalog.add_local_card(name)

    async def resolve_name(self, query: str) -> Card | None:
        if self.scryfall is None:
            return self.db.find_card(query)
        card = await self.scryfall.named_exact(query) or await self.scryfall.named_fuzzy(query)
        if card is None:
            return self.db.find_card(query)
        if not card.name_ru:
            try:
                card = replace(card, name_ru=await self.scryfall.localized_name(card.name_en))
            except Exception:
                log.warning("localized name lookup failed", extra={"card": card.name_en},
                            exc_info=True)
        self._remember([card])
        return card

    async def add_wish(self, user_id: int, name: str, card: Card | None = None) -> tuple[bool, str]:
        self.db.ensure_user(user_id)
        card = card or await self.resolve_name(name) or Card(name_en=name)
        card_id = self.db.upsert_card(card.name_en, card.name_norm, name_ru=card.name_ru,
                                      oracle_id=card.oracle_id, scryfall_id=card.scryfall_id,
                                      set_code=card.set_code, collector_no=card.collector_no,
                                      image_url=card.image_url)
        self.catalog.remember_card_name(card.name_en, card.name_ru)
        added = self.db.add_to_watchlist(user_id, card_id)
        self.db.invalidate_lot_matches()
        ensure_matches(self.db)
        return added, card.name_en

    async def remove_wish(self, user_id: int, card_id: int) -> bool:
        removed = self.db.remove_from_watchlist(user_id, card_id)
        if removed:
            self.db.invalidate_lot_matches()
            ensure_matches(self.db)
        return removed

    async def sync(self) -> bool:
        return False


def build_cards_api(settings, db: Database, session, scryfall=None, catalog=None):
    if settings.cards_api_url:
        client = HttpCardsClient(settings.cards_api_url, settings.cards_api_token, session)
        return CardsApi(db, client, settings.cards_sync_catalog_s)
    if catalog is None:
        raise RuntimeError("local cards mode needs a catalog")
    return LocalCardsApi(db, catalog, scryfall)


CardsClient = CardsApi | LocalCardsApi
