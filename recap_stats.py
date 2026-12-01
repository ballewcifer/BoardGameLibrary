"""Numbers for the shareable play recap card (a month or a year). Pure functions over play and
game rows (anything indexable by column name), so they can be tested without a database.
Mirrors the mobile app's lib/recapStats.ts."""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


@dataclass(frozen=True)
class Period:
    kind: str                  # 'month' | 'year'
    year: int
    month: int = 1             # 1-12, only used for 'month'

    @property
    def title(self) -> str:
        return str(self.year) if self.kind == "year" else f"{MONTHS[self.month - 1]} {self.year}"

    def range(self) -> tuple[str, str]:
        """Inclusive start and exclusive end as YYYY-MM-DD."""
        if self.kind == "year":
            return f"{self.year}-01-01", f"{self.year + 1}-01-01"
        ny, nm = (self.year + 1, 1) if self.month == 12 else (self.year, self.month + 1)
        return f"{self.year}-{self.month:02d}-01", f"{ny}-{nm:02d}-01"

    def shift(self, delta: int) -> "Period":
        if self.kind == "year":
            return Period("year", self.year + delta)
        idx = self.year * 12 + (self.month - 1) + delta
        return Period("month", idx // 12, idx % 12 + 1)


@dataclass
class Recap:
    title: str
    plays: int
    games: int
    players: int
    new_games: int
    h_index: int
    hours: Optional[float]
    top_games: list = field(default_factory=list)    # {"game_id","name","count","image_path"}
    bars: list = field(default_factory=list)         # {"label","count"}
    bars_title: str = ""
    categories: list = field(default_factory=list)   # {"name","games","pct"}
    category_count: int = 0


def _day(p) -> str:
    return (p["played_at"] or "")[:10]


def _split(s) -> list[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def plays_in_period(plays, period: Period) -> list:
    lo, hi = period.range()
    return [p for p in plays if lo <= _day(p) < hi]


def default_period(plays, today: Optional[date] = None) -> Period:
    """This month if it has plays, else the most recent month that does, else this month."""
    today = today or date.today()
    cur = Period("month", today.year, today.month)
    if plays_in_period(plays, cur):
        return cur
    days = sorted(d for d in (_day(p) for p in plays) if d)
    if not days:
        return cur
    return Period("month", int(days[-1][:4]), int(days[-1][5:7]))


def h_index(counts) -> int:
    h = 0
    for i, c in enumerate(sorted(counts, reverse=True), 1):
        if c >= i:
            h = i
    return h


def build_recap(all_plays, games, period: Period, top_n: int = 10) -> Recap:
    lo, hi = period.range()
    plays = plays_in_period(all_plays, period)
    by_id = {g["bgg_id"]: g for g in games}

    per_game: dict[int, dict] = {}
    players: set[str] = set()
    minutes = 0
    with_duration = 0
    for p in plays:
        d = _day(p)
        cur = per_game.get(p["game_id"])
        if cur:
            cur["count"] += 1
            cur["last"] = max(cur["last"], d)
        else:
            g = by_id.get(p["game_id"])
            per_game[p["game_id"]] = {"count": 1, "last": d,
                                      "name": (g["name"] if g else None) or p["game_name"] or "Unknown game"}
        players.update(n.lower() for n in _split(p["player_names"]))
        if p["duration_minutes"]:
            minutes += p["duration_minutes"]
            with_duration += 1

    first_ever: dict[int, str] = {}
    for p in all_plays:
        d = _day(p)
        if p["game_id"] not in first_ever or d < first_ever[p["game_id"]]:
            first_ever[p["game_id"]] = d
    new_games = sum(1 for gid in per_game if lo <= first_ever.get(gid, "") < hi)

    ranked = sorted(({"game_id": gid, **v} for gid, v in per_game.items()),
                    key=lambda r: (-r["count"], _neg(r["last"]), r["name"].lower()))
    top = []
    for r in ranked[:top_n]:
        g = by_id.get(r["game_id"])
        top.append({"game_id": r["game_id"], "name": r["name"], "count": r["count"],
                    "image_path": (g["image_path"] if g else None)})

    if period.kind == "month":
        n = calendar.monthrange(period.year, period.month)[1]
        counts = [0] * n
        for p in plays:
            counts[int(_day(p)[8:10]) - 1] += 1
        bars = [{"label": str(i + 1), "count": c} for i, c in enumerate(counts)]
        bars_title = "Plays per day"
    else:
        counts = [0] * 12
        for p in plays:
            counts[int(_day(p)[5:7]) - 1] += 1
        bars = [{"label": MONTHS[i], "count": c} for i, c in enumerate(counts)]
        bars_title = "Plays per month"

    cat_games: dict[str, int] = {}
    for gid in per_game:
        g = by_id.get(gid)
        for c in set(_split(g["categories"] if g else None)):
            cat_games[c] = cat_games.get(c, 0) + 1
    cats = sorted(cat_games.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    categories = [{"name": n, "games": k, "pct": round(100 * k / len(per_game))} for n, k in cats]

    return Recap(
        title=period.title, plays=len(plays), games=len(per_game), players=len(players),
        new_games=new_games, h_index=h_index(r["count"] for r in ranked),
        # Hidden unless at least half the plays have a duration, since the total would undercount.
        hours=round(minutes / 60, 1) if with_duration and with_duration * 2 >= len(plays) else None,
        top_games=top, bars=bars, bars_title=bars_title,
        categories=categories, category_count=len(cat_games))


def _neg(s: str) -> tuple:
    """Sort key that orders strings descending inside an ascending sort."""
    return tuple(-ord(c) for c in s)
