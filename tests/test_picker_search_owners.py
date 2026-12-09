"""Tests for the Game Picker filter, grouped BGG search results and 'Owned by' labels. No network."""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bgg  # noqa: E402
import db  # noqa: E402
from tests.test_backup import DbCase, _game  # noqa: E402


class ExpansionOrPromoTests(DbCase):
    def test_flags_and_names(self):
        self.assertFalse(db.is_expansion_or_promo("Wingspan"))
        self.assertFalse(db.is_expansion_or_promo("Promontory"))          # not the word "promo"
        self.assertTrue(db.is_expansion_or_promo("Wingspan: Oceania Expansion"))
        self.assertTrue(db.is_expansion_or_promo("Wingspan: Promo Pack"))
        self.assertTrue(db.is_expansion_or_promo("Gloomhaven: Promotional Card"))
        self.assertTrue(db.is_expansion_or_promo("Cat Tower", is_expansion=1))


class GroupedSearchTests(DbCase):
    def _search(self, query, *items):
        xml = "<items>" + "".join(items) + "</items>"
        real = bgg._fetch_xml
        bgg._fetch_xml = lambda url, token=None: ET.fromstring(xml)
        try:
            return bgg.search_games_grouped(query)
        finally:
            bgg._fetch_xml = real

    @staticmethod
    def _it(oid, name, typ="boardgame", year=2019):
        return (f'<item type="{typ}" id="{oid}"><name type="primary" value="{name}"/>'
                f'<yearpublished value="{year}"/></item>')

    def test_sections_in_order_with_closest_name_first(self):
        out = self._search(
            "night cage",
            self._it(2, "The Night Cage: Shrieking Hollow", "boardgameexpansion"),
            self._it(3, "The Night Cage Promo Cards"),
            self._it(4, "Night Cage Variants", year=2024),
            self._it(1, "The Night Cage", year=2017),
        )
        self.assertEqual([t for t, _ in out], ["Main games", "Expansions", "Promos"])
        self.assertEqual([r[1] for r in out[0][1]], ["The Night Cage", "Night Cage Variants"])
        self.assertEqual([r[1] for r in out[1][1]], ["The Night Cage: Shrieking Hollow"])
        self.assertEqual([r[1] for r in out[2][1]], ["The Night Cage Promo Cards"])

    def test_empty_sections_left_out(self):
        out = self._search("wingspan", self._it(1, "Wingspan"))
        self.assertEqual([t for t, _ in out], ["Main games"])

    def test_search_games_keeps_its_tuple_shape(self):
        real = bgg._fetch_xml
        bgg._fetch_xml = lambda url, token=None: ET.fromstring("<items>" + self._it(1, "Wingspan") + "</items>")
        try:
            self.assertEqual(bgg.search_games("wingspan"), [(1, "Wingspan", 2019)])
        finally:
            bgg._fetch_xml = real


class OwnerLabelTests(DbCase):
    def test_one_collection_shows_nothing(self):
        with db.connect(self.src) as c:
            self.insert_game(c, _game(1, "A"))
            a = db.get_or_create_collection(c, "alice", "Alice's")
            c.execute("INSERT INTO game_collections VALUES (1, ?)", (a,))
            self.assertEqual(db.game_owner_labels(c), {})

    def test_names_owner_first_name_else_collection(self):
        with db.connect(self.src) as c:
            for i, n in ((1, "Shared"), (2, "Only Alice"), (3, "Only Bob")):
                self.insert_game(c, _game(i, n))
            a = db.get_or_create_collection(c, "alice", "Alice's")
            b = db.get_or_create_collection(c, "bob", "Bob's")
            c.execute("INSERT INTO users (first_name, last_name, created_at) VALUES ('Alice', 'Smith', '2026-01-01')")
            uid = c.execute("SELECT id FROM users").fetchone()[0]
            c.execute("UPDATE collections SET owner_user_id = ? WHERE id = ?", (uid, a))
            for gid, cid in ((1, a), (1, b), (2, a), (3, b)):
                c.execute("INSERT INTO game_collections VALUES (?, ?)", (gid, cid))
            self.assertEqual(db.game_owner_labels(c),
                             {1: ["Alice", "Bob's"], 2: ["Alice"], 3: ["Bob's"]})
