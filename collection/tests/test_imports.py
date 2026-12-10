from __future__ import annotations

import time
import unittest

from collectbot.imports import (ImportItem, ImportSession, import_buttons, import_text,
                                parse_card_list, result_text, summary_text)


class ParseCardListTest(unittest.TestCase):
    def test_one_per_line(self):
        self.assertEqual(parse_card_list("Lightning Bolt\nCounterspell"),
                         [("Lightning Bolt", 1), ("Counterspell", 1)])

    def test_numbered_and_bulleted_lines(self):
        text = "1. Lightning Bolt\n- Counterspell\n• Dark Ritual\n2) Brainstorm"
        self.assertEqual(parse_card_list(text),
                         [("Lightning Bolt", 1), ("Counterspell", 1),
                          ("Dark Ritual", 1), ("Brainstorm", 1)])

    def test_counts(self):
        self.assertEqual(parse_card_list("2x Lightning Bolt"), [("Lightning Bolt", 2)])
        self.assertEqual(parse_card_list("Lightning Bolt x3"), [("Lightning Bolt", 3)])
        self.assertEqual(parse_card_list("Lightning Bolt 2"), [("Lightning Bolt", 2)])
        self.assertEqual(parse_card_list("TMT:67 4"), [("TMT:67", 4)])

    def test_semicolons_and_prints(self):
        self.assertEqual(parse_card_list("TMT:67; WAR:149"), [("TMT:67", 1), ("WAR:149", 1)])

    def test_blank_input(self):
        self.assertEqual(parse_card_list("  \n\n "), [])

    def test_zero_count_becomes_one(self):
        self.assertEqual(parse_card_list("0x Lightning Bolt"), [("Lightning Bolt", 1)])


def item(index: int, **kwargs) -> ImportItem:
    defaults = {"query": f"query{index}"}
    defaults.update(kwargs)
    return ImportItem(**defaults)


class SessionTest(unittest.TestCase):
    def test_pages_split(self):
        session = ImportSession(token="01", user_id=7, source="скана",
                                items=[item(index) for index in range(20)])
        self.assertEqual(session.pages, 3)
        self.assertEqual(session.page_items[0][0], 1)
        session.page = 2
        self.assertEqual(session.page_items[0][0], 17)
        self.assertEqual(len(session.page_items), 4)

    def test_total_cards_and_drop(self):
        session = ImportSession(token="01", user_id=7, source="скана",
                                items=[item(1, count=2), item(2)])
        self.assertEqual(session.total_cards(), 3)
        self.assertEqual(session.drop(1).query, "query1")
        self.assertEqual(session.total_cards(), 1)
        self.assertIsNone(session.drop(9))

    def test_alive_window(self):
        session = ImportSession(token="01", user_id=7, source="скана", items=[])
        self.assertTrue(session.alive)
        session.created_at = time.time() - 7 * 3600
        self.assertFalse(session.alive)

    def test_items_are_capped(self):
        session = ImportSession(token="01", user_id=7, source="скана",
                                items=[item(index) for index in range(100)])
        self.assertEqual(len(session.items), 60)


class RenderTest(unittest.TestCase):
    def session(self, *items: ImportItem) -> ImportSession:
        return ImportSession(token="0f", user_id=7, source="скана", items=list(items))

    def test_summary_counts_fixes(self):
        session = self.session(item(1, identity="TMT:67", name="Ninja Teen"),
                               item(2, note="не разобрал печать"))
        text = summary_text(session)
        self.assertIn("Разобрал 2 строки", text)
        self.assertIn("Уточнить: 1", text)

    def test_page_items_are_numbered(self):
        session = self.session(item(1, identity="TMT:67", name="Ninja Teen", count=2),
                               item(2, name="Counterspell"))
        text = import_text(session)
        self.assertIn("1. Ninja Teen (TMT:67) ×2", text)
        self.assertIn("2. Counterspell", text)
        self.assertIn("Куда добавить:", text)

    def test_buttons_offer_fix_for_unresolved(self):
        session = self.session(item(1, identity="TMT:67", name="Ninja Teen"),
                               item(2, note="не разобрал печать"))
        rows = import_buttons(session)
        self.assertEqual([button.data for button in rows[0]], ["imp:drop:0f:1"])
        self.assertEqual([button.data for button in rows[1]], ["imp:fix:0f:2", "imp:drop:0f:2"])
        targets = [button.data for button in rows[2]]
        self.assertEqual(targets, ["imp:add:0f:collection", "imp:add:0f:sale", "imp:add:0f:want"])

    def test_empty_session_only_offers_cancel(self):
        rows = import_buttons(self.session())
        self.assertEqual([button.data for button in rows[0]], ["imp:cancel:0f"])

    def test_pagination_buttons(self):
        session = self.session(*[item(index, identity="TMT:67") for index in range(10)])
        self.assertIn("imp:page:0f:1", [button.data for row in import_buttons(session)
                                        for button in row])
        session.page = 1
        self.assertIn("imp:page:0f:0", [button.data for row in import_buttons(session)
                                        for button in row])

    def test_result_text(self):
        text = result_text("collection", 3, 2, ["TMT:99"])
        self.assertIn("Добавил в 📦 Коллекция: 3 карты, 2 записи.", text)
        self.assertIn("Не добавил: TMT:99", text)

    def test_result_text_without_skips(self):
        self.assertEqual(result_text("want", 1, 1, []), "Добавил в ⭐ Хочу: 1 карта, 1 запись.")
