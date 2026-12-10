from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import re
import tempfile
import time
from dataclasses import replace
from html import escape
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import (TelegramBadRequest, TelegramForbiddenError,
                                TelegramNetworkError)
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (Animation, BotCommand, CallbackQuery, Document, ErrorEvent,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message, PhotoSize,
                           Video, VideoNote)

from topbot.catalog import CardCatalog
from topbot.matching import normalize
from topbot.messages import plural
from topbot.models import Card

from .config import Settings
from .db import CollectDatabase, normalize_identity, normalize_number
from .imports import (PAGE_SIZE as LIST_PAGE_SIZE, TARGETS as IMPORT_TARGETS, Button,
                      ImportItem, ImportSession, import_buttons, import_text, parse_card_list,
                      result_text)
from .matches import (SALE_NOTE, WANT_NOTE, card_title, dm_link, dm_text,
                      ignore_button_text, match_text, relay_text, sale_label, seller_label)
from .models import CollectionEntry, MatchGroup
from .resolver import PrintResolver
from .scanner import IMAGE_SUFFIXES, VIDEO_SUFFIXES, report_cards, scan_media

log = logging.getLogger(__name__)
router = Router()

TELEGRAM_TIMEOUT_S = 30.0
NAME_QUERY_MIN = 3
LIST_TEXT_LIMIT = 3500
SUGGEST_LIMIT = 5
MATCH_MESSAGES_LIMIT = 10
MATCH_SCAN_INTERVAL_S = 300
VIEW_KINDS = {"collection": "📦 Коллекция", "sale": "🏷 Продаю", "want": "⭐ Хочу"}
ONE_ID_CALLBACKS = ("del", "sdel", "wdel", "ignore", "relayask", "relayto")
TWO_PART_CALLBACKS = ("cnt", "scnt")
CYRILLIC = re.compile(r"[а-яё]", re.I)
RELAY_TEXT_LIMIT = 3500
MediaObject = PhotoSize | VideoNote | Video | Animation | Document

HELP_TEXT = (
    "Бот торговли картами MTG: списки и матчи по вишлисту.\n\n"
    "Пришли карты — фото, видео (или кружок), файл или просто список названий "
    "строками — я покажу, что разобрал, дам уточнить спорное и спрошу, в какой "
    "из трёх списков это положить.\n\n"
    "📦 Коллекция — всё, что у тебя есть.\n"
    "🏷 Продаю — что готов продать или обменять.\n"
    "⭐ Хочу — вишлист, он же список аукцион-бота: по нему приходят матчи.\n\n"
    "/list — три списка с кнопками: ➖/➕ количество, 🗑 удалить, ⇄ в другой список\n"
    "/matches — кто продаёт твои хотелки\n"
    "/sell TMT:67 — в продаю (/sell TMT:67 3 — три копии)\n"
    "/want Lightning Bolt — в вишлист (можно часть названия, в том числе по-русски)\n\n"
    "Коллекция: /add TMT:67 — добавить, /sub TMT:67 — убрать копию, /del TMT:67 — "
    "удалить запись."
)


class WantFlow(StatesGroup):
    waiting = State()


class ImportFlow(StatesGroup):
    fixing = State()


class Context:
    db: CollectDatabase | None = None
    resolver: PrintResolver | None = None
    catalog: CardCatalog | None = None
    set_codes: list[str] = []
    settings: Settings | None = None
    scan_lock: asyncio.Lock | None = None
    bot: Bot | None = None


ctx = Context()

_imports: dict[int, ImportSession] = {}
_import_counter = itertools.count(1)
_view_pages: dict[tuple[int, str], int] = {}

COMMANDS = [
    BotCommand(command="start", description="Что умеет бот"),
    BotCommand(command="help", description="Помощь"),
    BotCommand(command="list", description="Коллекция, продаю, хочу"),
    BotCommand(command="matches", description="Матчи по вишлисту"),
    BotCommand(command="add", description="Добавить в коллекцию (SET:номер или имя)"),
    BotCommand(command="sub", description="Убрать копию из коллекции (SET:номер)"),
    BotCommand(command="del", description="Удалить запись из коллекции (SET:номер)"),
    BotCommand(command="sell", description="Добавить в список «продаю»"),
    BotCommand(command="want", description="Добавить в вишлист"),
    BotCommand(command="cancel", description="Отменить пересылку сообщения"),
]


def init_context(settings: Settings, db: CollectDatabase, resolver: PrintResolver,
                 set_codes: list[str], bot: Bot, catalog: CardCatalog) -> None:
    ctx.settings = settings
    ctx.db = db
    ctx.resolver = resolver
    ctx.catalog = catalog
    ctx.set_codes = set_codes
    ctx.scan_lock = asyncio.Lock()
    ctx.bot = bot
    log.info("context ready", extra={"set_codes": len(ctx.set_codes), "db": settings.db_path})


def create_bot(settings: Settings) -> Bot:
    session = (AiohttpSession(proxy=settings.telegram_proxy, timeout=TELEGRAM_TIMEOUT_S)
               if settings.telegram_proxy else AiohttpSession(timeout=TELEGRAM_TIMEOUT_S))
    return Bot(token=settings.bot_token, session=session)


async def setup_bot_commands(bot: Bot, attempts: int = 3) -> None:
    for attempt in range(1, attempts + 1):
        try:
            await bot.set_my_commands(COMMANDS)
            log.info("bot commands registered")
            return
        except TelegramNetworkError:
            if attempt == attempts:
                log.warning("set_my_commands failed, polling continues without the menu",
                            extra={"attempts": attempts})
                return
            await asyncio.sleep(5 * attempt)


def classify_media(file_name: str | None, mime_type: str | None, is_video: bool) -> tuple[str, str] | None:
    suffix = Path(file_name or "").suffix.lower()
    mime = (mime_type or "").lower()
    if is_video or suffix in VIDEO_SUFFIXES or mime.startswith("video/"):
        return "видео", suffix if suffix in VIDEO_SUFFIXES else ".mp4"
    if suffix in IMAGE_SUFFIXES or mime.startswith("image/"):
        return "фото", suffix if suffix in IMAGE_SUFFIXES else ".jpg"
    return None


def entry_line(entry: CollectionEntry, card: Card | None) -> str:
    name = (card.name_ru or card.name_en) if card else ""
    return card_title(name, f"{entry.set_code}:{entry.number}", entry.count)


def parse_callback(data: str) -> tuple[str, int, int] | None:
    kind, _, rest = data.partition(":")
    if not rest:
        return None
    if kind in ONE_ID_CALLBACKS:
        try:
            return kind, int(rest), 0
        except ValueError:
            return None
    if kind not in TWO_PART_CALLBACKS:
        return None
    raw_id, _, raw_delta = rest.partition(":")
    try:
        return kind, int(raw_id), int(raw_delta)
    except ValueError:
        return None


def _item_row(kind: str, item_id: int, index: int) -> list[InlineKeyboardButton]:
    mark = f" {index}"
    move = InlineKeyboardButton(text="⇄", callback_data=f"mv:{kind}:{item_id}")
    if kind == "want":
        return [InlineKeyboardButton(text=f"🗑{mark}", callback_data=f"wdel:{item_id}"), move]
    prefix = "s" if kind == "sale" else ""
    return [
        InlineKeyboardButton(text=f"➖{mark}", callback_data=f"{prefix}cnt:{item_id}:-1"),
        InlineKeyboardButton(text=f"➕{mark}", callback_data=f"{prefix}cnt:{item_id}:1"),
        InlineKeyboardButton(text=f"🗑{mark}", callback_data=f"{prefix}del:{item_id}"),
        move,
    ]


def _page_row(kind: str, page: int, pages: int) -> list[InlineKeyboardButton]:
    if pages <= 1:
        return []
    row: list[InlineKeyboardButton] = []
    if page > 0:
        row.append(InlineKeyboardButton(text="◀", callback_data=f"pg:{kind}:{page - 1}"))
    row.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        row.append(InlineKeyboardButton(text="▶", callback_data=f"pg:{kind}:{page + 1}"))
    return row


def nav_rows(active: str | None = None) -> list[list[InlineKeyboardButton]]:
    row = [InlineKeyboardButton(text=label, callback_data=f"view:{kind}")
           for kind, label in VIEW_KINDS.items() if kind != active]
    return [row, [InlineKeyboardButton(text="Матчи", callback_data="matches:show")]]


def _markup(rows: list[list[Button]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=button.text, callback_data=button.data) for button in row]
        for row in rows])


def _start_import(user_id: int, source: str, items: list[ImportItem]) -> ImportSession:
    token = format(next(_import_counter) % 1296, "02x")
    session = ImportSession(token=token, user_id=user_id, source=source, items=items)
    _imports[user_id] = session
    log.info("import started", extra={"user": user_id, "source": source,
                                      "items": len(session.items),
                                      "resolved": sum(1 for item in session.items if item.resolved)})
    return session


def _import_session(user_id: int, token: str) -> ImportSession | None:
    session = _imports.get(user_id)
    if session is None or session.token != token or not session.alive:
        return None
    return session


def _import_view(session: ImportSession) -> tuple[str, InlineKeyboardMarkup]:
    text = escape(import_text(session))
    return text, _markup(import_buttons(session))


def _page_bounds(total: int, page: int) -> tuple[int, int, int]:
    pages = max(1, (total + LIST_PAGE_SIZE - 1) // LIST_PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    return page, pages, page * LIST_PAGE_SIZE


def match_keyboard(group: MatchGroup) -> InlineKeyboardMarkup:
    if group.username:
        action = InlineKeyboardButton(
            text=f"Написать {seller_label(group)}",
            url=dm_link(group.username, dm_text(group)))
    else:
        action = InlineKeyboardButton(text="Запросить через бота",
                                      callback_data=f"relayask:{group.seller_id}")
    return InlineKeyboardMarkup(inline_keyboard=[
        [action],
        [InlineKeyboardButton(text=ignore_button_text(group),
                              callback_data=f"ignore:{group.seller_id}")],
    ])


def split_count(tokens: list[str]) -> tuple[list[str], int] | None:
    count = 1
    if len(tokens) >= 2 and tokens[-1].isdigit():
        count = int(tokens[-1])
        if count < 1:
            return None
        tokens = tokens[:-1]
    return tokens, count


def identity_from_tokens(tokens: list[str]) -> tuple[str, str] | None:
    if not tokens:
        return None
    identity = normalize_identity(tokens[0])
    if identity is None and len(tokens) == 2:
        identity = normalize_identity(" ".join(tokens))
    return identity


def display_name(user, fallback: str = "пользователь") -> str:
    return user.first_name or fallback


def _ensure_user_obj(user) -> int | None:
    if user is None or user.is_bot:
        return None
    ctx.db.ensure_user(user.id, user.username, user.first_name)
    ctx.db.mark_trade_user(user.id)
    return user.id


def _ensure_user(message: Message) -> int | None:
    return _ensure_user_obj(message.from_user)


def media_meta(obj: MediaObject) -> dict[str, object]:
    meta: dict[str, object] = {}
    for field in ("file_unique_id", "file_id", "duration", "width", "height", "length"):
        value = getattr(obj, field, None)
        if value:
            meta[field] = value
    return meta


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    user_id = _ensure_user(message)
    log.info("command /start", extra={"user": user_id})
    await message.answer(HELP_TEXT)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    log.info("command /help", extra={"user": _ensure_user(message)})
    await message.answer(HELP_TEXT)


@router.message(Command("add"))
async def cmd_add(message: Message, command: CommandObject) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    log.info("command /add", extra={"user": user_id, "args": command.args})
    tokens = [token for token in (command.args or "").split() if token]
    if not tokens:
        await message.answer(
            "Как добавить:\n/add TMT:67 — печать по сету и номеру\n"
            "/add Ninja Teen — по имени карты\n/add TMT:67 3 — три копии")
        return
    parsed = split_count(tokens)
    if parsed is None:
        await message.answer("Количество — целое число от 1.")
        return
    tokens, count = parsed
    identity = identity_from_tokens(tokens)
    if identity is None:
        identity = await _identity_by_name(" ".join(tokens))
        if identity is None:
            log.info("add failed: card not found", extra={"user": user_id,
                                                          "query": " ".join(tokens)})
            await message.answer(
                f"Не нашёл карту «{escape(' '.join(tokens))}» — попробуй формат SET:номер (TMT:67).",
                parse_mode="HTML")
            return
    entry = ctx.db.change_count(user_id, identity[0], identity[1], count)
    card = await _resolve_quiet(*identity)
    await message.answer(f"Добавил: {escape(entry_line(entry, card))}", parse_mode="HTML")


@router.message(Command("sub"))
async def cmd_sub(message: Message, command: CommandObject) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    log.info("command /sub", extra={"user": user_id, "args": command.args})
    tokens = [token for token in (command.args or "").split() if token]
    parsed = split_count(tokens)
    if parsed is None:
        await message.answer("Количество — целое число от 1.")
        return
    tokens, count = parsed
    identity = identity_from_tokens(tokens)
    if identity is None:
        await message.answer("Формат: /sub TMT:67 — убрать одну копию (или /sub TMT:67 2).")
        return
    if ctx.db.get_card(user_id, identity[0], identity[1]) is None:
        log.info("sub failed: not in collection", extra={
            "user": user_id, "identity": f"{identity[0]}:{identity[1]}"})
        await message.answer(f"{identity[0]}:{identity[1]} в коллекции нет.")
        return
    entry = ctx.db.change_count(user_id, identity[0], identity[1], -count)
    if entry is None:
        await message.answer(f"{identity[0]}:{identity[1]} — запись удалена (количество дошло до нуля).")
        return
    card = await _resolve_quiet(*identity)
    await message.answer(f"Убрал: {escape(entry_line(entry, card))}", parse_mode="HTML")


@router.message(Command("del"))
async def cmd_del(message: Message, command: CommandObject) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    log.info("command /del", extra={"user": user_id, "args": command.args})
    tokens = [token for token in (command.args or "").split() if token]
    identity = identity_from_tokens(tokens)
    if identity is None:
        await message.answer("Формат: /del TMT:67 — удалить запись целиком.")
        return
    if ctx.db.remove_card(user_id, identity[0], identity[1]):
        await message.answer(f"Удалил {identity[0]}:{identity[1]}.")
    else:
        await message.answer(f"{identity[0]}:{identity[1]} в коллекции нет.")


@router.message(Command("list"))
async def cmd_list(message: Message) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    log.info("command /list", extra={"user": user_id})
    text, keyboard = await _render_view(user_id, "collection")
    await message.answer(text, parse_mode="HTML", reply_markup=keyboard)


@router.message(Command("matches"))
async def cmd_matches(message: Message) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    log.info("command /matches", extra={"user": user_id})
    await _send_matches(message.answer, user_id)


@router.message(Command("sell"))
async def cmd_sell(message: Message, command: CommandObject) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    tokens = [token for token in (command.args or "").split() if token]
    parsed = split_count(tokens)
    if parsed is None:
        await message.answer("Количество — целое число от 1.")
        return
    tokens, count = parsed
    identity = identity_from_tokens(tokens)
    if identity is None:
        await message.answer("Формат: /sell TMT:67 — карта в списке «Продаю» "
                             "(или /sell TMT:67 3 — три копии).")
        return
    log.info("command /sell", extra={"user": user_id,
                                     "identity": f"{identity[0]}:{identity[1]}", "count": count})
    card = await _resolve_quiet(*identity)
    entry = ctx.db.add_sale(user_id, identity[0], identity[1],
                            name_norm=card.name_norm if card else "",
                            name_en=card.name_en if card else None,
                            name_ru=card.name_ru if card else None, count=count)
    await message.answer(f"В продаю: {escape(sale_label(entry))}", parse_mode="HTML")
    await _push_match_updates(ctx.db.matching_buyers([entry.id]))


@router.message(Command("want"))
async def cmd_want(message: Message, command: CommandObject, state: FSMContext) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    payload = (command.args or "").strip()
    if not payload:
        await state.set_state(WantFlow.waiting)
        await message.answer("Какую карту хочешь? Напиши название — можно часть, "
                             "в том числе по-русски.")
        return
    await _process_want(message, state, payload)


@router.message(WantFlow.waiting, F.text, ~F.text.startswith("/"))
async def on_want_query(message: Message, state: FSMContext) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    await _process_want(message, state, (message.text or "").strip())


@router.callback_query(F.data.startswith("wpick:"))
async def cb_want_pick(callback: CallbackQuery, state: FSMContext) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    payload = (callback.data or "").partition(":")[2]
    if user_id is None:
        await callback.answer()
        return
    if payload == "cancel":
        await state.clear()
        await callback.answer("Отменено")
        with contextlib.suppress(Exception):
            await callback.message.edit_text("Отменено. Ничего не добавлено.")
        return
    data = await state.get_data()
    candidates = data.get("candidates") or []
    if not payload.isdigit() or int(payload) >= len(candidates):
        await callback.answer("Подсказка устарела — повтори /want", show_alert=True)
        return
    name = candidates[int(payload)]
    await state.clear()
    await callback.answer()
    await _add_wish_message(callback.message, user_id, name, edit=True)


@router.message(ImportFlow.fixing, F.text, ~F.text.startswith("/"))
async def on_import_fix(message: Message, state: FSMContext) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    data = await state.get_data()
    await state.clear()
    session = _import_session(user_id, str(data.get("token", "")))
    index = int(data.get("index", 0))
    if session is None or session.item_at(index) is None:
        await message.answer("Сессия устарела — пришли карты ещё раз.")
        return
    payload = (message.text or "").strip()
    entry = (parse_card_list(payload) or [("", 0)])[0]
    item = await _import_item_for(entry[0], max(1, entry[1])) if entry[0] else None
    if item is None:
        log.info("import fix: not resolved", extra={"user": user_id, "query": payload[:60]})
        await message.answer(f"Не нашёл карту «{escape(payload)}» — попробуй другое написание "
                             "или формат SET:номер.")
        return
    if item.count == 1:
        item = item.with_count(session.item_at(index).count)
    session.replace(index, item)
    log.info("import fixed", extra={"user": user_id, "item": index, "card": item.title})
    body, keyboard = _import_view(session)
    await message.answer(body, parse_mode="HTML", reply_markup=keyboard)


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    ctx.db.clear_relay(user_id)
    await state.clear()
    log.info("command /cancel", extra={"user": user_id})
    await message.answer("Ок, ничего не делаю.")


def media_info(message: Message) -> tuple[str, str, int, MediaObject] | None:
    if message.photo:
        photo = message.photo[-1]
        return "фото", ".jpg", photo.file_size or 0, photo
    if message.video_note is not None:
        note = message.video_note
        return "видео-кружок", ".mp4", note.file_size or 0, note
    obj = message.video or message.animation or message.document
    if obj is None:
        return None
    desc = classify_media(obj.file_name, obj.mime_type, message.video is not None)
    if desc is None:
        return None
    return desc[0], desc[1], obj.file_size or 0, obj


@router.message(F.photo | F.video | F.video_note | F.animation | F.document)
async def on_media(message: Message, bot: Bot) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    info = media_info(message)
    if info is None:
        rejected = message.document or message.animation
        log.info("media rejected: unsupported type", extra={
            "user": user_id, "message_id": message.message_id,
            "content": message.content_type,
            "file_name": getattr(rejected, "file_name", None),
            "mime": getattr(rejected, "mime_type", None),
        })
        await message.answer("Принимаю фото, видео, кружки и файлы — PDF не читаю.")
        return
    label, suffix, size, downloadable = info
    log.info("media received", extra={
        "user": user_id, "message_id": message.message_id, "label": label,
        "size": size, **media_meta(downloadable),
    })
    limit = ctx.settings.media_max_mb * 1024 * 1024
    if size and size > limit:
        log.info("media rejected: too large", extra={"user": user_id, "size": size,
                                                     "limit": limit})
        await message.answer(
            f"{label.capitalize()} весит {size // (1024 * 1024)} МБ — Telegram не отдаст боту "
            f"больше {ctx.settings.media_max_mb} МБ. Пришли файл поменьше или короткий кусок.")
        return
    placeholder = await message.answer(
        "Сканирую видео — длинный ролик занимает пару минут…"
        if suffix in VIDEO_SUFFIXES else "Сканирую…")
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="collectbot-") as tmp:
            path = Path(tmp) / f"media{suffix}"
            await bot.download(downloadable, destination=str(path))
            log.info("media downloaded", extra={
                "user": user_id, "bytes": path.stat().st_size,
                "elapsed_s": round(time.monotonic() - started, 1)})
            report = await _run_scan(path, user_id)
    except Exception:
        log.exception("media scan failed", extra={"user": user_id, "label": label})
        await placeholder.edit_text("Не получилось прочитать файл — попробуй ещё раз или сними крупнее.")
        return
    await _apply_scan(placeholder, user_id, report)


@router.message()
async def on_unhandled(message: Message) -> None:
    user_id = _ensure_user(message)
    text = message.text or message.caption
    if (user_id is not None and text and message.chat.type == "private"
            and not text.startswith("/")):
        target = ctx.db.relay_target(user_id)
        if target is not None:
            await _relay_message(message, user_id, target)
            return
        if await _try_text_import(message, user_id, text):
            return
    log.info("unhandled message", extra={
        "user": user_id, "message_id": message.message_id,
        "content": message.content_type,
        "text": (message.text or message.caption or "")[:80],
    })
    if (message.text is not None or message.caption is not None
            or message.chat.type != "private"):
        return
    await message.answer("Понимаю команды (/help) и медиа: пришли фото или видео карт.")


async def _try_text_import(message: Message, user_id: int, text: str) -> bool:
    if len(text) > LIST_TEXT_LIMIT:
        return False
    items = await _items_from_text(user_id, text)
    if not items:
        return False
    session = _start_import(user_id, "списка", items)
    body, keyboard = _import_view(session)
    await message.answer(body, parse_mode="HTML", reply_markup=keyboard)
    return True


async def _item_identity(item: ImportItem) -> tuple[str, str] | None:
    if item.identity:
        return normalize_identity(item.identity)
    if item.name:
        return await _identity_by_name(item.name)
    return None


async def _item_card(item: ImportItem) -> Card | None:
    if item.identity:
        identity = normalize_identity(item.identity)
        if identity is not None:
            return await _resolve_quiet(*identity)
    if item.name:
        return await _card_by_name(item.name)
    return None


async def _apply_import(session: ImportSession, target: str) -> str:
    added = 0
    entries = 0
    skipped: list[str] = []
    sale_ids: list[int] = []
    wish_added = False
    for item in session.items:
        if target == "want":
            card = await _item_card(item)
            if card is None or not card.name_en:
                skipped.append(item.title)
                continue
            if ctx.db.add_wish(session.user_id, card):
                wish_added = True
                added += 1
                entries += 1
            else:
                skipped.append(f"{card.name_ru or card.name_en} (уже в вишлисте)")
            continue
        identity = await _item_identity(item)
        if identity is None or not item.resolved:
            skipped.append(item.title)
            continue
        code, number = identity
        if target == "collection":
            entry = ctx.db.change_count(session.user_id, code, number, item.count)
            if entry is None:
                skipped.append(item.title)
                continue
            added += item.count
            entries += 1
            continue
        card = await _resolve_quiet(code, number)
        sale = ctx.db.add_sale(session.user_id, code, number,
                               name_norm=card.name_norm if card else "",
                               name_en=card.name_en if card else None,
                               name_ru=card.name_ru if card else None, count=item.count)
        sale_ids.append(sale.id)
        added += item.count
        entries += 1
    _imports.pop(session.user_id, None)
    log.info("import applied", extra={"user": session.user_id, "target": target,
                                      "cards": added, "entries": entries,
                                      "skipped": len(skipped)})
    if sale_ids:
        await _push_match_updates(ctx.db.matching_buyers(sale_ids))
    if wish_added:
        await _push_match_updates([session.user_id])
    return result_text(target, added, entries, skipped)


@router.callback_query(F.data.startswith("imp:"))
async def cb_import(callback: CallbackQuery, state: FSMContext) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    parts = (callback.data or "").split(":")
    if user_id is None or len(parts) < 3:
        await callback.answer()
        return
    action, token = parts[1], parts[2]
    session = _import_session(user_id, token)
    if session is None:
        log.info("import callback: stale session", extra={"user": user_id, "action": action})
        await callback.answer("Сессия устарела — пришли карты ещё раз", show_alert=True)
        return
    log.info("callback import", extra={"user": user_id, "action": action,
                                       "items": len(session.items)})
    if action == "page":
        page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        session.page = max(0, min(page, session.pages - 1))
        text, keyboard = _import_view(session)
        await _edit_message(callback, text, keyboard)
        await callback.answer()
        return
    if action == "cancel":
        _imports.pop(user_id, None)
        await state.clear()
        await _edit_message(callback, "Отменено, ничего не добавил.", None)
        await callback.answer()
        return
    index = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
    item = session.item_at(index)
    if action in ("drop", "fix", "cand") and item is None:
        await callback.answer("Этой строки уже нет", show_alert=True)
        text, keyboard = _import_view(session)
        await _edit_message(callback, text, keyboard)
        return
    if action == "drop":
        dropped = session.drop(index)
        await state.clear()
        log.info("import drop", extra={"user": user_id, "item": dropped.title if dropped else None})
        text, keyboard = _import_view(session)
        await _edit_message(callback, text, keyboard)
        await callback.answer("Убрал строку" if dropped else "Строки уже нет")
        return
    if action == "fix":
        if item.candidates:
            rows = [[InlineKeyboardButton(text=name,
                                          callback_data=f"imp:cand:{token}:{index}:{position}")]
                    for position, name in enumerate(item.candidates)]
            rows.append([InlineKeyboardButton(text="Назад",
                                              callback_data=f"imp:page:{token}:{session.page}")])
            await callback.message.edit_text(
                f"№{index}: «{escape(item.query)}» — "
                f"{len(item.candidates)} {plural(len(item.candidates), 'совпадение', 'совпадения', 'совпадений')}, "
                "выбери нужное:", parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
            await callback.answer()
            return
        await state.set_state(ImportFlow.fixing)
        await state.update_data(token=token, index=index)
        await callback.answer()
        await callback.message.answer(
            f"№{index}: напиши название карты или печать SET:номер — можно по-русски, "
            "можно с количеством.")
        return
    if action == "cand":
        position = int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else -1
        if not 0 <= position < len(item.candidates):
            await callback.answer("Подсказка устарела", show_alert=True)
            return
        chosen = await _name_item(item.candidates[position], item.count,
                                  item.candidates[position], confidence=1.0)
        session.replace(index, chosen)
        log.info("import resolved by candidate", extra={"user": user_id, "item": index,
                                                        "card": chosen.name})
        await callback.answer(f"Выбрал: {chosen.name_ru or chosen.name}")
        text, keyboard = _import_view(session)
        await _edit_message(callback, text, keyboard)
        return
    if action == "add":
        target = parts[3] if len(parts) > 3 else ""
        if target not in IMPORT_TARGETS:
            await callback.answer()
            return
        text = await _apply_import(session, target)
        await state.clear()
        with contextlib.suppress(Exception):
            await callback.message.edit_text(
                escape(text), parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text=label, callback_data=f"view:{kind}")
                    for kind, label in IMPORT_TARGETS.items()]]))
        await callback.answer("Готово")
        return
    await callback.answer()


@router.callback_query(F.data.startswith("pg:"))
async def cb_page(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    parts = (callback.data or "").split(":")
    if user_id is None or len(parts) != 3 or parts[1] not in VIEW_KINDS:
        await callback.answer()
        return
    page = int(parts[2]) if parts[2].isdigit() else 0
    log.info("callback page", extra={"user": user_id, "kind": parts[1], "page": page})
    text, keyboard = await _render_view(user_id, parts[1], page)
    await _edit_message(callback, text, keyboard)
    await callback.answer()


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery) -> None:
    await callback.answer()


async def _item_label(user_id: int, kind: str, item_id: int) -> str | None:
    if kind == "collection":
        entry = ctx.db.entry_by_id(user_id, item_id)
        if entry is None:
            return None
        return entry_line(entry, ctx.db.cached_print(entry.set_code, entry.number))
    if kind == "sale":
        entry = ctx.db.sale_by_id(user_id, item_id)
        return sale_label(entry) if entry else None
    item = next((row for row in ctx.db.watchlist(user_id) if row.card_id == item_id), None)
    return (item.name_ru or item.name_en) if item else None


@router.callback_query(F.data.startswith("mv:"))
async def cb_move_menu(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    parts = (callback.data or "").split(":")
    if user_id is None or len(parts) != 3 or parts[1] not in VIEW_KINDS or not parts[2].isdigit():
        await callback.answer()
        return
    kind, item_id = parts[1], int(parts[2])
    label = await _item_label(user_id, kind, item_id)
    if label is None:
        await callback.answer("Записи уже нет", show_alert=True)
        return
    rows = [[InlineKeyboardButton(text=VIEW_KINDS[target],
                                  callback_data=f"mvt:{target}:{kind}:{item_id}")]
            for target in VIEW_KINDS if target != kind]
    rows.append([InlineKeyboardButton(text="Отмена", callback_data=f"view:{kind}")])
    await callback.message.edit_text(f"Куда перенести: {escape(label)}?", parse_mode="HTML",
                                     reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@router.callback_query(F.data.startswith("mvt:"))
async def cb_move_apply(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    parts = (callback.data or "").split(":")
    if (user_id is None or len(parts) != 4 or parts[1] not in VIEW_KINDS
            or parts[2] not in VIEW_KINDS or not parts[3].isdigit()):
        await callback.answer()
        return
    target, kind, item_id = parts[1], parts[2], int(parts[3])
    ok, message = await _move_item(user_id, kind, item_id, target)
    log.info("callback move", extra={"user": user_id, "from": kind, "to": target,
                                     "item": item_id, "ok": ok})
    await callback.answer(message, show_alert=not ok)
    text, keyboard = await _render_view(user_id, kind)
    await _edit_message(callback, text, keyboard)


async def _move_item(user_id: int, kind: str, item_id: int, target: str) -> tuple[bool, str]:
    if kind == target:
        return False, "Это тот же список"
    if kind == "collection":
        entry = ctx.db.entry_by_id(user_id, item_id)
        if entry is None:
            return False, "Записи уже нет"
        card = ctx.db.cached_print(entry.set_code, entry.number) or await _resolve_quiet(
            entry.set_code, entry.number)
        if target == "sale":
            sale = ctx.db.add_sale(user_id, entry.set_code, entry.number,
                                   name_norm=card.name_norm if card else "",
                                   name_en=card.name_en if card else None,
                                   name_ru=card.name_ru if card else None, count=entry.count)
            ctx.db.remove_by_id(user_id, entry.id)
            await _push_match_updates(ctx.db.matching_buyers([sale.id]))
            return True, f"В продаю: {sale_label(sale)}"
        if card is None:
            return False, "Не нашёл карту в Scryfall"
        added = ctx.db.add_wish(user_id, card)
        ctx.db.remove_by_id(user_id, entry.id)
        if added:
            await _push_match_updates([user_id])
        return True, f"В вишлист: {card.name_ru or card.name_en}"
    if kind == "sale":
        entry = ctx.db.sale_by_id(user_id, item_id)
        if entry is None:
            return False, "Записи уже нет"
        if target == "collection":
            updated = ctx.db.change_count(user_id, entry.set_code, entry.number, entry.count)
            ctx.db.remove_sale(user_id, entry.id)
            if updated is None:
                return False, "Не смог перенести"
            card = ctx.db.cached_print(updated.set_code, updated.number)
            return True, f"В коллекцию: {entry_line(updated, card)}"
        card = ctx.db.cached_print(entry.set_code, entry.number) or await _resolve_quiet(
            entry.set_code, entry.number)
        if card is None or not card.name_en:
            return False, "Не нашёл карту в Scryfall"
        added = ctx.db.add_wish(user_id, card)
        ctx.db.remove_sale(user_id, entry.id)
        if added:
            await _push_match_updates([user_id])
        return True, f"В вишлист: {card.name_ru or card.name_en}"
    item = next((row for row in ctx.db.watchlist(user_id) if row.card_id == item_id), None)
    if item is None:
        return False, "Карты уже нет в вишлисте"
    card = await _card_by_name(item.name_en)
    if card is None or not card.set_code or not card.collector_no:
        return False, "Не нашёл печать в Scryfall"
    code, number = card.set_code.upper(), normalize_number(card.collector_no)
    if target == "collection":
        updated = ctx.db.change_count(user_id, code, number, 1)
        if updated is None:
            return False, "Не смог перенести"
        result = f"В коллекцию: {entry_line(updated, card)}"
    else:
        sale = ctx.db.add_sale(user_id, code, number, name_norm=card.name_norm,
                               name_en=card.name_en, name_ru=card.name_ru, count=1)
        await _push_match_updates(ctx.db.matching_buyers([sale.id]))
        result = f"В продаю: {sale_label(sale)}"
    ctx.db.remove_from_watchlist(user_id, item.card_id)
    ctx.db.invalidate_lot_matches()
    return True, result


@router.callback_query(F.data.startswith("cnt:"))
async def cb_count(callback: CallbackQuery) -> None:
    parsed = parse_callback(callback.data or "")
    if parsed is None:
        log.info("callback cnt: unparsable", extra={"user": callback.from_user.id,
                                                    "data": callback.data})
        await callback.answer()
        return
    _, entry_id, delta = parsed
    entry = ctx.db.entry_by_id(callback.from_user.id, entry_id)
    if entry is None:
        log.info("callback cnt: stale entry", extra={"user": callback.from_user.id,
                                                     "entry": entry_id})
        await callback.answer("Запись уже удалена", show_alert=True)
        return
    log.info("callback cnt", extra={"user": callback.from_user.id, "entry": entry_id,
                                    "identity": f"{entry.set_code}:{entry.number}", "delta": delta})
    updated = ctx.db.change_count(callback.from_user.id, entry.set_code, entry.number, delta)
    if updated is None:
        await callback.answer(f"{entry.set_code}:{entry.number} — удалена (количество дошло до нуля).")
    else:
        card = ctx.db.cached_print(updated.set_code, updated.number)
        await callback.answer(entry_line(updated, card))
    text, keyboard = await _render_view(callback.from_user.id, "collection")
    await _edit_message(callback, text, keyboard)


@router.callback_query(F.data.startswith("del:"))
async def cb_delete(callback: CallbackQuery) -> None:
    parsed = parse_callback(callback.data or "")
    if parsed is None:
        log.info("callback del: unparsable", extra={"user": callback.from_user.id,
                                                    "data": callback.data})
        await callback.answer()
        return
    log.info("callback del", extra={"user": callback.from_user.id, "entry": parsed[1]})
    removed = ctx.db.remove_by_id(callback.from_user.id, parsed[1])
    await callback.answer("Удалил." if removed else "Запись уже удалена.", show_alert=not removed)
    text, keyboard = await _render_view(callback.from_user.id, "collection")
    await _edit_message(callback, text, keyboard)


@router.callback_query(F.data.startswith("view:"))
async def cb_view(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    kind = (callback.data or "").partition(":")[2]
    if user_id is None or kind not in VIEW_KINDS:
        await callback.answer()
        return
    log.info("callback view", extra={"user": user_id, "kind": kind})
    text, keyboard = await _render_view(user_id, kind, 0)
    await _edit_message(callback, text, keyboard)
    await callback.answer()


@router.callback_query(F.data == "matches:show")
async def cb_matches(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    if user_id is None:
        await callback.answer()
        return
    log.info("callback matches", extra={"user": user_id})
    await callback.answer()
    await _send_matches(callback.message.answer, user_id)


@router.callback_query(F.data.startswith("scnt:"))
async def cb_sale_count(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    parsed = parse_callback(callback.data or "")
    if user_id is None or parsed is None or parsed[0] != "scnt":
        await callback.answer()
        return
    _, entry_id, delta = parsed
    entry = ctx.db.sale_by_id(user_id, entry_id)
    if entry is None:
        await callback.answer("Запись уже удалена", show_alert=True)
        return
    updated = ctx.db.change_sale_count(user_id, entry.id, delta)
    log.info("callback sale count", extra={"user": user_id, "entry": entry.id, "delta": delta})
    if updated is None:
        await callback.answer("Запись удалена (количество дошло до нуля).")
    else:
        await callback.answer(sale_label(updated))
    text, keyboard = await _render_view(user_id, "sale")
    await _edit_message(callback, text, keyboard)


@router.callback_query(F.data.startswith("sdel:"))
async def cb_sale_delete(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    parsed = parse_callback(callback.data or "")
    if user_id is None or parsed is None or parsed[0] != "sdel":
        await callback.answer()
        return
    entry_id = parsed[1]
    removed = ctx.db.remove_sale(user_id, entry_id)
    log.info("callback sale delete", extra={"user": user_id, "entry": entry_id,
                                            "found": removed is not None})
    await callback.answer("Удалил." if removed else "Запись уже удалена.",
                          show_alert=removed is None)
    if removed is not None:
        text, keyboard = await _render_view(user_id, "sale")
        await _edit_message(callback, text, keyboard)


@router.callback_query(F.data.startswith("wdel:"))
async def cb_want_delete(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    parsed = parse_callback(callback.data or "")
    if user_id is None or parsed is None or parsed[0] != "wdel":
        await callback.answer()
        return
    card_id = parsed[1]
    removed = ctx.db.remove_from_watchlist(user_id, card_id)
    if removed:
        ctx.db.invalidate_lot_matches()
    log.info("callback want delete", extra={"user": user_id, "card_id": card_id,
                                            "found": removed})
    await callback.answer("Убрал из вишлиста." if removed else "Карты уже нет в вишлисте.",
                          show_alert=not removed)
    if removed:
        text, keyboard = await _render_view(user_id, "want")
        await _edit_message(callback, text, keyboard)


@router.callback_query(F.data.startswith("ignore:"))
async def cb_ignore(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    parsed = parse_callback(callback.data or "")
    if user_id is None or parsed is None or parsed[0] != "ignore":
        await callback.answer()
        return
    seller_id = parsed[1]
    ctx.db.ignore_seller(user_id, seller_id)
    log.info("callback ignore match", extra={"user": user_id, "seller": seller_id})
    await callback.answer("Скрыл матчи с этим трейдером")
    with contextlib.suppress(Exception):
        await callback.message.edit_reply_markup(reply_markup=None)


@router.callback_query(F.data == "unignore")
async def cb_unignore(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    if user_id is None:
        await callback.answer()
        return
    count = ctx.db.unignore_all(user_id)
    log.info("callback unignore matches", extra={"user": user_id, "count": count})
    await callback.answer(f"Вернул {count} {plural(count, 'трейдер', 'трейдера', 'трейдеров')}")
    with contextlib.suppress(Exception):
        await callback.message.edit_reply_markup(reply_markup=None)


@router.callback_query(F.data.startswith("relayask:"))
async def cb_relay_ask(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    parsed = parse_callback(callback.data or "")
    if user_id is None or parsed is None or parsed[0] != "relayask":
        await callback.answer()
        return
    seller_id = parsed[1]
    group = next((item for item in ctx.db.find_trade_matches(user_id)
                  if item.seller_id == seller_id and not item.ignored), None)
    if group is None:
        await callback.answer("Матч уже неактуален", show_alert=True)
        return
    ctx.db.record_contact(user_id, seller_id)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Ответить", callback_data=f"relayto:{user_id}")]])
    try:
        await ctx.bot.send_message(seller_id,
                                   escape(relay_text(display_name(callback.from_user, "покупатель"), group)),
                                   parse_mode="HTML", reply_markup=keyboard)
    except TelegramForbiddenError:
        log.info("relay request blocked by seller", extra={"buyer": user_id, "seller": seller_id})
        await callback.answer("Не смог доставить запрос: трейдер не писал боту.", show_alert=True)
        return
    except Exception:
        log.exception("relay request failed", extra={"buyer": user_id, "seller": seller_id})
        await callback.answer("Не смог доставить запрос — попробуй ещё раз позже.", show_alert=True)
        return
    log.info("relay request sent", extra={"buyer": user_id, "seller": seller_id,
                                          "cards": group.count})
    await callback.answer("Запрос отправлен через бота")


@router.callback_query(F.data.startswith("relayto:"))
async def cb_relay_to(callback: CallbackQuery) -> None:
    user_id = _ensure_user_obj(callback.from_user)
    parsed = parse_callback(callback.data or "")
    if user_id is None or parsed is None or parsed[0] != "relayto":
        await callback.answer()
        return
    target = parsed[1]
    if target == user_id or not ctx.db.contact_known(user_id, target):
        log.info("relay to rejected", extra={"user": user_id, "target": target})
        await callback.answer("Нельзя ответить этому пользователю.", show_alert=True)
        return
    ctx.db.set_relay(user_id, target)
    log.info("relay armed", extra={"user": user_id, "target": target})
    await callback.answer()
    await callback.message.answer("Напиши сообщение — перешлю его собеседнику. Отменить: /cancel.")


@router.errors()
async def on_error(event: ErrorEvent) -> None:
    log.error("update handling failed", exc_info=event.exception,
              extra={"update_id": event.update.update_id if event.update else None})


async def _run_scan(path: Path, user_id: int) -> dict:
    queued = time.monotonic()
    async with ctx.scan_lock:
        waited = time.monotonic() - queued
        if waited > 1.0:
            log.info("scan queued behind previous scan",
                     extra={"user": user_id, "waited_s": round(waited, 1)})
        return await asyncio.to_thread(scan_media, str(path), ctx.set_codes,
                                       ctx.settings.scan_stride,
                                       ctx.settings.phash_index_path)


async def _apply_scan(placeholder: Message, user_id: int, report: dict) -> None:
    cards = report_cards(report)
    prints = [card for card in cards if card.set_code and card.number]
    log.info("scan report", extra={
        "user": user_id, "cards": len(cards), "prints": len(prints),
        "unknown": len(cards) - len(prints),
        "identities": " ".join(f"{card.set_code}:{card.number}" for card in prints) or "-",
    })
    if not cards:
        await _edit_or_answer(placeholder, "Карт не нашёл — пришли снимок, где видна карточка "
                                           "целиком, или список названий строками.")
        return
    items = await _items_from_scan(user_id, cards)
    session = _start_import(user_id, "скана", items)
    text, keyboard = _import_view(session)
    await _edit_or_answer(placeholder, text, keyboard)


async def _edit_or_answer(message: Message, text: str,
                          keyboard: InlineKeyboardMarkup | None = None) -> None:
    try:
        await message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)
    except Exception:
        log.exception("import edit failed")
        with contextlib.suppress(Exception):
            await message.answer(text, parse_mode="HTML", reply_markup=keyboard)


async def _items_from_scan(user_id: int, cards) -> list[ImportItem]:
    prints = [(card.set_code, card.number) for card in cards if card.set_code and card.number]
    names: dict[tuple[str, str], Card] = {}
    if prints:
        try:
            names = await ctx.resolver.resolve_missing(prints)
        except Exception:
            log.exception("scan names resolve failed", extra={"user": user_id})
    merged: dict[str, ImportItem] = {}
    for card in cards:
        if card.set_code and card.number:
            identity = f"{card.set_code}:{card.number}"
            found = names.get((card.set_code, card.number))
            key = identity
            item = ImportItem(query=identity, identity=identity,
                              name=found.name_en if found else None,
                              name_ru=found.name_ru if found else None,
                              confidence=card.confidence,
                              note="" if found else "печати нет в Scryfall")
        elif card.name:
            key = f"name:{normalize(card.name)}"
            item = ImportItem(query=card.name, name=card.name, confidence=card.confidence,
                              note="по названию")
        else:
            key = ""
            item = ImportItem(query="", note="не разобрал печать")
        if not key:
            merged[f"unknown:{len(merged)}"] = item
            continue
        existing = merged.get(key)
        merged[key] = existing.with_count(existing.count + item.count) if existing else item
    return list(merged.values())


async def _items_from_text(user_id: int, text: str) -> list[ImportItem] | None:
    entries = parse_card_list(text)
    if not entries:
        return None
    items: list[ImportItem] = []
    for query, count in entries:
        item = await _import_item_for(query, count)
        if item is not None:
            items.append(item)
    attempted = len(entries)
    log.info("text import parsed", extra={"user": user_id, "entries": attempted,
                                          "resolved": len(items)})
    if not items:
        return None
    return items


async def _import_item_for(query: str, count: int) -> ImportItem | None:
    identity = normalize_identity(query)
    if identity is not None:
        code, number = identity
        card = await _resolve_quiet(code, number)
        return ImportItem(query=query, count=count, identity=f"{code}:{number}",
                          name=card.name_en if card else None,
                          name_ru=card.name_ru if card else None,
                          confidence=0.9 if card else 0.5,
                          note="" if card else "печати нет в Scryfall")
    candidates = await _want_candidates(query)
    exact = next((name for name in candidates if normalize(name) == normalize(query)), None)
    if exact is not None:
        return await _name_item(query, count, exact, confidence=0.9)
    if len(candidates) > 1:
        return ImportItem(query=query, count=count, candidates=tuple(candidates[:SUGGEST_LIMIT]),
                          note="несколько совпадений")
    if candidates:
        return await _name_item(query, count, candidates[0], confidence=0.5,
                                note="похоже на это")
    known = ctx.db.find_card(query.strip())
    if known is not None and known.name_en:
        return await _name_item(query, count, known.name_en, confidence=0.4,
                                note="из общего каталога")
    return None


async def _name_item(query: str, count: int, name: str, *, confidence: float,
                     note: str = "") -> ImportItem:
    card = await _card_by_name(name)
    if card is None:
        return ImportItem(query=query, count=count, name=name, confidence=confidence, note=note)
    identity = (f"{card.set_code.upper()}:{normalize_number(card.collector_no)}"
                if card.set_code and card.collector_no else None)
    return ImportItem(query=query, count=count, identity=identity, name=card.name_en,
                      name_ru=card.name_ru, confidence=confidence, note=note)


async def _resolve_quiet(set_code: str, number: str) -> Card | None:
    try:
        return await ctx.resolver.resolve(set_code, number)
    except Exception:
        log.exception("print resolve failed", extra={"set": set_code, "number": number})
        return None


async def _identity_by_name(query: str) -> tuple[str, str] | None:
    card = await _card_by_name(query)
    if card is None or not card.set_code or not card.collector_no:
        return None
    code, number = card.set_code.upper(), normalize_number(card.collector_no)
    log.info("identity resolved by name", extra={"query": query, "identity": f"{code}:{number}",
                                                 "name": card.name_en})
    return code, number


async def _card_by_name(query: str) -> Card | None:
    scryfall = ctx.resolver.scryfall
    if scryfall is None or len(query) < NAME_QUERY_MIN:
        return None
    try:
        card = await scryfall.named_exact(query) or await scryfall.named_fuzzy(query)
    except Exception:
        log.exception("name lookup failed", extra={"query": query})
        return None
    if card is None:
        return None
    if card.set_code and card.collector_no:
        ctx.db.cache_print(card.set_code.upper(), normalize_number(card.collector_no), card)
    if not card.name_ru:
        try:
            card = replace(card, name_ru=await scryfall.localized_name(card.name_en))
        except Exception:
            log.info("localized name lookup failed", extra={"card": card.name_en})
    return card


async def _want_candidates(query: str) -> list[str]:
    found = list(await ctx.catalog.suggest(query, SUGGEST_LIMIT))
    scryfall = ctx.resolver.scryfall
    if scryfall is not None and len(found) < SUGGEST_LIMIT:
        try:
            if CYRILLIC.search(query):
                for pattern in (f"{query}*", query):
                    try:
                        cards = await scryfall.search_multilingual(pattern, SUGGEST_LIMIT)
                    except Exception:
                        log.warning("scryfall multilingual search failed",
                                    extra={"pattern": pattern}, exc_info=True)
                        continue
                    for card in cards:
                        if card.name_en and card.name_en not in found:
                            found.append(card.name_en)
                            ctx.catalog.remember_card_name(card.name_en, card.name_ru)
                    if len(found) >= SUGGEST_LIMIT:
                        break
            elif ctx.catalog.count() > 0:
                found += [name for name in await scryfall.autocomplete(query)
                          if name not in found]
        except Exception:
            log.warning("scryfall suggestions failed", exc_info=True)
    found = list(dict.fromkeys(found))[:SUGGEST_LIMIT]
    if found:
        return found
    card = await _card_by_name(query)
    return [card.name_en] if card is not None and card.name_en else []


async def _process_want(message: Message, state: FSMContext, query: str) -> None:
    user_id = _ensure_user(message)
    if user_id is None:
        return
    identity = normalize_identity(query)
    if identity is not None:
        card = await _resolve_quiet(*identity)
        if card is None or not card.name_en:
            await state.clear()
            await message.answer(f"Не нашёл печать {identity[0]}:{identity[1]} — "
                                 "попробуй название карты.")
            return
        await state.clear()
        await _add_wish_message(message, user_id, card.name_en)
        return
    candidates = await _want_candidates(query)
    exact = next((name for name in candidates if normalize(name) == normalize(query)), None)
    if exact is not None:
        await state.clear()
        await _add_wish_message(message, user_id, exact)
        return
    if candidates:
        await state.set_state(WantFlow.waiting)
        await state.update_data(candidates=candidates)
        rows = [[InlineKeyboardButton(text=name, callback_data=f"wpick:{index}")]
                for index, name in enumerate(candidates)]
        rows.append([InlineKeyboardButton(text="Отмена", callback_data="wpick:cancel")])
        log.info("want ambiguous", extra={"user": user_id, "query": query,
                                          "candidates": len(candidates)})
        await message.answer(f"«{query}» — {len(candidates)} совпадений, выбери нужное:",
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        return
    known = ctx.db.find_card(query)
    if known is not None and known.name_en:
        await state.clear()
        await _add_wish_message(message, user_id, known.name_en)
        return
    await state.clear()
    await message.answer(f"Не нашёл карту «{escape(query)}» — попробуй другое написание "
                         "или формат SET:номер.", parse_mode="HTML")


async def _add_wish_message(message: Message, user_id: int, name: str,
                            edit: bool = False) -> None:
    card = await _card_by_name(name) or ctx.db.find_card(name)
    if card is None or not card.name_en:
        log.info("want add failed: card not resolved", extra={"user": user_id, "query": name})
        text = (f"Не нашёл карту «{escape(name)}» — введи английское имя "
                "или добавь её через бот аукционов.")
        if edit:
            with contextlib.suppress(Exception):
                await message.edit_text(text, parse_mode="HTML")
        else:
            await message.answer(text, parse_mode="HTML")
        return
    added = ctx.db.add_wish(user_id, card)
    if ctx.catalog is not None:
        ctx.catalog.remember_card_name(card.name_en, card.name_ru)
    log.info("want add", extra={"user": user_id, "card": card.name_en, "new": added})
    if not added:
        text = f"«{escape(card.name_en)}» уже в вишлисте."
    else:
        text = (f"В вишлист: {escape(card.name_ru or card.name_en)}\n"
                "Матчи — /matches.")
    if edit:
        with contextlib.suppress(Exception):
            await message.edit_text(text, parse_mode="HTML")
    else:
        await message.answer(text, parse_mode="HTML")
    if added:
        await _push_match_updates([user_id])


def _page_header(kind: str, cards: int, entries: int, page: int, pages: int) -> str:
    if kind == "want":
        head = f"{VIEW_KINDS['want']}: {cards} {plural(cards, 'карта', 'карты', 'карт')}"
    else:
        head = (f"{VIEW_KINDS[kind]}: {cards} {plural(cards, 'карта', 'карты', 'карт')}, "
                f"{entries} {plural(entries, 'запись', 'записи', 'записей')}")
    if pages > 1:
        head += f"\nСтраница {page + 1} из {pages}"
    return head


async def _render_view(user_id: int, kind: str,
                       page: int | None = None) -> tuple[str, InlineKeyboardMarkup]:
    if page is None:
        page = _view_pages.get((user_id, kind), 0)
    if kind == "collection":
        entries = ctx.db.list_cards(user_id)
        page, pages, start = _page_bounds(len(entries), page)
        chunk = entries[start:start + LIST_PAGE_SIZE]
        cards = sum(entry.count for entry in entries)
        lines = [f"{start + offset}. "
                 f"{entry_line(entry, ctx.db.cached_print(entry.set_code, entry.number))}"
                 for offset, entry in enumerate(chunk, start=1)]
        text = _page_header(kind, cards, len(entries), page, pages)
        if lines:
            text += "\n\n" + "\n".join(lines)
        else:
            text += "\n\nПусто. Пришли фото карт, список названий строками или /add TMT:67."
        rows = [_item_row(kind, entry.id, start + offset)
                for offset, entry in enumerate(chunk, start=1)]
    elif kind == "sale":
        entries = ctx.db.list_sale(user_id)
        missing = [(entry.set_code, entry.number) for entry in entries
                   if not entry.name_norm and entry.set_code and entry.number]
        if missing:
            try:
                names = await ctx.resolver.resolve_missing(missing)
            except Exception:
                log.exception("sale names resolve failed", extra={"user": user_id})
                names = {}
            if names and ctx.db.fill_sale_names(user_id, names):
                entries = ctx.db.list_sale(user_id)
        page, pages, start = _page_bounds(len(entries), page)
        chunk = entries[start:start + LIST_PAGE_SIZE]
        cards = sum(entry.count for entry in entries)
        lines = [f"{start + offset}. {sale_label(entry)}"
                 for offset, entry in enumerate(chunk, start=1)]
        text = _page_header(kind, cards, len(entries), page, pages)
        if lines:
            text += "\n\n" + "\n".join(lines)
        else:
            text += "\n\nПусто. " + SALE_NOTE
        rows = [_item_row(kind, entry.id, start + offset)
                for offset, entry in enumerate(chunk, start=1)]
    elif kind == "want":
        items = ctx.db.watchlist(user_id)
        page, pages, start = _page_bounds(len(items), page)
        chunk = items[start:start + LIST_PAGE_SIZE]
        lines = [f"{start + offset}. {item.name_ru or item.name_en}"
                 for offset, item in enumerate(chunk, start=1)]
        text = _page_header(kind, len(items), len(items), page, pages)
        if lines:
            text += "\n\n" + "\n".join(lines)
        else:
            text += "\n\nПусто. " + WANT_NOTE
        rows = [_item_row(kind, item.card_id, start + offset)
                for offset, item in enumerate(chunk, start=1)]
    else:
        raise ValueError(f"unknown view {kind!r}")
    _view_pages[(user_id, kind)] = page
    nav = _page_row(kind, page, pages)
    if nav:
        rows.append(nav)
    rows.extend(nav_rows(kind))
    return escape(text), InlineKeyboardMarkup(inline_keyboard=rows)


async def _edit_message(callback: CallbackQuery, text: str,
                        keyboard: InlineKeyboardMarkup | None) -> None:
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)
    except TelegramBadRequest as error:
        if "message is not modified" not in str(error):
            log.info("view edit failed", extra={"error": str(error)[:120]})
    except Exception:
        log.exception("view edit failed", extra={"user": callback.from_user.id})


async def _send_matches(send, user_id: int) -> None:
    groups = ctx.db.find_trade_matches(user_id)
    visible = [group for group in groups if not group.ignored]
    hidden = [group for group in groups if group.ignored]
    log.info("matches view", extra={"user": user_id, "visible": len(visible),
                                    "hidden": len(hidden)})
    if not visible:
        await send("Матчей пока нет: никто в боте не продаёт карты из твоего вишлиста.\n"
                   "Добавь хотелки — /want Lightning Bolt.", parse_mode="HTML")
    else:
        await send(f"Матчи: {len(visible)} "
                   f"{plural(len(visible), 'трейдер', 'трейдера', 'трейдеров')}", parse_mode="HTML")
        for group in visible[:MATCH_MESSAGES_LIMIT]:
            await send(escape(match_text(group)), parse_mode="HTML",
                       reply_markup=match_keyboard(group))
        if len(visible) > MATCH_MESSAGES_LIMIT:
            await send(f"…и ещё {len(visible) - MATCH_MESSAGES_LIMIT} — "
                       "неинтересные скрывай кнопкой «Не интересно».", parse_mode="HTML")
    if hidden:
        await send(f"Скрыто матчей: {len(hidden)}", parse_mode="HTML",
                   reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                       InlineKeyboardButton(text="Вернуть скрытые", callback_data="unignore")]]))


async def _push_match_updates(buyer_ids: list[int]) -> None:
    if ctx.bot is None:
        log.warning("match push skipped: bot is not initialised")
        return
    for buyer_id in dict.fromkeys(buyer_ids):
        for group in ctx.db.match_updates(buyer_id):
            try:
                await ctx.bot.send_message(buyer_id, escape(match_text(group)), parse_mode="HTML",
                                           reply_markup=match_keyboard(group))
            except Exception:
                log.exception("match push failed", extra={"buyer": buyer_id,
                                                          "seller": group.seller_id})
                continue
            ctx.db.record_match_push(buyer_id, group.seller_id, group.signature)
            log.info("match pushed", extra={"buyer": buyer_id, "seller": group.seller_id,
                                            "cards": group.count})


async def _scan_matches() -> None:
    buyers = ctx.db.trade_user_ids()
    if not buyers:
        return
    log.debug("match scan", extra={"buyers": len(buyers)})
    await _push_match_updates(buyers)


async def match_scan_loop() -> None:
    while True:
        await asyncio.sleep(MATCH_SCAN_INTERVAL_S)
        try:
            await _scan_matches()
        except Exception:
            log.exception("match scan failed")


async def _relay_message(message: Message, user_id: int, target: int) -> None:
    text = message.text or message.caption or ""
    if len(text) > RELAY_TEXT_LIMIT:
        await message.answer(f"Слишком длинное сообщение — до {RELAY_TEXT_LIMIT} символов.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Ответить", callback_data=f"relayto:{user_id}")]])
    try:
        await ctx.bot.send_message(target,
                                   f"Сообщение от {display_name(message.from_user, 'собеседник')}:\n\n{text}",
                                   reply_markup=keyboard)
    except Exception:
        log.exception("relay forward failed", extra={"user": user_id, "target": target})
        await message.answer("Не смог переслать сообщение — попробуй ещё раз позже.")
        return
    ctx.db.clear_relay(user_id)
    log.info("relay forwarded", extra={"user": user_id, "target": target, "chars": len(text)})
    await message.answer("Переслал.")
