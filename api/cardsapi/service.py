from __future__ import annotations

import logging
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Sequence

from topbot.models import Card

from .config import Settings
from .db import CardsDatabase, normalize_number

log = logging.getLogger(__name__)

CYRILLIC = re.compile(r"[А-Яа-яЁё]")
PRINT_BATCH = 75


class ScannerUnavailable(RuntimeError):
    pass


class CardsApi:
    def __init__(self, db: CardsDatabase, settings: Settings, scryfall=None):
        self.db = db
        self.settings = settings
        self.scryfall = scryfall
        self._scan_set_codes: list[str] | None = None
        self._scanner = None
        self._scanner_error: str | None = None

    def scanner(self):
        if self._scanner is not None:
            return self._scanner
        if self._scanner_error is not None:
            raise ScannerUnavailable(self._scanner_error)
        if not self.settings.scan_enabled:
            self._scanner_error = "scan is disabled (SCAN_ENABLED=0)"
            raise ScannerUnavailable(self._scanner_error)
        try:
            from cardscan import analyze, library_path

            library = library_path()
        except Exception as exc:
            self._scanner_error = f"cardscan is not available: {exc}"
            log.warning("scanner unavailable", extra={"error": self._scanner_error})
            raise ScannerUnavailable(self._scanner_error) from exc
        self._scanner = analyze
        log.info("scanner ready", extra={"library": str(library)})
        return self._scanner

    def scan_set_codes(self) -> list[str]:
        if self._scan_set_codes is None:
            path = Path(self.settings.set_codes_path)
            codes = ([line.strip().upper() for line in path.read_text(encoding="utf-8").splitlines()
                      if line.strip()] if path.is_file() else [])
            self._scan_set_codes = sorted(set(codes))
        return self._scan_set_codes

    def scan(self, path: str | Path, stride: int | None = None) -> dict:
        analyze = self.scanner()
        options: dict[str, object] = {"stride": stride or self.settings.scan_stride}
        index = self.settings.phash_index_path
        if index and Path(index).is_file():
            options["phash_index"] = index
        elif index:
            log.warning("phash index not found, scanning without the image channel",
                        extra={"phash_index": index})
        started = time.monotonic()
        report = analyze(str(path), set_codes=self.scan_set_codes(), **options)
        log.info("scan finished", extra={
            "cards": report.get("count"),
            "identified": report.get("identified"),
            "frames": report.get("frames"),
            "engine_s": report.get("elapsed_seconds"),
            "wall_s": round(time.monotonic() - started, 1),
        })
        return report

    async def suggest(self, query: str, limit: int = 5) -> list[str]:
        found = list(self.db.search_names(query, limit))
        if len(found) < limit and self.scryfall is not None and query.strip():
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
        found = list(dict.fromkeys(found))[:limit]
        if found:
            return found
        card = await self.resolve_card(query)
        return [card.name_en] if card is not None and card.name_en else []

    async def resolve_card(self, query: str) -> Card | None:
        if self.scryfall is None or not query.strip():
            return self.db.find_card(query)
        card = await self.scryfall.named_exact(query) or await self.scryfall.named_fuzzy(query)
        if card is None:
            return self.db.find_card(query)
        if not card.name_ru:
            try:
                card = replace(card, name_ru=await self.scryfall.localized_name(card.name_en))
            except Exception:
                log.warning("localized name lookup failed", extra={"card": card.name_en}, exc_info=True)
        self._remember([card])
        return card

    def _remember(self, cards: Sequence[Card]) -> None:
        for card in cards:
            if card.name_en:
                self.db.remember_card_name(card.name_en, card.name_ru)

    async def add_wish(self, user_id: int, card: Card | None = None,
                       *, query: str | None = None) -> dict:
        self.db.ensure_user(user_id)
        if card is None and query:
            card = await self.resolve_card(query)
        if card is None and query:
            card = Card(name_en=query)
        if card is None or not card.name_en:
            return {"added": False, "card": None}
        if not card.name_ru and self.scryfall is not None and query:
            try:
                card = replace(card, name_ru=await self.scryfall.localized_name(card.name_en))
            except Exception:
                log.warning("localized name lookup failed", extra={"card": card.name_en}, exc_info=True)
        card_id = self.db.upsert_card(
            card.name_en, card.name_norm, name_ru=card.name_ru, oracle_id=card.oracle_id,
            scryfall_id=card.scryfall_id, set_code=card.set_code, collector_no=card.collector_no,
            image_url=card.image_url)
        self.db.remember_card_name(card.name_en, card.name_ru)
        added = self.db.add_to_watchlist(user_id, card_id)
        log.info("wish add", extra={"user": user_id, "card": card.name_en, "card_id": card_id,
                                    "added": added})
        return {"added": added, "card": replace(card, id=card_id), "card_id": card_id}

    async def resolve_print(self, set_code: str, number: str) -> Card | None:
        if self.db.print_lookup_fresh(set_code, number):
            card = self.db.cached_print(set_code, number)
            log.info("print resolve", extra={"set": set_code, "number": number, "source": "cache",
                                             "name": card.name_en if card else None})
            return card
        cards = await self._fetch_prints([(set_code, number)])
        card = cards.get((set_code, number))
        log.info("print resolve", extra={"set": set_code, "number": number, "source": "scryfall",
                                         "name": card.name_en if card else None})
        return card

    async def resolve_prints(self, keys: Sequence[tuple[str, str]]) -> dict[tuple[str, str], Card]:
        unique = sorted(set(keys))
        resolved: dict[tuple[str, str], Card] = {}
        pending: list[tuple[str, str]] = []
        for key in unique:
            card = self.db.cached_print(*key)
            if card is not None:
                resolved[key] = card
            elif not self.db.print_lookup_fresh(*key):
                pending.append(key)
        log.info("resolve prints", extra={"unique": len(unique), "cached": len(resolved),
                                          "pending": len(pending)})
        for start in range(0, len(pending), PRINT_BATCH):
            for key, card in (await self._fetch_prints(pending[start:start + PRINT_BATCH])).items():
                if card is not None:
                    resolved[key] = card
        missing = [key for key in unique if key not in resolved]
        if missing:
            log.info("prints not found on scryfall", extra={
                "missing": ",".join(f"{code}:{number}" for code, number in missing[:30])})
        return resolved

    async def _fetch_prints(self, keys: list[tuple[str, str]]) -> dict[tuple[str, str], Card | None]:
        if not keys or self.scryfall is None:
            if keys:
                log.info("scryfall disabled: prints left unresolved", extra={"keys": len(keys)})
            return {}
        identifiers = [{"set": code.lower(), "collector_number": number} for code, number in keys]
        payload = await self.scryfall.collection(identifiers)
        found: dict[tuple[str, str], Card] = {}
        for card in payload:
            if card.set_code and card.collector_no:
                found[(card.set_code.upper(), normalize_number(card.collector_no))] = card
        log.info("scryfall batch", extra={"requested": len(keys), "found": len(found)})
        result: dict[tuple[str, str], Card | None] = {key: found.get(key) for key in keys}
        for key, card in result.items():
            self.db.cache_print(key[0], key[1], card)
        return result

    def catalog_is_stale(self, now: int | None = None) -> bool:
        now = int(time.time()) if now is None else now
        return (self.db.card_names_count() == 0
                or now - self.db.card_names_synced_at() > self.settings.catalog_ttl_s)

    def sets_are_stale(self, now: int | None = None) -> bool:
        now = int(time.time()) if now is None else now
        return (self.db.sets_count() == 0
                or now - self.db.sets_synced_at() > self.settings.sets_ttl_s)

    async def refresh_catalog(self, force: bool = False) -> int:
        if not force and not self.catalog_is_stale():
            return 0
        if self.scryfall is None:
            return 0
        return self.db.store_names(await self.scryfall.card_names())

    async def refresh_sets(self, force: bool = False) -> int:
        if not force and not self.sets_are_stale():
            return 0
        if self.scryfall is None:
            return 0
        return self.db.save_sets(await self.scryfall.card_sets())

    async def fill_russian_names(self) -> int:
        if self.scryfall is None:
            return 0
        without_ru = self.db.without_ru()
        filled = 0
        for _, name_en in self.db.watchlist_cards_without_ru():
            if name_en in without_ru:
                continue
            try:
                name_ru = await self.scryfall.localized_name(name_en)
            except Exception:
                log.warning("localized name lookup failed", extra={"card": name_en}, exc_info=True)
                continue
            if not name_ru:
                without_ru.add(name_en)
                continue
            self.db.remember_card_name(name_en, name_ru)
            filled += 1
        self.db.store_without_ru(without_ru)
        if filled:
            log.info("russian names filled", extra={"cards": filled})
        return filled

    def sync_core(self, since: int | None) -> dict:
        rev = self.db.rev()
        if since is not None and since == rev:
            return {"rev": rev, "changed": False}
        return {"rev": rev, "changed": True, "cards": self.db.card_rows(),
                "watchlist": self.db.watchlist_rows(), "users": self.db.user_rows()}

    def sync_catalog(self) -> dict:
        return {"rev": self.db.catalog_rev(), "card_names": self.db.card_name_rows(),
                "sets": self.db.sets_rows(), "synced_at": self.db.card_names_synced_at()}

    def health(self) -> dict:
        try:
            self.scanner()
            scanner = "ok"
        except ScannerUnavailable as exc:
            scanner = str(exc)
        return {
            "status": "ok",
            "cards": self.db.counts(),
            "scanner": scanner,
            "scryfall": bool(self.scryfall),
            "catalog_age_s": int(time.time()) - self.db.card_names_synced_at()
            if self.db.card_names_synced_at() else None,
        }
