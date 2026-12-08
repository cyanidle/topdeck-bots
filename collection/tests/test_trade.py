from __future__ import annotations

import unittest

from topbot.matching import normalize
from topbot.models import Card, WatchlistItem

from collectbot.db import CollectDatabase
from collectbot.matches import (dm_link, dm_text, ignore_button_text, match_text,
                                render_sale_list, render_wishlist, sale_label)
from collectbot.models import MatchGroup, MatchedCard, SaleCard


def sale(entry_id: int, code: str, number: str, name: str, count: int = 1) -> SaleCard:
    return SaleCard(id=entry_id, user_id=7, set_code=code, number=number,
                    name_norm=normalize(name), name_en=name, name_ru=None, count=count,
                    created_at=0, updated_at=0)


class SaleCrudTest(unittest.TestCase):
    def setUp(self):
        self.db = CollectDatabase(":memory:")
        self.db.ensure_user(7, "seller", "Seller")
        self.db.ensure_user(8, "other", "Other")

    def tearDown(self):
        self.db.close()

    def test_add_accumulates_per_print(self):
        self.assertEqual(self.db.add_sale(7, "TMT", "67", name_norm="ninja teen").count, 1)
        self.assertEqual(self.db.add_sale(7, "TMT", "67", count=2).count, 3)
        self.assertEqual(self.db.sale_total(7), 3)

    def test_zero_removes(self):
        entry = self.db.add_sale(7, "TMT", "67", count=2)
        self.assertIsNone(self.db.change_sale_count(7, entry.id, -2))
        self.assertEqual(self.db.list_sale(7), [])

    def test_delete_scoped_to_user(self):
        entry = self.db.add_sale(7, "TMT", "67")
        self.assertIsNone(self.db.sale_by_id(8, entry.id))
        self.assertIsNotNone(self.db.remove_sale(7, entry.id))
        self.assertIsNone(self.db.sale_by_id(7, entry.id))

    def test_list_orders_by_set_and_number(self):
        self.db.add_sale(7, "WAR", "149")
        self.db.add_sale(7, "DDS", "205")
        self.db.add_sale(7, "DDS", "51")
        self.assertEqual([entry.identity for entry in self.db.list_sale(7)],
                         ["DDS:51", "DDS:205", "WAR:149"])

    def test_fill_names(self):
        self.db.add_sale(7, "TMT", "67")
        self.db.fill_sale_names(7, {("TMT", "67"): Card(name_en="Ninja Teen")})
        self.assertEqual(self.db.sale_by_key(7, "TMT", "67").name_norm, "ninja teen")


class MatchTest(unittest.TestCase):
    def setUp(self):
        self.db = CollectDatabase(":memory:")
        self.db.ensure_user(10, "seller", "Seller")
        self.db.ensure_user(20, "buyer", "Buyer")
        self.db.add_sale(10, "2ED", "161", name_norm=normalize("Lightning Bolt"),
                         name_en="Lightning Bolt", count=2)
        self.db.add_wish(20, Card(name_en="Lightning Bolt"))

    def tearDown(self):
        self.db.close()

    def test_match_by_card_name(self):
        groups = self.db.find_trade_matches(20)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].seller_id, 10)
        self.assertEqual(groups[0].cards[0].identity, "2ED:161")
        self.assertEqual(groups[0].cards[0].count, 2)

    def test_own_sale_does_not_match_own_wishlist(self):
        self.db.add_sale(20, "2ED", "161", name_norm=normalize("Lightning Bolt"))
        groups = self.db.find_trade_matches(20)
        self.assertEqual([group.seller_id for group in groups], [10])

    def test_matching_buyers_require_trade_user(self):
        sale_id = self.db.sale_by_key(10, "2ED", "161").id
        self.assertEqual(self.db.matching_buyers([sale_id]), [])
        self.db.mark_trade_user(20)
        self.assertEqual(self.db.matching_buyers([sale_id]), [20])

    def test_push_only_for_new_cards(self):
        group = self.db.match_updates(20)[0]
        self.assertEqual(group.count, 1)
        self.db.record_match_push(20, 10, group.signature)
        self.assertEqual(self.db.match_updates(20), [])
        first = self.db.sale_by_key(10, "2ED", "161")
        self.db.remove_sale(10, first.id)
        self.assertEqual(self.db.match_updates(20), [])
        self.db.add_sale(10, "M10", "146", name_norm=normalize("Lightning Bolt"),
                         name_en="Lightning Bolt")
        self.assertEqual(self.db.match_updates(20)[0].count, 1)

    def test_ignore_hides_updates(self):
        self.db.ignore_seller(20, 10)
        self.assertEqual(self.db.match_updates(20), [])
        self.assertTrue(self.db.find_trade_matches(20)[0].ignored)
        self.assertEqual(self.db.unignore_all(20), 1)
        self.assertFalse(self.db.find_trade_matches(20)[0].ignored)

    def test_relay_roundtrip(self):
        self.db.record_contact(20, 10)
        self.assertTrue(self.db.contact_known(10, 20))
        self.db.set_relay(20, 10)
        self.assertEqual(self.db.relay_target(20), 10)
        self.db.clear_relay(20)
        self.assertIsNone(self.db.relay_target(20))

    def test_relay_expires(self):
        self.db.set_relay(20, 10)
        self.assertIsNone(self.db.relay_target(20, now=10**12))


class RenderTest(unittest.TestCase):
    def test_sale_label(self):
        self.assertEqual(sale_label(sale(1, "TMT", "67", "Ninja Teen", 2)),
                         "Ninja Teen (TMT:67) ×2")

    def test_render_sale_list(self):
        text = render_sale_list([sale(1, "WAR", "149", "Bolas", 2),
                                 sale(2, "DDS", "51", "Ninja Teen")])
        self.assertIn("🏷 Продаю: 3 карты, 2 записи", text)
        self.assertIn("DDS", text)
        self.assertIn("Ninja Teen (DDS:51) ×1", text)
        self.assertLess(text.index("DDS"), text.index("WAR"))

    def test_render_wishlist(self):
        items = [WatchlistItem(id=1, card_id=3, name_en="Lightning Bolt",
                               name_ru="Молния", image_url=None)]
        self.assertIn("⭐ Хочу: 1 карта", render_wishlist(items))
        self.assertIn("Молния", render_wishlist(items))

    def test_match_text(self):
        cards = (MatchedCard(sale_id=1, set_code="2ED", number="161",
                             name_en="Lightning Bolt", name_ru=None, count=2),)
        group = MatchGroup(seller_id=10, username="trader", first_name="T",
                           cards=cards, signature="x", ignored=False)
        text = match_text(group)
        self.assertIn("@trader — 1 карта из твоего вишлиста", text)
        self.assertIn("Lightning Bolt (2ED:161) ×2", text)
        self.assertEqual(ignore_button_text(group), "🙈 Не интересно (1)")
        self.assertIn("Lightning Bolt", dm_text(group))

    def test_dm_link_encodes_text(self):
        link = dm_link("@trader", "Привет, есть Lightning Bolt?")
        self.assertTrue(link.startswith("https://t.me/trader?text="))
        self.assertNotIn(" ", link)
        self.assertNotIn("?", link.partition("?text=")[2])
