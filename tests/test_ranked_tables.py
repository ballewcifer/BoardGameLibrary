"""The numbers behind the Leaderboard, Stats, Friends and Lending tables."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db  # noqa: E402
import play_stats  # noqa: E402


def _play(game, day, players, winner, minutes=None):
    return {"game_id": game, "game_name": f"Game {game}", "played_at": f"{day}T19:00:00",
            "player_names": players, "winner": winner, "duration_minutes": minutes}


PLAYS = [
    _play(1, "2026-03-01", "Ann, Bo", "Ann", 30),
    _play(1, "2026-03-05", "Ann, Bo", "Bo", 45),
    _play(1, "2026-03-09", "Ann, Bo", "ann", 20),
    _play(2, "2026-04-01", "Ann, Bo, Cy", "All", 60),
    _play(3, "2026-05-01", "Cy", ""),
]


class RankedTableCase(unittest.TestCase):
    def test_shared_wins_are_not_a_player(self):
        rows = play_stats.leaderboard(PLAYS)
        self.assertEqual([(r["name"], r["wins"], r["plays"], r["last_win"]) for r in rows],
                         [("Ann", 2, 3, "2026-03-09"), ("Bo", 1, 3, "2026-03-05")])

    def test_time_and_top_winner_per_game(self):
        games = {g["game_id"]: g for g in play_stats.most_played_games(PLAYS)}
        self.assertEqual((games[1]["minutes"], games[1]["top_winner"]), (95, "Ann"))
        self.assertEqual(games[2]["top_winner"], "Co-op")
        self.assertEqual((games[3]["minutes"], games[3]["top_winner"]), (0, ""))

    def test_plays_per_friend(self):
        counts = play_stats.friend_play_counts(PLAYS)
        self.assertEqual(counts["ann"], (4, "2026-04-01"))
        self.assertEqual(counts["cy"], (2, "2026-05-01"))

    def test_dashboard_top_winners_leave_out_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            with db.connect(path) as c:
                c.execute("INSERT INTO games (bgg_id, name) VALUES (1, 'Azul')")
                for winner in ("All", "all", "Ann"):
                    c.execute("INSERT INTO plays (game_id, played_at, winner) VALUES (1, '2026-03-01', ?)", (winner,))
                self.assertEqual([r["winner"] for r in db.top_winners(c)], ["Ann"])


if __name__ == "__main__":
    unittest.main()