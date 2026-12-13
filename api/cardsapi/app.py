from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from .config import Settings
from .db import CardsDatabase
from .schemas import (BuyersIn, ContactIn, CountIn, IgnoreIn, MuteIn, PrintKeysIn, PushIn,
                      RelayIn, RemoveIn, ResolveIn, SaleCountIn, SaleIn, UserIdIn, UserIn, WindowsIn,
                      WishIn)
from .serialize import (card_from_dict, card_to_dict, entry_to_dict, group_to_dict, sale_to_dict,
                        user_to_dict, watchlist_item_to_dict)
from .service import CardsApi, ScannerUnavailable

CATALOG_PERIOD_S = 6 * 3600
SCAN_MAX_BYTES = 256 * 1024 * 1024
# Сервис публикуется под /api: префикс срезается здесь, поэтому маршруты объявлены
# один раз, а vhost может проксировать и корень. Токен один — для доверенных
# сервисов (боевые боты, будущий сайт коллекции).
MOUNT_PREFIXES = ("/api",)

log = logging.getLogger(__name__)


class MountPrefix:
    def __init__(self, app, prefixes: tuple[str, ...]):
        self.app = app
        self.prefixes = prefixes

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            path = scope["path"]
            for prefix in self.prefixes:
                if path == prefix or path.startswith(prefix + "/"):
                    scope = dict(scope, path=path[len(prefix):] or "/",
                                 root_path=scope.get("root_path", "") + prefix)
                    break
        await self.app(scope, receive, send)


def _auth(token: str):
    expected = f"Bearer {token}"

    async def require(authorization: str | None = Header(default=None)) -> None:
        if not authorization or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="invalid token")

    return require


async def _catalog_loop(api: CardsApi) -> None:
    while True:
        try:
            added = await api.refresh_catalog()
            log.info("catalog refreshed", extra={"names": added, "total": api.db.card_names_count()})
            sets = await api.refresh_sets()
            if sets:
                log.info("set catalog refreshed", extra={"sets": sets})
            filled = await api.fill_russian_names()
            if filled:
                log.info("russian names filled", extra={"cards": filled})
        except Exception:
            log.exception("catalog refresh failed")
        await asyncio.sleep(CATALOG_PERIOD_S)


def create_app(api: CardsApi, settings: Settings) -> FastAPI:
    if not settings.token:
        raise RuntimeError("CARDS_TOKEN is empty: the API must not run without authentication")
    require_token = _auth(settings.token)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        task = asyncio.create_task(_catalog_loop(api), name="catalog")
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    app = FastAPI(title="cardsapi", docs_url=None, redoc_url=None, lifespan=lifespan)
    router = APIRouter(prefix="/v1", dependencies=[Depends(require_token)])
    db = api.db

    @app.get("/healthz")
    async def healthz():
        return JSONResponse(api.health())

    @router.post("/users")
    async def ensure_user(body: UserIn):
        user = db.ensure_user(body.id, body.username, body.first_name)
        if body.trade:
            db.mark_trade_user(body.id)
        return JSONResponse(user_to_dict(user))

    @router.get("/users/{user_id}")
    async def get_user(user_id: int):
        try:
            user = db.get_user(user_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="unknown user")
        return JSONResponse(user_to_dict(user))

    @router.post("/users/{user_id}/windows")
    async def update_windows(user_id: int, body: WindowsIn):
        try:
            user = db.update_windows(user_id, tuple(body.windows))
        except KeyError:
            raise HTTPException(status_code=404, detail="unknown user")
        return JSONResponse(user_to_dict(user))

    @router.post("/users/{user_id}/mute")
    async def update_mute(user_id: int, body: MuteIn):
        try:
            user = db.update_mute(user_id, body.until)
        except KeyError:
            raise HTTPException(status_code=404, detail="unknown user")
        return JSONResponse(user_to_dict(user))

    @router.get("/catalog/suggest")
    async def suggest(q: str, limit: int = Query(default=5, ge=1, le=20)):
        return JSONResponse({"names": await api.suggest(q, limit)})

    @router.post("/cards/resolve")
    async def resolve_card(body: ResolveIn):
        return JSONResponse({"card": card_to_dict(await api.resolve_card(body.query))})

    @router.get("/cards/find")
    async def find_card(q: str):
        return JSONResponse({"card": card_to_dict(db.find_card(q))})

    @router.post("/watchlist")
    async def add_wish(body: WishIn):
        card = card_from_dict(body.card.model_dump()) if body.card else None
        result = await api.add_wish(body.user_id, card, query=body.query)
        return JSONResponse({"added": result["added"], "card": card_to_dict(result["card"])})

    @router.get("/watchlist/{user_id}")
    async def watchlist(user_id: int):
        return JSONResponse({"items": [watchlist_item_to_dict(item) for item in db.watchlist(user_id)]})

    @router.delete("/watchlist/{user_id}/{card_id}")
    async def remove_wish(user_id: int, card_id: int):
        return JSONResponse({"removed": db.remove_from_watchlist(user_id, card_id)})

    @router.get("/prints/{set_code}/{number}")
    async def resolve_print(set_code: str, number: str):
        return JSONResponse({"card": card_to_dict(await api.resolve_print(set_code, number))})

    @router.post("/prints/resolve")
    async def resolve_prints(body: PrintKeysIn):
        resolved = await api.resolve_prints([(code, number) for code, number in body.keys])
        return JSONResponse({"prints": [
            {"set_code": code, "number": number, "card": card_to_dict(card)}
            for (code, number), card in resolved.items()
        ]})

    @router.get("/collection/{user_id}")
    async def list_collection(user_id: int):
        return JSONResponse({"entries": [entry_to_dict(entry) for entry in db.list_cards(user_id)],
                             "total": db.collection_total(user_id)})

    @router.get("/collection/{user_id}/total")
    async def collection_total(user_id: int):
        return JSONResponse({"total": db.collection_total(user_id)})

    @router.get("/collection/{user_id}/{entry_id}")
    async def collection_entry(user_id: int, entry_id: int):
        return JSONResponse({"entry": entry_to_dict(db.entry_by_id(user_id, entry_id))})

    @router.post("/collection/count")
    async def change_count(body: CountIn):
        entry = db.change_count(body.user_id, body.set_code, body.number, body.delta)
        return JSONResponse({"entry": entry_to_dict(entry)})

    @router.post("/collection/remove")
    async def remove_card(body: RemoveIn):
        return JSONResponse({"removed": db.remove_card(body.user_id, body.set_code, body.number)})

    @router.delete("/collection/{user_id}/{entry_id}")
    async def remove_entry(user_id: int, entry_id: int):
        return JSONResponse({"removed": db.remove_by_id(user_id, entry_id)})

    @router.get("/sale/{user_id}")
    async def list_sale(user_id: int):
        return JSONResponse({"entries": [sale_to_dict(entry) for entry in db.list_sale(user_id)],
                             "total": db.sale_total(user_id)})

    @router.get("/sale/{user_id}/total")
    async def sale_total(user_id: int):
        return JSONResponse({"total": db.sale_total(user_id)})

    @router.get("/sale/{user_id}/{entry_id}")
    async def sale_entry(user_id: int, entry_id: int):
        return JSONResponse({"entry": sale_to_dict(db.sale_by_id(user_id, entry_id))})

    @router.post("/sale")
    async def add_sale(body: SaleIn):
        entry = db.add_sale(body.user_id, body.set_code, body.number, name_norm=body.name_norm,
                            name_en=body.name_en, name_ru=body.name_ru, count=body.count)
        return JSONResponse({"entry": sale_to_dict(entry)})

    @router.post("/sale/{entry_id}/count")
    async def change_sale_count(entry_id: int, body: SaleCountIn):
        entry = db.change_sale_count(body.user_id, entry_id, body.delta)
        return JSONResponse({"entry": sale_to_dict(entry)})

    @router.delete("/sale/{user_id}/{entry_id}")
    async def remove_sale(user_id: int, entry_id: int):
        return JSONResponse({"entry": sale_to_dict(db.remove_sale(user_id, entry_id))})

    @router.post("/sale/fill-names")
    async def fill_sale_names(body: UserIdIn):
        keys = db.sales_without_name(body.user_id)
        resolved = await api.resolve_prints(keys)
        named = {(code, number): card for (code, number), card in resolved.items() if card is not None}
        return JSONResponse({"filled": db.fill_sale_names(body.user_id, named)})

    @router.get("/trade/matches/{user_id}")
    async def trade_matches(user_id: int):
        return JSONResponse({"groups": [group_to_dict(group) for group in db.find_trade_matches(user_id)]})

    @router.get("/trade/updates/{user_id}")
    async def trade_updates(user_id: int):
        return JSONResponse({"groups": [group_to_dict(group) for group in db.match_updates(user_id)]})

    @router.post("/trade/buyers")
    async def trade_buyers(body: BuyersIn):
        return JSONResponse({"buyers": db.matching_buyers(body.sale_ids)})

    @router.post("/trade/push")
    async def trade_push(body: PushIn):
        db.record_match_push(body.buyer_id, body.seller_id, body.signature)
        return JSONResponse({"ok": True})

    @router.get("/trade/ignores/{user_id}")
    async def trade_ignores(user_id: int):
        return JSONResponse({"sellers": sorted(db.ignored_sellers(user_id))})

    @router.post("/trade/ignores")
    async def trade_ignore(body: IgnoreIn):
        return JSONResponse({"added": db.ignore_seller(body.user_id, body.seller_id)})

    @router.delete("/trade/ignores/{user_id}")
    async def trade_unignore(user_id: int):
        return JSONResponse({"removed": db.unignore_all(user_id)})

    @router.get("/trade/users")
    async def trade_users():
        return JSONResponse({"users": db.trade_user_ids()})

    @router.post("/trade/users/{user_id}")
    async def mark_trade_user(user_id: int):
        db.mark_trade_user(user_id)
        return JSONResponse({"ok": True})

    @router.get("/trade/contacts")
    async def trade_contact(user_id: int, other_id: int):
        return JSONResponse({"known": db.contact_known(user_id, other_id)})

    @router.post("/trade/contacts")
    async def record_contact(body: ContactIn):
        db.record_contact(body.user_id, body.other_id)
        return JSONResponse({"ok": True})

    @router.get("/trade/relays/{from_id}")
    async def relay_target(from_id: int):
        return JSONResponse({"to_id": db.relay_target(from_id)})

    @router.post("/trade/relays")
    async def set_relay(body: RelayIn):
        db.set_relay(body.from_id, body.to_id)
        return JSONResponse({"ok": True})

    @router.delete("/trade/relays/{from_id}")
    async def clear_relay(from_id: int):
        db.clear_relay(from_id)
        return JSONResponse({"ok": True})

    @router.get("/sync/core")
    async def sync_core(since: int | None = None):
        return JSONResponse(api.sync_core(since))

    @router.get("/sync/catalog")
    async def sync_catalog():
        return JSONResponse(api.sync_catalog())

    @router.post("/scan")
    async def scan(request: Request, stride: int | None = Query(default=None, ge=1, le=10),
                   name: str = Query(default="media")):
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > SCAN_MAX_BYTES:
            raise HTTPException(status_code=413, detail="media is too large")
        body = await request.body()
        if not body:
            raise HTTPException(status_code=400, detail="empty body")
        suffix = Path(name).suffix or ".bin"
        with tempfile.TemporaryDirectory(prefix="cardsapi-") as tmp:
            path = Path(tmp) / f"media{suffix}"
            path.write_bytes(body)
            try:
                report = await asyncio.to_thread(api.scan, path, stride)
            except ScannerUnavailable as exc:
                raise HTTPException(status_code=503, detail=str(exc))
        log.info("scan served", extra={"name": name, "bytes": len(body), "cards": report.get("count")})
        return JSONResponse(report)

    @router.get("/version")
    async def version():
        return JSONResponse({"api": "cardsapi", "time": int(time.time())})

    app.include_router(router)

    return app


def build_app(settings: Settings, db: CardsDatabase | None = None, scryfall=None) -> FastAPI:
    db = db or CardsDatabase(settings.db_path)
    api = CardsApi(db, settings, scryfall)
    return MountPrefix(create_app(api, settings), MOUNT_PREFIXES)
