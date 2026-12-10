"""Tests for 7.6.0: side-by-side compare, games left out of every BGG collection, optional status. No network."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db  # noqa: E402
from tests.test_backup import DbCase, _game  # noqa: E402


class CompareTests(DbCase):
    def test_three_buckets(self):
        with db.connect(self.src) as c:
            for i, n in ((1, "Shared"), (2, "Only A"), (3, "Only B"), (4, "Neither")):
                self.insert_game(c, _game(i, n))
            a = db.get_or_create_collection(c, "alice", "A")
            b = db.get_or_create_collection(c, "bob", "B")
            for gid, cid in ((1, a), (1, b), (2, a), (3, b)):
                c.execute("INSERT INTO game_collections VALUES (?, ?)", (gid, cid))
            res = db.compare_collections(c, a, b)
            self.assertEqual({k: [g["name"] for g in v] for k, v in res.items()},
                             {"a": ["Only A"], "both": ["Shared"], "b": ["Only B"]})


class LeftBggTests(DbCase):
    def test_none_without_a_synced_collection(self):
        with db.connect(self.src) as c:
            self.insert_game(c, _game(1, "Hand added"))
            self.assertEqual(db.games_in_no_collection(c), [])

    def test_lists_unlinked_games_with_play_counts(self):
        with db.connect(self.src) as c:
            self.insert_game(c, _game(1, "Still on BGG"))
            self.insert_game(c, _game(2, "Dark Souls"))
            cid = db.get_or_create_collection(c, "me", "Mine")
            c.execute("INSERT INTO game_collections VALUES (1, ?)", (cid,))
            c.execute("INSERT INTO plays (game_id, played_at) VALUES (2, '2026-12-01')")
            self.assertEqual(db.games_in_no_collection(c), [{"bgg_id": 2, "name": "Dark Souls", "plays": 1}])


class OptionalStatusTests(DbCase):
    def test_no_status_games_listed_by_default(self):
        with db.connect(self.src) as c:
            self.insert_game(c, _game(1, "Owned"))
            self.insert_game(c, _game(2, "No status", own=0))
            self.insert_game(c, _game(3, "Wishlist", own=0, bgg_status="wishlist"))
            names = [g["name"] for g in db.list_games(c)]
            self.assertEqual(sorted(names), ["No status", "Owned"])
            self.assertEqual(db.count_games(c), 2)
