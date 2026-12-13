from __future__ import annotations

from pydantic import BaseModel, Field


class UserIn(BaseModel):
    id: int
    username: str | None = None
    first_name: str | None = None
    trade: bool = False


class WindowsIn(BaseModel):
    windows: list[int]


class MuteIn(BaseModel):
    until: int | None = None


class ResolveIn(BaseModel):
    query: str


class CardIn(BaseModel):
    name_en: str
    name_ru: str | None = None
    oracle_id: str | None = None
    scryfall_id: str | None = None
    set_code: str | None = None
    collector_no: str | None = None
    image_url: str | None = None
    artist: str | None = None
    id: int | None = None


class WishIn(BaseModel):
    user_id: int
    query: str | None = None
    card: CardIn | None = None


class PrintKeysIn(BaseModel):
    keys: list[tuple[str, str]] = Field(default_factory=list)


class CountIn(BaseModel):
    user_id: int
    set_code: str
    number: str
    delta: int


class RemoveIn(BaseModel):
    user_id: int
    set_code: str
    number: str


class SaleIn(BaseModel):
    user_id: int
    set_code: str
    number: str
    name_norm: str = ""
    name_en: str | None = None
    name_ru: str | None = None
    count: int = 1


class SaleCountIn(BaseModel):
    user_id: int
    delta: int


class UserIdIn(BaseModel):
    user_id: int


class BuyersIn(BaseModel):
    sale_ids: list[int] = Field(default_factory=list)


class PushIn(BaseModel):
    buyer_id: int
    seller_id: int
    signature: str


class IgnoreIn(BaseModel):
    user_id: int
    seller_id: int


class ContactIn(BaseModel):
    user_id: int
    other_id: int


class RelayIn(BaseModel):
    from_id: int
    to_id: int
