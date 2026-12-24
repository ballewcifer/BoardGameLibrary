"""Friend groups: named sets of friends that can be added to a play in one step.
They are added to an older library without touching what is there, survive backup
and restore (by friend name), and removing a friend or a group never removes the other.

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


class FriendGroupsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.src, self.dst = self.tmp / "src.db", self.tmp / "dst.db"
        db.init_db(self.src)
        db.init_db(self.dst)

    def test_create_rename_and_membership(self):
        with db.connect(self.src) as c:
            ann = db.add_user(c, "Ann", "Adams")
            bo = db.add_user(c, "Bo", "Brown")
            gid = db.add_friend_group(c, "  Tuesday crew ", [ann, bo, bo])
            groups = db.list_friend_groups(c)
            self.assertEqual([(g["name"], sorted(g["user_ids"])) for g in groups],
                             [("Tuesday crew", sorted([ann, bo]))])
            db.update_friend_group(c, gid, "Game night", [bo])
            self.assertEqual([(g["name"], g["user_ids"]) for g in db.list_friend_groups(c)],
                             [("Game night", [bo])])

    def test_names_must_be_present_and_unique_ignoring_case(self):
        with db.connect(self.src) as c:
            gid = db.add_friend_group(c, "Tuesday crew", [])
            with self.assertRaises(ValueError):
                db.add_friend_group(c, "TUESDAY crew", [])
            with self.assertRaises(ValueError):
                db.add_friend_group(c, "   ", [])
            db.update_friend_group(c, gid, "tuesday CREW", [])      # its own name is fine
            self.assertIsNone(db.validate_friend_group(c, "Other", gid))
            self.assertIsNotNone(db.validate_friend_group(c, "", None))

    def test_removing_a_friend_or_a_group_never_removes_the_other(self):
        with db.connect(self.src) as c:
            ann = db.add_user(c, "Ann", "Adams")
            bo = db.add_user(c, "Bo", "Brown")
            gid = db.add_friend_group(c, "Crew", [ann, bo])
            db.delete_user(c, ann)
            self.assertEqual(db.list_friend_groups(c)[0]["user_ids"], [bo])
            db.delete_friend_group(c, gid)
            self.assertEqual(db.list_friend_groups(c), [])
            self.assertEqual([u["first_name"] for u in db.list_users(c)], ["Bo"])

    def test_backup_carries_groups_by_name_and_restore_is_repeatable(self):
        with db.connect(self.src) as c:
            ann = db.add_user(c, "Ann", "Adams")
            bo = db.add_user(c, "Bo", "Brown")
            db.add_friend_group(c, "Crew", [ann, bo])
            payload = db.build_backup_payload(c)
        self.assertEqual(db.BACKUP_VERSION, payload["version"])
        self.assertEqual([(g["name"], [m["first_name"] for m in g["members"]])
                          for g in payload["friend_groups"]], [("Crew", ["Ann", "Bo"])])
        with db.connect(self.dst) as c:
            first = db.restore_backup_tables(c, payload)
            second = db.restore_backup_tables(c, payload)
            groups = db.list_friend_groups(c)
            names = {u["id"]: u["first_name"] for u in db.list_users(c)}
        self.assertEqual((first["groups"], second["groups"]), (1, 0))
        self.assertEqual([(g["name"], sorted(names[i] for i in g["user_ids"])) for g in groups],
                         [("Crew", ["Ann", "Bo"])])
        self.assertIn("Friend groups: +1", db.summarize_import(first))
        self.assertNotIn("Friend groups", db.summarize_import(second))

    def test_restore_only_adds_to_a_group_that_is_already_here(self):
        with db.connect(self.src) as c:
            ann = db.add_user(c, "Ann", "Adams")
            db.add_friend_group(c, "Crew", [ann])
            payload = db.build_backup_payload(c)
        with db.connect(self.dst) as c:
            bo = db.add_user(c, "Bo", "Brown")
            db.add_friend_group(c, "crew", [bo])                      # same name, different case
            db.restore_backup_tables(c, payload)
            names = {u["id"]: u["first_name"] for u in db.list_users(c)}
            (g,) = db.list_friend_groups(c)
        self.assertEqual(sorted(names[i] for i in g["user_ids"]), ["Ann", "Bo"])

    def test_older_library_gains_the_tables_and_keeps_its_data(self):
        old = self.tmp / "old.db"
        db.init_db(old)
        con = sqlite3.connect(old)
        con.execute("DROP TABLE friend_group_members")
        con.execute("DROP TABLE friend_groups")
        con.execute("INSERT INTO users (first_name, last_name, created_at) VALUES ('Ann', 'Adams', '2026-09-01')")
        con.commit()
        con.close()
        db.init_db(old)
        db.init_db(old)
        with db.connect(old) as c:
            self.assertEqual([(u["first_name"], u["last_name"]) for u in db.list_users(c)], [("Ann", "Adams")])
            self.assertEqual(db.list_friend_groups(c), [])


if __name__ == "__main__":
    unittest.main()
