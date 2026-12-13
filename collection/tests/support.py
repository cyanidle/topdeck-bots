from __future__ import annotations

import asyncio

from cardsapi.client import LocalCardsClient, local_client
from topbot.models import Card


class FakeScryfall:
    def __init__(self, cards=()):
        self.cards = list(cards)

    async def named_exact(self, query: str) -> Card | None:
        return next((card for card in self.cards
                     if card.name_en.lower() == query.strip().lower()), None)

    async def named_fuzzy(self, query: str) -> Card | None:
        return None

    async def autocomplete(self, query: str) -> list[str]:
        return [card.name_en for card in self.cards
                if card.name_en.lower().startswith(query.lower())]

    async def search_multilingual(self, pattern: str, limit: int = 5) -> list[Card]:
        return self.cards[:limit]

    async def localized_name(self, name_en: str) -> str | None:
        card = next((card for card in self.cards if card.name_en == name_en), None)
        return card.name_ru if card else None

    async def card_names(self) -> list[str]:
        return [card.name_en for card in self.cards]

    async def card_sets(self) -> list[tuple[str, str]]:
        return []

    async def collection(self, identifiers: list[dict]) -> list[Card]:
        found: list[Card] = []
        for item in identifiers:
            for card in self.cards:
                if ((card.set_code or "").upper() == item["set"].upper()
                        and (card.collector_no or "") == item["collector_number"]):
                    found.append(card)
        return found


class SyncCards:
    """Синхронная обёртка над клиентом — для утверждений в тестах."""

    def __init__(self, client: LocalCardsClient):
        self._client = client

    def __getattr__(self, name):
        attr = getattr(self._client, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            result = attr(*args, **kwargs)
            return asyncio.run(result) if asyncio.iscoroutine(result) else result

        return call

    def close(self) -> None:
        asyncio.run(self._client.aclose())


def make_cards(scryfall=None) -> tuple[LocalCardsClient, SyncCards]:
    client = local_client(":memory:", scryfall=scryfall)
    return client, SyncCards(client)
