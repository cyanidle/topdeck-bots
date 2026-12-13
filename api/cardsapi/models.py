from __future__ import annotations

from dataclasses import dataclass

from topbot.models import Card, User, WatchlistItem

__all__ = ["Card", "CollectionEntry", "MatchGroup", "MatchedCard", "SaleCard", "ScanCard",
           "User", "WatchlistItem"]


@dataclass(frozen=True, slots=True)
class CollectionEntry:
    id: int
    user_id: int
    set_code: str
    number: str
    count: int
    created_at: int
    updated_at: int


@dataclass(frozen=True, slots=True)
class ScanCard:
    identity: str
    set_code: str
    number: str
    name: str | None
    identified_by: str | None
    confidence: float


@dataclass(frozen=True, slots=True)
class SaleCard:
    id: int
    user_id: int
    set_code: str
    number: str
    name_norm: str
    name_en: str | None
    name_ru: str | None
    count: int
    created_at: int
    updated_at: int

    @property
    def identity(self) -> str:
        return f"{self.set_code}:{self.number}"

    @property
    def display_name(self) -> str:
        return self.name_ru or self.name_en or ""


@dataclass(frozen=True, slots=True)
class MatchedCard:
    sale_id: int
    set_code: str
    number: str
    name_en: str | None
    name_ru: str | None
    count: int

    @property
    def identity(self) -> str:
        return f"{self.set_code}:{self.number}"

    @property
    def display_name(self) -> str:
        return self.name_ru or self.name_en or ""


@dataclass(frozen=True, slots=True)
class MatchGroup:
    seller_id: int
    username: str | None
    first_name: str | None
    cards: tuple[MatchedCard, ...]
    signature: str
    ignored: bool = False

    @property
    def count(self) -> int:
        return len(self.cards)
