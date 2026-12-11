"""Tests for play_stats.py and the case-insensitive BGG-username collection lookups.

Run from the repo root:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db  # noqa: E402
import play_stats as ps  # noqa: E402


def _p(pid, game_id, game_name, played_at, player_names="", winner=""):
    return {"id": pid, "game_id": game_id, "game_name": game_name, "played_at": played_at,
            "player_names": player_names, "winner": winner}


TODAY = date(2026, 1, 15)
PLAYS = [
    _p(1, 1, "Catan", "2026-01-10", "Tim, Sam, Ann", "Tim"),
    _p(2, 1, "Catan", "2025-12-20", "tim, Sam", "Sam"),
    _p(3, 2, "Pandemic", "2025-06-01", "Tim, Sam, Ann", "All"),
    _p(4, 2, "Pandemic", "2026-01-02", "Tim, Sam", ""),
    _p(5, 3, "Azul", "2025-12-17", "Tim, Ann", "Ann"),
    _p(6, 3, "Azul", "2025-12-16T10:00:00", "Tim, Ann, Tim", "tim"),
]


class PlayStatsCase(unittest.TestCase):
    def test_periods(self):
        self.assertIsNone(ps.period_start("all", TODAY))
        self.assertEqual(ps.period_start("year", TODAY), "2026-01-01")
        self.assertEqual(ps.period_start("30d", TODAY), "2025-12-17")
        self.assertEqual([p["id"] for p in ps.plays_in_period(PLAYS, "30d", TODAY)], [1, 2, 4, 5])
        self.assertEqual(ps.plays_this_year(PLAYS, TODAY), 2)

    def test_most_played(self):
        top = ps.most_played_games(PLAYS)
        self.assertEqual([(g["name"], g["count"]) for g in top],
                         [("Catan", 2), ("Pandemic", 2), ("Azul", 2)])
        self.assertEqual(top[1]["last_played"], "2026-01-02")

    def test_player_records(self):
        recs = {r["name"].lower(): r for r in ps.player_records(PLAYS)}
        self.assertEqual((recs["tim"]["plays"], recs["tim"]["wins"]), (4, 2))
        self.assertEqual((recs["ann"]["plays"], recs["ann"]["wins"]), (3, 1))
        self.assertEqual((recs["sam"]["plays"], recs["sam"]["wins"]), (2, 1))
        self.assertEqual([r["name"].lower() for r in ps.player_records(PLAYS)], ["tim", "sam", "ann"])

    def test_plays_by_month(self):
        rows = ps.plays_by_month(PLAYS, 3, TODAY)
        self.assertEqual([(m["key"], m["label"], m["count"]) for m in rows],
                         [("2026-01", "Jan 2026", 2), ("2025-12", "Dec 2025", 3), ("2025-11", "Nov 2025", 0)])
        year = ps.plays_by_month(PLAYS, 12, TODAY)
        self.assertEqual(len(year), 12)
        self.assertEqual(year[-1]["key"], "2025-02")


class PlayFilterCase(unittest.TestCase):
    def ids(self, **kw):
        return [p["id"] for p in ps.filter_plays(PLAYS, ps.PlayFilters(**kw), TODAY)]

    def test_filters(self):
        self.assertFalse(ps.has_play_filters(ps.PlayFilters()))
        self.assertFalse(ps.has_play_filters(ps.PlayFilters(query="  ")))
        self.assertTrue(ps.has_play_filters(ps.PlayFilters(period="30d")))
        self.assertEqual(self.ids(), [1, 2, 3, 4, 5, 6])
        self.assertEqual(self.ids(game_id=3), [5, 6])
        self.assertEqual(self.ids(friend="ann"), [1, 3, 5, 6])          # case-insensitive, listed players only
        self.assertEqual(self.ids(friend="Sam", game_id=1), [1, 2])
        self.assertEqual(self.ids(query="AZUL"), [5, 6])                # game name
        self.assertEqual(self.ids(query="ann"), [1, 3, 5, 6])           # player names
        self.assertEqual(self.ids(query="pand", period="year"), [4])    # combined with a period
        self.assertEqual(self.ids(friend="Zed"), [])

    def test_player_names_and_filtered_stats(self):
        self.assertEqual(ps.player_names_in(PLAYS), ["Ann", "Sam", "Tim"])
        azul = ps.filter_plays(PLAYS, ps.PlayFilters(game_id=3), TODAY)
        self.assertEqual([(g["name"], g["count"]) for g in ps.most_played_games(azul)], [("Azul", 2)])
        self.assertEqual([(r["name"], r["plays"], r["wins"]) for r in ps.player_records(azul)],
                         [("Ann", 2, 1), ("Tim", 2, 1)])               # tie -> name A-Z


class RecapCase(unittest.TestCase):
    GAMES = [
        {"bgg_id": 1, "name": "Catan", "categories": "Economic, Negotiation", "image_path": "c.jpg"},
        {"bgg_id": 2, "name": "Azul", "categories": "Abstract, Puzzle", "image_path": None},
        {"bgg_id": 3, "name": "Brass", "categories": "Economic", "image_path": None},
        {"bgg_id": 4, "name": "Old", "categories": "Card Game", "image_path": None},
    ]

    @staticmethod
    def p(pid, gid, played_at, players="", minutes=None):
        return {"id": pid, "game_id": gid, "game_name": None, "played_at": played_at,
                "player_names": players, "winner": "", "duration_minutes": minutes}

    def plays(self):
        p = self.p
        return [p(1, 1, "2026-10-01", "Tim, Sam", 60), p(2, 1, "2026-10-05", "tim, Ann", 90),
                p(3, 1, "2026-10-31", "Tim"), p(4, 2, "2026-10-05", "Tim, Sam"),
                p(5, 2, "2026-10-20T09:00:00", "Tim"), p(6, 3, "2026-10-20", "Ann"),
                p(7, 4, "2026-09-30", "Tim"), p(8, 3, "2026-09-15", "Tim"), p(9, 1, "2025-12-31", "Tim")]

    def test_h_index(self):
        from recap_stats import h_index
        self.assertEqual(h_index([32, 6, 6, 5, 5, 5, 4, 4]), 5)
        self.assertEqual(h_index([]), 0)
        self.assertEqual(h_index([1, 1, 1]), 1)
        self.assertEqual(h_index([3, 3, 3]), 3)

    def test_month_recap(self):
        import recap_stats as rs
        r = rs.build_recap(self.plays(), self.GAMES, rs.Period("month", 2026, 10))
        self.assertEqual((r.title, r.plays, r.games, r.players, r.new_games, r.h_index, r.hours),
                         ("Oct 2026", 6, 3, 3, 1, 2, None))   # only 2 of 6 plays have a duration: hidden
        more = [dict(p, duration_minutes=30) if p["id"] in (3, 4, 5) else p for p in self.plays()]
        self.assertEqual(rs.build_recap(more, self.GAMES, rs.Period("month", 2026, 10)).hours, 4.0)
        none = [dict(p, duration_minutes=None) for p in self.plays()]
        self.assertIsNone(rs.build_recap(none, self.GAMES, rs.Period("month", 2026, 10)).hours)
        self.assertEqual([(g["name"], g["count"]) for g in r.top_games], [("Catan", 3), ("Azul", 2), ("Brass", 1)])
        self.assertEqual(r.top_games[0]["image_path"], "c.jpg")
        self.assertEqual(len(r.bars), 31)
        self.assertEqual([r.bars[i]["count"] for i in (0, 4, 19, 30)], [1, 2, 2, 1])
        self.assertEqual(r.bars_title, "Plays per day")
        self.assertEqual([(c["name"], c["games"], c["pct"]) for c in r.categories],
                         [("Economic", 2, 67), ("Abstract", 1, 33), ("Negotiation", 1, 33), ("Puzzle", 1, 33)])
        self.assertEqual(r.category_count, 4)

    def test_year_and_empty(self):
        import recap_stats as rs
        y = rs.build_recap(self.plays(), self.GAMES, rs.Period("year", 2026))
        self.assertEqual((y.title, y.plays, len(y.bars), y.bars[9]["count"], y.bars[8]["count"], y.new_games),
                         ("2026", 8, 12, 6, 2, 3))
        e = rs.build_recap(self.plays(), self.GAMES, rs.Period("month", 2026, 2))
        self.assertEqual((e.plays, e.hours, e.games, e.top_games), (0, None, 0, []))

    def test_tile_help(self):
        import recap_stats as rs
        r = rs.build_recap(self.plays(), self.GAMES, rs.Period("month", 2026, 10))
        title, msg, rows = rs.tile_help("H-INDEX", r)
        self.assertEqual(title, "H-index")
        self.assertIn("your 2 most played games were each played 2 or more times", msg)
        self.assertIn("counted only within Oct 2026", msg)
        self.assertEqual(rows, [("Catan", "3 plays"), ("Azul", "2 plays")])
        empty = rs.build_recap(self.plays(), self.GAMES, rs.Period("month", 2026, 2))
        self.assertIn("It is 0 until", rs.tile_help("H-INDEX", empty)[1])
        self.assertEqual(rs.tile_help("PLAYERS", empty)[2], [])
        one = rs.Recap("Oct 2026", 3, 1, 1, 0, 1, None)
        self.assertIn("not two games played twice or more", rs.tile_help("H-INDEX", one)[1])
        for label in ("PLAYS", "GAMES", "PLAYERS", "NEW", "HOURS"):
            self.assertGreater(len(rs.tile_help(label, r)[1]), 20, label)
        self.assertIn("Oct 2026", rs.tile_help("PLAYS", r)[1])
        self.assertIn("at least half", rs.tile_help("HOURS", r)[1])
        # the lists behind the tiles
        self.assertEqual(rs.tile_help("PLAYERS", r)[2], [("Tim", "5 plays"), ("Ann", "2 plays"), ("Sam", "2 plays")])
        self.assertEqual(rs.tile_help("GAMES", r)[2], [("Catan", "3 plays"), ("Azul", "2 plays"), ("Brass", "1 play")])
        self.assertEqual(rs.tile_help("NEW", r)[2], [("Azul", "2 plays")])
        self.assertIsNone(rs.tile_help("PLAYS", r)[2])
        self.assertIsNone(rs.tile_help("HOURS", r)[2])
        self.assertEqual((len(r.all_games), len(r.player_list), len(r.new_game_list)), (3, 3, 1))
        # a name repeated within a play (or in other capitals) counts once per play, first spelling kept
        dup = rs.build_recap([self.p(1, 1, "2026-10-01", "Tim, tim, Sam"), self.p(2, 1, "2026-10-02", "TIM")],
                             self.GAMES, rs.Period("month", 2026, 10))
        self.assertEqual(dup.player_list, [{"name": "Tim", "plays": 2}, {"name": "Sam", "plays": 1}])
        self.assertEqual(dup.players, 2)

    def test_card_reports_tile_positions(self):
        import recap_stats as rs
        from recap_card import render_recap
        root = Path(__file__).resolve().parent.parent / "assets"
        r = rs.build_recap(self.plays(), self.GAMES, rs.Period("month", 2026, 10))
        layout: dict = {}
        img = render_recap(r, str(root / "powered-by-bgg.png"), str(root / "app-icon.png"), layout=layout)
        tiles = layout["tiles"]
        self.assertEqual([t[4] for t in tiles], ["PLAYS", "GAMES", "PLAYERS", "NEW", "H-INDEX"])   # no hours logged: tile left out
        for x0, y0, x1, y1, _ in tiles:
            self.assertTrue(0 <= x0 < x1 <= img.width and 0 <= y0 < y1 <= img.height)
        self.assertGreater(tiles[3][1], tiles[0][1])             # second row sits below the first
        self.assertGreater(tiles[1][0], tiles[0][2])             # tiles in a row don't overlap

    def test_periods(self):
        import recap_stats as rs
        self.assertEqual(rs.Period("month", 2026, 1).shift(-1), rs.Period("month", 2025, 12))
        self.assertEqual(rs.Period("month", 2026, 12).shift(1), rs.Period("month", 2027, 1))
        self.assertEqual(rs.Period("year", 2026).shift(-1), rs.Period("year", 2025))
        self.assertEqual(rs.Period("month", 2026, 12).range(), ("2026-12-01", "2027-01-01"))
        oct_ = rs.Period("month", 2026, 10)
        self.assertEqual(rs.default_period(self.plays(), date(2026, 10, 15)), oct_)
        self.assertEqual(rs.default_period(self.plays(), date(2027, 4, 1)), oct_)
        self.assertEqual(rs.default_period([], date(2027, 4, 1)), rs.Period("month", 2027, 4))


class UpgradeSafetyCase(unittest.TestCase):
    """An app update must never lose or change data already in the library."""

    def _old_library(self, path):
        """A library as an old version left it: only the original tables and columns."""
        con = sqlite3.connect(path)
        try:
            con.executescript(db.SCHEMA)      # SCHEMA is the original layout; later columns are added by MIGRATIONS
            con.execute("PRAGMA foreign_keys = ON")
            con.execute("INSERT INTO games (bgg_id, name, own) VALUES (1, 'Catan', 1), (2, 'Azul', 1)")
            con.execute("INSERT INTO users (first_name, last_name, created_at) VALUES "
                        "('Tim', 'B', '2026-09-01T00:00:00'), ('Sam', 'N', '2026-09-01T00:00:00')")
            con.execute("INSERT INTO plays (game_id, played_at, player_names, winner, notes) VALUES "
                        "(1, '2026-10-01', 'Tim, Sam', 'Tim', 'close one'), (1, '2026-10-05', 'Tim', '', ''), "
                        "(2, '2026-10-06', 'Sam, Tim', 'Sam', 'x')")
            con.execute("INSERT INTO loans (game_id, user_id, checked_out_at) VALUES (1, 2, '2026-10-02T10:00:00')")
            con.commit()
        finally:
            con.close()

    @staticmethod
    def _dump(path):
        con = sqlite3.connect(path)
        con.row_factory = sqlite3.Row
        out = {t: [dict(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY 1")]
               for t in ("games", "users", "plays", "loans")}
        con.close()
        return out

    def test_upgrade_keeps_every_row_and_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "library.db"
            self._old_library(path)
            before = self._dump(path)
            db.init_db(path)
            db.init_db(path)                   # and again: migrations must be repeatable
            after = self._dump(path)
            for table, rows in before.items():
                self.assertEqual(len(after[table]), len(rows), table)
                for old, new in zip(rows, after[table]):
                    for col, val in old.items():            # every old value is untouched; new columns are extra
                        self.assertEqual(new[col], val, f"{table}.{col}")
            self.assertEqual(len(after["plays"]), 3)

    def test_snapshot_on_first_run_of_a_new_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "library.db"
            self._old_library(path)
            snap = db.snapshot_before_upgrade("9.9.0", path)
            self.assertIsNotNone(snap)
            self.assertEqual(self._dump(snap)["plays"], self._dump(path)["plays"])
            self.assertIsNone(db.snapshot_before_upgrade("9.9.0", path))          # same version: nothing new
            self.assertEqual(len(list((Path(tmp) / "backups").glob("*.db"))), 1)

    def test_snapshots_are_pruned_and_failures_are_harmless(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "library.db"
            self._old_library(path)
            for i in range(8):
                db.snapshot_before_upgrade(f"1.0.{i}", path, keep=3)
            self.assertEqual(len(list((Path(tmp) / "backups").glob("*.db"))), 3)
            self.assertIsNone(db.snapshot_before_upgrade("2.0.0", Path(tmp) / "missing" / "library.db"))   # no DB, no folder: no error
            self.assertIsNone(db.snapshot_before_upgrade("2.0.0", Path(tmp)))                              # a path that is not a file: no error


class CollectionCaseCase(unittest.TestCase):
    def test_username_lookup_ignores_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            with db.connect(path) as c:
                first = db.get_or_create_collection(c, "ballewcifer", "ballewcifer")
                again = db.get_or_create_collection(c, "Ballewcifer", "Ballewcifer")
                self.assertEqual(first, again)
                self.assertEqual(db.collection_id_for_username(c, "BALLEWCIFER"), first)
                self.assertEqual(c.execute("SELECT COUNT(*) FROM collections").fetchone()[0], 1)

    def test_reset_claim_ignores_case(self):
        settings = {"claimed_bgg_username": "Ballewcifer"}
        self.assertTrue(db.reset_claim_if_cleared(settings, ["ballewcifer"]))
        self.assertNotIn("claimed_bgg_username", settings)


if __name__ == "__main__":
    unittest.main()
