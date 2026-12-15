"""Favorite friends: listed first, kept through backup and restore, and added to
an older library without touching what is already there.

Everything runs against throwaway temp databases, never the real library.
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db  # noqa: E402


class FavoriteFriendsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.src, self.dst = self.tmp / "src.db", self.tmp / "dst.db"
        db.init_db(self.src)
        db.init_db(self.dst)

    def test_favorites_are_listed_first_then_by_last_name(self):
        with db.connect(self.src) as c:
            for first, last in (("Ann", "Adams"), ("Bo", "Brown"), ("Cy", "Clark")):
                db.add_user(c, first, last)
            zed = db.add_user(c, "Zed", "Young")
            db.set_user_favorite(c, zed, True)
            self.assertEqual([u["first_name"] for u in db.list_users(c)], ["Zed", "Ann", "Bo", "Cy"])
            db.set_user_favorite(c, zed, False)
            self.assertEqual([u["first_name"] for u in db.list_users(c)], ["Ann", "Bo", "Cy", "Zed"])

    def test_backup_keeps_favorites_and_never_removes_one(self):
        with db.connect(self.src) as c:
            db.set_user_favorite(c, db.add_user(c, "Ann", "Adams"), True)
            db.set_user_favorite(c, db.add_user(c, "Bo", "Brown"), True)
            db.add_user(c, "Cy", "Clark")
            data = db.build_backup(c) if hasattr(db, "build_backup") else {
                "version": 5, "members": [dict(r) for r in c.execute("SELECT * FROM users")]}
        with db.connect(self.dst) as c:
            db.add_user(c, "Bo", "Brown")                                  # here, not starred
            db.set_user_favorite(c, db.add_user(c, "Cy", "Clark"), True)   # starred only here
            db.restore_backup_tables(c, data)
            stars = {u["first_name"]: u["is_favorite"] for u in db.list_users(c)}
        self.assertEqual(stars, {"Ann": 1, "Bo": 1, "Cy": 1})

    def test_older_library_gains_the_column_and_keeps_its_friends(self):
        old = self.tmp / "old.db"
        db.init_db(old)
        con = sqlite3.connect(old)
        con.execute("ALTER TABLE users DROP COLUMN is_favorite")
        con.execute("INSERT INTO users (first_name, last_name, created_at) VALUES ('Ann', 'Adams', '2026-09-01')")
        con.commit()
        con.close()
        db.init_db(old)
        db.init_db(old)
        with db.connect(old) as c:
            rows = [(u["first_name"], u["last_name"], u["is_favorite"]) for u in db.list_users(c)]
        self.assertEqual(rows, [("Ann", "Adams", 0)])


if __name__ == "__main__":
    unittest.main()
