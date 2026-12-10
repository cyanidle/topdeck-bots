from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timezone

from aiogram.types import Animation, Chat, Document, Message, PhotoSize, Video, VideoNote

from topbot.catalog import CardCatalog
from topbot.models import Card

from collectbot import bot as trade_bot
from collectbot.bot import (_item_row, _markup, _page_bounds, classify_media, entry_line,
                            media_info, media_meta, parse_callback)
from collectbot.config import Settings
from collectbot.db import CollectDatabase
from collectbot.models import CollectionEntry
from collectbot.resolver import PrintResolver


class FakeScryfall:
    def __init__(self, cards: list[Card]):
        self.cards = cards

    async def search_multilingual(self, pattern: str, limit: int) -> list[Card]:
        return self.cards[:limit]

    async def autocomplete(self, query: str) -> list[str]:
        return []

    async def named_exact(self, query: str) -> Card | None:
        return None

    async def named_fuzzy(self, query: str) -> Card | None:
        return None

    async def localized_name(self, name: str) -> str | None:
        return None


class WantCandidatesTest(unittest.TestCase):
    def setUp(self):
        self.db = CollectDatabase(":memory:")
        self.db.ensure_user(7, "buyer", "Buyer")
        self.scryfall = FakeScryfall([Card(name_en="Lightning Bolt", name_ru="Молния")])
        trade_bot.init_context(Settings(), self.db, PrintResolver(self.db, self.scryfall),
                               [], None, CardCatalog(self.db, None))

    def tearDown(self):
        self.db.close()

    def test_cyrillic_query_resolves_through_scryfall(self):
        names = asyncio.run(trade_bot._want_candidates("Молния"))
        self.assertEqual(names, ["Lightning Bolt"])

    def test_missing_card_yields_no_candidates(self):
        self.scryfall.cards = []
        self.assertEqual(asyncio.run(trade_bot._want_candidates("Молния")), [])


def message_with(**kwargs) -> Message:
    return Message(message_id=1, date=datetime(2026, 11, 22, tzinfo=timezone.utc),
                   chat=Chat(id=1, type="private"), **kwargs)


class MediaInfoTest(unittest.TestCase):
    def test_photo(self):
        photo = PhotoSize(file_id="f1", file_unique_id="u1", width=1280, height=720,
                          file_size=123456)
        info = media_info(message_with(photo=[photo]))
        self.assertEqual(info[:3], ("фото", ".jpg", 123456))
        self.assertIs(info[3], photo)

    def test_video_note(self):
        note = VideoNote(file_id="f2", file_unique_id="u2", length=384, duration=15,
                         file_size=2 * 1024 * 1024)
        info = media_info(message_with(video_note=note))
        self.assertEqual(info[:3], ("видео-кружок", ".mp4", 2 * 1024 * 1024))
        self.assertIs(info[3], note)

    def test_document_image(self):
        doc = Document(file_id="f3", file_unique_id="u3", file_name="card.jpg",
                       mime_type="image/jpeg", file_size=999)
        info = media_info(message_with(document=doc))
        self.assertEqual(info[:3], ("фото", ".jpg", 999))

    def test_unsupported_document(self):
        doc = Document(file_id="f4", file_unique_id="u4", file_name="doc.pdf",
                       mime_type="application/pdf")
        self.assertIsNone(media_info(message_with(document=doc)))

    def test_animation(self):
        anim = Animation(file_id="f5", file_unique_id="u5", width=320, height=240, duration=3,
                         mime_type="video/mp4", file_size=777)
        info = media_info(message_with(animation=anim))
        self.assertEqual(info[:3], ("видео", ".mp4", 777))
        self.assertIs(info[3], anim)


class MediaMetaTest(unittest.TestCase):
    def test_video_fields(self):
        video = Video(file_id="f6", file_unique_id="u6", width=640, height=480, duration=9,
                      file_size=1024)
        self.assertEqual(media_meta(video), {"file_id": "f6", "file_unique_id": "u6",
                                             "duration": 9, "width": 640, "height": 480})

    def test_document_ids_only(self):
        doc = Document(file_id="f7", file_unique_id="u7", file_name="clip.mp4",
                       mime_type="video/mp4")
        self.assertEqual(media_meta(doc), {"file_id": "f7", "file_unique_id": "u7"})


def entry(entry_id: int, set_code: str, number: str, count: int) -> CollectionEntry:
    return CollectionEntry(id=entry_id, user_id=7, set_code=set_code, number=number,
                           count=count, created_at=0, updated_at=0)


class ClassifyMediaTest(unittest.TestCase):
    def test_no_hints_is_rejected(self):
        self.assertEqual(classify_media(None, None, is_video=False), None)

    def test_image_files(self):
        self.assertEqual(classify_media("cards.jpg", None, False), ("фото", ".jpg"))
        self.assertEqual(classify_media("cards.PNG", None, False), ("фото", ".png"))
        self.assertEqual(classify_media(None, "image/jpeg", False), ("фото", ".jpg"))
        self.assertEqual(classify_media("card", "image/webp", False), ("фото", ".jpg"))

    def test_video_files(self):
        self.assertEqual(classify_media("clip.mp4", None, False), ("видео", ".mp4"))
        self.assertEqual(classify_media("VID.MOV", None, False), ("видео", ".mov"))
        self.assertEqual(classify_media(None, "video/mp4", True), ("видео", ".mp4"))
        self.assertEqual(classify_media("clip.bin", "video/x-matroska", False), ("видео", ".mp4"))

    def test_unsupported(self):
        self.assertIsNone(classify_media("doc.pdf", "application/pdf", False))
        self.assertIsNone(classify_media(None, "text/plain", False))


class EntryLineTest(unittest.TestCase):
    def test_with_ru_name(self):
        card = Card(name_en="Ninja Teen", name_ru="Ниндзя-подросток", set_code="TMT", collector_no="67")
        self.assertEqual(entry_line(entry(1, "TMT", "67", 2), card),
                         "Ниндзя-подросток (TMT:67) ×2")

    def test_without_card(self):
        self.assertEqual(entry_line(entry(1, "TMT", "67", 1), None), "TMT:67 ×1")


class PageHeaderTest(unittest.TestCase):
    def test_collection_header(self):
        from collectbot.bot import _page_header
        self.assertEqual(_page_header("collection", 4, 3, 0, 1),
                         "📦 Коллекция: 4 карты, 3 записи")

    def test_wishlist_header_counts_cards(self):
        from collectbot.bot import _page_header
        self.assertEqual(_page_header("want", 1, 1, 0, 1), "⭐ Хочу: 1 карта")

    def test_paged_header(self):
        from collectbot.bot import _page_header
        self.assertIn("Страница 2 из 3", _page_header("sale", 10, 5, 1, 3))


class ParseCallbackTest(unittest.TestCase):
    def test_count(self):
        self.assertEqual(parse_callback("cnt:12:-1"), ("cnt", 12, -1))
        self.assertEqual(parse_callback("cnt:3:1"), ("cnt", 3, 1))
        self.assertEqual(parse_callback("scnt:12:-1"), ("scnt", 12, -1))

    def test_delete(self):
        self.assertEqual(parse_callback("del:12"), ("del", 12, 0))
        self.assertEqual(parse_callback("sdel:12"), ("sdel", 12, 0))
        self.assertEqual(parse_callback("wdel:3"), ("wdel", 3, 0))
        self.assertEqual(parse_callback("ignore:10"), ("ignore", 10, 0))
        self.assertEqual(parse_callback("relayask:10"), ("relayask", 10, 0))
        self.assertEqual(parse_callback("relayto:20"), ("relayto", 20, 0))

    def test_garbage(self):
        self.assertIsNone(parse_callback("cnt:"))
        self.assertIsNone(parse_callback("cnt:x:1"))
        self.assertIsNone(parse_callback("del:y"))
        self.assertIsNone(parse_callback("other:1"))
        self.assertIsNone(parse_callback("wdel:x"))
        self.assertIsNone(parse_callback(""))


class ItemRowTest(unittest.TestCase):
    def test_collection_row_has_count_delete_and_move(self):
        row = _item_row("collection", 5, 3)
        self.assertEqual([button.text for button in row], ["➖ 3", "➕ 3", "🗑 3", "⇄"])
        self.assertEqual([button.callback_data for button in row],
                         ["cnt:5:-1", "cnt:5:1", "del:5", "mv:collection:5"])

    def test_sale_row_uses_sale_callbacks(self):
        row = _item_row("sale", 9, 1)
        self.assertEqual([button.callback_data for button in row],
                         ["scnt:9:-1", "scnt:9:1", "sdel:9", "mv:sale:9"])

    def test_wishlist_row_has_no_count(self):
        row = _item_row("want", 4, 2)
        self.assertEqual([button.callback_data for button in row], ["wdel:4", "mv:want:4"])


class PageBoundsTest(unittest.TestCase):
    def test_single_page(self):
        self.assertEqual(_page_bounds(3, 0), (0, 1, 0))

    def test_clamps_to_last_page(self):
        page, pages, start = _page_bounds(20, 99)
        self.assertEqual((page, pages, start), (2, 3, 16))

    def test_empty_list(self):
        self.assertEqual(_page_bounds(0, 5), (0, 1, 0))


class MarkupTest(unittest.TestCase):
    def test_buttons_become_keyboard(self):
        from collectbot.imports import Button
        keyboard = _markup([[Button("Уточнить 1", "imp:fix:02:1")]])
        self.assertEqual(keyboard.inline_keyboard[0][0].callback_data, "imp:fix:02:1")
