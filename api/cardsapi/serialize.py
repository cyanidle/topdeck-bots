from __future__ import annotations

from dataclasses import asdict

from topbot.models import Card, User, WatchlistItem

from .models import CollectionEntry, MatchGroup, MatchedCard, SaleCard

CARD_FIELDS = ("name_en", "name_ru", "oracle_id", "scryfall_id", "set_code", "collector_no",
               "image_url", "artist", "id")


def watchlist_item_to_dict(item: WatchlistItem) -> dict:
    return {"id": item.id, "card_id": item.card_id, "name_en": item.name_en,
            "name_ru": item.name_ru, "image_url": item.image_url}


def watchlist_item_from_dict(data: dict) -> WatchlistItem:
    return WatchlistItem(id=int(data["id"]), card_id=int(data["card_id"]),
                         name_en=data["name_en"], name_ru=data.get("name_ru"),
                         image_url=data.get("image_url"))


def card_to_dict(card: Card | None) -> dict | None:
    return None if card is None else asdict(card)


def card_from_dict(data: dict | None) -> Card | None:
    if not data:
        return None
    return Card(**{name: data.get(name) for name in CARD_FIELDS})


def user_to_dict(user: User) -> dict:
    return {"id": user.id, "username": user.username, "windows": list(user.windows),
            "muted_until": user.muted_until}


def user_from_dict(data: dict) -> User:
    return User(id=int(data["id"]), username=data.get("username"),
                windows=tuple(int(window) for window in data.get("windows") or ()),
                muted_until=data.get("muted_until"))


def entry_to_dict(entry: CollectionEntry | None) -> dict | None:
    return None if entry is None else asdict(entry)


def sale_to_dict(entry: SaleCard | None) -> dict | None:
    return None if entry is None else asdict(entry)


def matched_to_dict(card: MatchedCard) -> dict:
    return {"sale_id": card.sale_id, "set_code": card.set_code, "number": card.number,
            "name_en": card.name_en, "name_ru": card.name_ru, "count": card.count}


def matched_from_dict(data: dict) -> MatchedCard:
    return MatchedCard(sale_id=int(data["sale_id"]), set_code=data.get("set_code") or "",
                       number=data.get("number") or "", name_en=data.get("name_en"),
                       name_ru=data.get("name_ru"), count=int(data.get("count") or 0))


def group_to_dict(group: MatchGroup) -> dict:
    return {"seller_id": group.seller_id, "username": group.username,
            "first_name": group.first_name, "cards": [matched_to_dict(card) for card in group.cards],
            "signature": group.signature, "ignored": group.ignored}


def group_from_dict(data: dict) -> MatchGroup:
    return MatchGroup(seller_id=int(data["seller_id"]), username=data.get("username"),
                      first_name=data.get("first_name"),
                      cards=tuple(matched_from_dict(card) for card in data.get("cards") or ()),
                      signature=data.get("signature") or "", ignored=bool(data.get("ignored")))
