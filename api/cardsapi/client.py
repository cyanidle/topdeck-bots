from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import aiohttp

from topbot.models import Card, User, WatchlistItem

from .config import Settings
from .db import CardsDatabase
from .models import CollectionEntry, MatchGroup, SaleCard
from .serialize import (card_from_dict, card_to_dict, group_from_dict, user_from_dict,
                        watchlist_item_from_dict)
from .service import CardsApi

log = logging.getLogger(__name__)

RETRIES = 2
TIMEOUT_S = 120
SCAN_TIMEOUT_S = 3600


class CardsError(RuntimeError):
    def __init__(self, status: int, detail: str):
        super().__init__(f"cards api {status}: {detail}")
        self.status = status
        self.detail = detail


class HttpCardsClient:
    def __init__(self, base_url: str, token: str, session: aiohttp.ClientSession | None = None,
                 timeout_s: int = TIMEOUT_S):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._session = session
        self._own_session = session is None
        self.timeout_s = timeout_s

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession()
        return self._session

    async def aclose(self) -> None:
        if self._own_session and self._session is not None:
            await self._session.close()
            self._session = None

    async def _call(self, method: str, path: str, *, json_body: dict | None = None,
                    params: dict | None = None, data: bytes | None = None,
                    timeout_s: int | None = None) -> dict:
        url = f"{self.base_url}{path}"
        headers = {"Authorization": f"Bearer {self.token}"}
        timeout = aiohttp.ClientTimeout(total=timeout_s or self.timeout_s)
        last: Exception | None = None
        for attempt in range(RETRIES + 1):
            try:
                async with self.session.request(method, url, json=json_body, params=params,
                                                data=data, headers=headers,
                                                timeout=timeout) as response:
                    if response.status >= 500 and attempt < RETRIES:
                        last = CardsError(response.status, await response.text())
                        await asyncio.sleep(1 + attempt)
                        continue
                    text = await response.text()
                    try:
                        payload = json.loads(text) if text else {}
                    except ValueError:
                        payload = {"detail": text[:200]}
                    if response.status >= 400:
                        raise CardsError(response.status, str(payload.get("detail", payload)))
                    return payload
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                last = exc
                if attempt < RETRIES:
                    await asyncio.sleep(1 + attempt)
                    continue
                raise CardsError(0, repr(exc)) from exc
        raise CardsError(0, repr(last))

    async def health(self) -> dict:
        return await self._call("GET", "/healthz")

    async def ensure_user(self, user_id: int, username: str | None = None,
                          first_name: str | None = None, trade: bool = False) -> User:
        payload = await self._call("POST", "/v1/users",
                                   json_body={"id": user_id, "username": username,
                                              "first_name": first_name, "trade": trade})
        return user_from_dict(payload)

    async def get_user(self, user_id: int) -> User:
        return user_from_dict(await self._call("GET", f"/v1/users/{user_id}"))

    async def update_windows(self, user_id: int, windows: tuple[int, ...]) -> User:
        payload = await self._call("POST", f"/v1/users/{user_id}/windows",
                                   json_body={"windows": list(windows)})
        return user_from_dict(payload)

    async def update_mute(self, user_id: int, until: int | None) -> User:
        payload = await self._call("POST", f"/v1/users/{user_id}/mute", json_body={"until": until})
        return user_from_dict(payload)

    async def suggest(self, query: str, limit: int = 5) -> list[str]:
        payload = await self._call("GET", "/v1/catalog/suggest", params={"q": query, "limit": limit})
        return list(payload.get("names") or [])

    async def resolve_card(self, query: str) -> Card | None:
        payload = await self._call("POST", "/v1/cards/resolve", json_body={"query": query})
        return card_from_dict(payload.get("card"))

    async def find_card(self, query: str) -> Card | None:
        payload = await self._call("GET", "/v1/cards/find", params={"q": query})
        return card_from_dict(payload.get("card"))

    async def add_wish(self, user_id: int, card: Card | None = None,
                       *, query: str | None = None) -> tuple[bool, Card | None]:
        body: dict = {"user_id": user_id}
        if query:
            body["query"] = query
        if card is not None:
            body["card"] = card_to_dict(card)
        payload = await self._call("POST", "/v1/watchlist", json_body=body)
        return bool(payload.get("added")), card_from_dict(payload.get("card"))

    async def remove_wish(self, user_id: int, card_id: int) -> bool:
        payload = await self._call("DELETE", f"/v1/watchlist/{user_id}/{card_id}")
        return bool(payload.get("removed"))

    async def watchlist(self, user_id: int) -> list[WatchlistItem]:
        payload = await self._call("GET", f"/v1/watchlist/{user_id}")
        return [watchlist_item_from_dict(item) for item in payload.get("items") or []]

    async def resolve_print(self, set_code: str, number: str) -> Card | None:
        payload = await self._call("GET", f"/v1/prints/{set_code}/{number}")
        return card_from_dict(payload.get("card"))

    async def resolve_prints(self, keys) -> dict[tuple[str, str], Card]:
        unique = sorted(set((str(code), str(number)) for code, number in keys))
        payload = await self._call("POST", "/v1/prints/resolve",
                                   json_body={"keys": [[code, number] for code, number in unique]})
        resolved: dict[tuple[str, str], Card] = {}
        for item in payload.get("prints") or []:
            card = card_from_dict(item.get("card"))
            if card is not None:
                resolved[(item["set_code"], item["number"])] = card
        return resolved

    async def get_collection_card(self, user_id: int, set_code: str, number: str) -> CollectionEntry | None:
        entries = await self.list_collection(user_id)
        return next((entry for entry in entries
                     if entry.set_code == set_code and entry.number == number), None)

    async def collection_entry(self, user_id: int, entry_id: int) -> CollectionEntry | None:
        payload = await self._call("GET", f"/v1/collection/{user_id}/{entry_id}")
        return _entry(payload.get("entry"))

    async def change_count(self, user_id: int, set_code: str, number: str, delta: int) -> CollectionEntry | None:
        payload = await self._call("POST", "/v1/collection/count",
                                   json_body={"user_id": user_id, "set_code": set_code,
                                              "number": number, "delta": delta})
        return _entry(payload.get("entry"))

    async def remove_card(self, user_id: int, set_code: str, number: str) -> bool:
        payload = await self._call("POST", "/v1/collection/remove",
                                   json_body={"user_id": user_id, "set_code": set_code,
                                              "number": number})
        return bool(payload.get("removed"))

    async def remove_collection_entry(self, user_id: int, entry_id: int) -> bool:
        payload = await self._call("DELETE", f"/v1/collection/{user_id}/{entry_id}")
        return bool(payload.get("removed"))

    async def list_collection(self, user_id: int) -> list[CollectionEntry]:
        payload = await self._call("GET", f"/v1/collection/{user_id}")
        return [_entry(item) for item in payload.get("entries") or []]

    async def collection_total(self, user_id: int) -> int:
        payload = await self._call("GET", f"/v1/collection/{user_id}/total")
        return int(payload.get("total") or 0)

    async def add_sale(self, user_id: int, set_code: str, number: str, *, name_norm: str = "",
                       name_en: str | None = None, name_ru: str | None = None,
                       count: int = 1) -> SaleCard:
        payload = await self._call("POST", "/v1/sale",
                                   json_body={"user_id": user_id, "set_code": set_code,
                                              "number": number, "name_norm": name_norm,
                                              "name_en": name_en, "name_ru": name_ru, "count": count})
        return _sale(payload.get("entry"))

    async def sale_by_id(self, user_id: int, entry_id: int) -> SaleCard | None:
        payload = await self._call("GET", f"/v1/sale/{user_id}/{entry_id}")
        return _sale(payload.get("entry"))

    async def sale_by_key(self, user_id: int, set_code: str, number: str) -> SaleCard | None:
        entries = await self.list_sale(user_id)
        return next((entry for entry in entries
                     if entry.set_code == set_code and entry.number == number), None)

    async def change_sale_count(self, user_id: int, entry_id: int, delta: int) -> SaleCard | None:
        payload = await self._call("POST", f"/v1/sale/{entry_id}/count",
                                   json_body={"user_id": user_id, "delta": delta})
        return _sale(payload.get("entry"))

    async def remove_sale(self, user_id: int, entry_id: int) -> SaleCard | None:
        payload = await self._call("DELETE", f"/v1/sale/{user_id}/{entry_id}")
        return _sale(payload.get("entry"))

    async def list_sale(self, user_id: int) -> list[SaleCard]:
        payload = await self._call("GET", f"/v1/sale/{user_id}")
        return [_sale(item) for item in payload.get("entries") or []]

    async def sale_total(self, user_id: int) -> int:
        payload = await self._call("GET", f"/v1/sale/{user_id}/total")
        return int(payload.get("total") or 0)

    async def fill_sale_names(self, user_id: int) -> int:
        payload = await self._call("POST", "/v1/sale/fill-names", json_body={"user_id": user_id})
        return int(payload.get("filled") or 0)

    async def find_trade_matches(self, buyer_id: int) -> list[MatchGroup]:
        payload = await self._call("GET", f"/v1/trade/matches/{buyer_id}")
        return [group_from_dict(group) for group in payload.get("groups") or []]

    async def match_updates(self, buyer_id: int) -> list[MatchGroup]:
        payload = await self._call("GET", f"/v1/trade/updates/{buyer_id}")
        return [group_from_dict(group) for group in payload.get("groups") or []]

    async def matching_buyers(self, sale_ids: list[int]) -> list[int]:
        payload = await self._call("POST", "/v1/trade/buyers", json_body={"sale_ids": sale_ids})
        return [int(user_id) for user_id in payload.get("buyers") or []]

    async def record_match_push(self, buyer_id: int, seller_id: int, signature: str) -> None:
        await self._call("POST", "/v1/trade/push",
                         json_body={"buyer_id": buyer_id, "seller_id": seller_id,
                                    "signature": signature})

    async def ignored_sellers(self, user_id: int) -> set[int]:
        payload = await self._call("GET", f"/v1/trade/ignores/{user_id}")
        return {int(seller_id) for seller_id in payload.get("sellers") or []}

    async def ignore_seller(self, user_id: int, seller_id: int) -> bool:
        payload = await self._call("POST", "/v1/trade/ignores",
                                   json_body={"user_id": user_id, "seller_id": seller_id})
        return bool(payload.get("added"))

    async def unignore_all(self, user_id: int) -> int:
        payload = await self._call("DELETE", f"/v1/trade/ignores/{user_id}")
        return int(payload.get("removed") or 0)

    async def trade_user_ids(self) -> list[int]:
        payload = await self._call("GET", "/v1/trade/users")
        return [int(user_id) for user_id in payload.get("users") or []]

    async def mark_trade_user(self, user_id: int) -> None:
        await self._call("POST", f"/v1/trade/users/{user_id}")

    async def contact_known(self, user_id: int, other_id: int) -> bool:
        payload = await self._call("GET", "/v1/trade/contacts",
                                   params={"user_id": user_id, "other_id": other_id})
        return bool(payload.get("known"))

    async def record_contact(self, user_id: int, other_id: int) -> None:
        await self._call("POST", "/v1/trade/contacts",
                         json_body={"user_id": user_id, "other_id": other_id})

    async def relay_target(self, from_id: int) -> int | None:
        payload = await self._call("GET", f"/v1/trade/relays/{from_id}")
        return None if payload.get("to_id") is None else int(payload["to_id"])

    async def set_relay(self, from_id: int, to_id: int) -> None:
        await self._call("POST", "/v1/trade/relays", json_body={"from_id": from_id, "to_id": to_id})

    async def clear_relay(self, from_id: int) -> None:
        await self._call("DELETE", f"/v1/trade/relays/{from_id}")

    async def sync_core(self, since: int | None = None) -> dict:
        params = {"since": since} if since is not None else None
        return await self._call("GET", "/v1/sync/core", params=params)

    async def sync_catalog(self) -> dict:
        return await self._call("GET", "/v1/sync/catalog")

    async def scan(self, path: str | Path, stride: int | None = None) -> dict:
        source = Path(path)
        params: dict[str, object] = {"name": source.name}
        if stride is not None:
            params["stride"] = stride
        return await self._call("POST", "/v1/scan", params=params, data=source.read_bytes(),
                                timeout_s=SCAN_TIMEOUT_S)


class LocalCardsClient:
    """In-process бэкенд для тестов и локального запуска без HTTP."""

    def __init__(self, db: CardsDatabase, api: CardsApi):
        self.db = db
        self.api = api

    async def aclose(self) -> None:
        self.db.close()

    async def health(self) -> dict:
        return self.api.health()

    async def ensure_user(self, user_id: int, username: str | None = None,
                          first_name: str | None = None, trade: bool = False) -> User:
        user = self.db.ensure_user(user_id, username, first_name)
        if trade:
            self.db.mark_trade_user(user_id)
        return user

    async def get_user(self, user_id: int) -> User:
        return self.db.get_user(user_id)

    async def update_windows(self, user_id: int, windows: tuple[int, ...]) -> User:
        return self.db.update_windows(user_id, windows)

    async def update_mute(self, user_id: int, until: int | None) -> User:
        return self.db.update_mute(user_id, until)

    async def suggest(self, query: str, limit: int = 5) -> list[str]:
        return await self.api.suggest(query, limit)

    async def resolve_card(self, query: str) -> Card | None:
        return await self.api.resolve_card(query)

    async def find_card(self, query: str) -> Card | None:
        return self.db.find_card(query)

    async def add_wish(self, user_id: int, card: Card | None = None,
                       *, query: str | None = None) -> tuple[bool, Card | None]:
        result = await self.api.add_wish(user_id, card=card, query=query)
        return bool(result["added"]), result["card"]

    async def remove_wish(self, user_id: int, card_id: int) -> bool:
        return self.db.remove_from_watchlist(user_id, card_id)

    async def watchlist(self, user_id: int) -> list[WatchlistItem]:
        return self.db.watchlist(user_id)

    async def resolve_print(self, set_code: str, number: str) -> Card | None:
        return await self.api.resolve_print(set_code, number)

    async def resolve_prints(self, keys) -> dict[tuple[str, str], Card]:
        return await self.api.resolve_prints(keys)

    async def get_collection_card(self, user_id: int, set_code: str, number: str) -> CollectionEntry | None:
        return self.db.get_card(user_id, set_code, number)

    async def collection_entry(self, user_id: int, entry_id: int) -> CollectionEntry | None:
        return self.db.entry_by_id(user_id, entry_id)

    async def change_count(self, user_id: int, set_code: str, number: str, delta: int) -> CollectionEntry | None:
        return self.db.change_count(user_id, set_code, number, delta)

    async def remove_card(self, user_id: int, set_code: str, number: str) -> bool:
        return self.db.remove_card(user_id, set_code, number)

    async def remove_collection_entry(self, user_id: int, entry_id: int) -> bool:
        return self.db.remove_by_id(user_id, entry_id)

    async def list_collection(self, user_id: int) -> list[CollectionEntry]:
        return self.db.list_cards(user_id)

    async def collection_total(self, user_id: int) -> int:
        return self.db.collection_total(user_id)

    async def add_sale(self, user_id: int, set_code: str, number: str, *, name_norm: str = "",
                       name_en: str | None = None, name_ru: str | None = None,
                       count: int = 1) -> SaleCard:
        return self.db.add_sale(user_id, set_code, number, name_norm=name_norm, name_en=name_en,
                                name_ru=name_ru, count=count)

    async def sale_by_id(self, user_id: int, entry_id: int) -> SaleCard | None:
        return self.db.sale_by_id(user_id, entry_id)

    async def sale_by_key(self, user_id: int, set_code: str, number: str) -> SaleCard | None:
        return self.db.sale_by_key(user_id, set_code, number)

    async def change_sale_count(self, user_id: int, entry_id: int, delta: int) -> SaleCard | None:
        return self.db.change_sale_count(user_id, entry_id, delta)

    async def remove_sale(self, user_id: int, entry_id: int) -> SaleCard | None:
        return self.db.remove_sale(user_id, entry_id)

    async def list_sale(self, user_id: int) -> list[SaleCard]:
        return self.db.list_sale(user_id)

    async def sale_total(self, user_id: int) -> int:
        return self.db.sale_total(user_id)

    async def fill_sale_names(self, user_id: int) -> int:
        keys = self.db.sales_without_name(user_id)
        resolved = await self.api.resolve_prints(keys)
        named = {(code, number): card for (code, number), card in resolved.items() if card is not None}
        return self.db.fill_sale_names(user_id, named)

    async def find_trade_matches(self, buyer_id: int) -> list[MatchGroup]:
        return self.db.find_trade_matches(buyer_id)

    async def match_updates(self, buyer_id: int) -> list[MatchGroup]:
        return self.db.match_updates(buyer_id)

    async def matching_buyers(self, sale_ids: list[int]) -> list[int]:
        return self.db.matching_buyers(sale_ids)

    async def record_match_push(self, buyer_id: int, seller_id: int, signature: str) -> None:
        self.db.record_match_push(buyer_id, seller_id, signature)

    async def ignored_sellers(self, user_id: int) -> set[int]:
        return self.db.ignored_sellers(user_id)

    async def ignore_seller(self, user_id: int, seller_id: int) -> bool:
        return self.db.ignore_seller(user_id, seller_id)

    async def unignore_all(self, user_id: int) -> int:
        return self.db.unignore_all(user_id)

    async def trade_user_ids(self) -> list[int]:
        return self.db.trade_user_ids()

    async def mark_trade_user(self, user_id: int) -> None:
        self.db.mark_trade_user(user_id)

    async def contact_known(self, user_id: int, other_id: int) -> bool:
        return self.db.contact_known(user_id, other_id)

    async def record_contact(self, user_id: int, other_id: int) -> None:
        self.db.record_contact(user_id, other_id)

    async def relay_target(self, from_id: int) -> int | None:
        return self.db.relay_target(from_id)

    async def set_relay(self, from_id: int, to_id: int) -> None:
        self.db.set_relay(from_id, to_id)

    async def clear_relay(self, from_id: int) -> None:
        self.db.clear_relay(from_id)

    async def sync_core(self, since: int | None = None) -> dict:
        return self.api.sync_core(since)

    async def sync_catalog(self) -> dict:
        return self.api.sync_catalog()

    async def scan(self, path: str | Path, stride: int | None = None) -> dict:
        return await asyncio.to_thread(self.api.scan, path, stride)


def local_client(db_path: str, settings: Settings | None = None, scryfall=None) -> LocalCardsClient:
    settings = settings or Settings()
    db = CardsDatabase(db_path)
    return LocalCardsClient(db, CardsApi(db, settings, scryfall))


def http_client(base_url: str, token: str,
                session: aiohttp.ClientSession | None = None) -> HttpCardsClient:
    return HttpCardsClient(base_url, token, session)


CardsClient = HttpCardsClient | LocalCardsClient


def _entry(payload: dict | None) -> CollectionEntry | None:
    if not payload:
        return None
    return CollectionEntry(id=int(payload["id"]), user_id=int(payload["user_id"]),
                           set_code=payload["set_code"], number=payload["number"],
                           count=int(payload["count"]), created_at=int(payload["created_at"]),
                           updated_at=int(payload["updated_at"]))


def _sale(payload: dict | None) -> SaleCard | None:
    if not payload:
        return None
    return SaleCard(id=int(payload["id"]), user_id=int(payload["user_id"]),
                    set_code=payload["set_code"], number=payload["number"],
                    name_norm=payload.get("name_norm") or "", name_en=payload.get("name_en"),
                    name_ru=payload.get("name_ru"), count=int(payload["count"]),
                    created_at=int(payload["created_at"]), updated_at=int(payload["updated_at"]))
