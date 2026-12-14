"""Play statistics for the Plays tab's Stats view. Pure functions over play rows
(anything with game_id, game_name, played_at, player_names, winner), so they can be
tested without a database. Mirrors the mobile app's lib/playStats.ts."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MIN_RANKED_PLAYS = 3


def _day(p) -> str:
    return (p["played_at"] or "")[:10]


def period_start(period: str, today: Optional[date] = None) -> Optional[str]:
    """First day (YYYY-MM-DD) included in 'all' | 'year' | '30d'; None means all time."""
    today = today or date.today()
    if period == "year":
        return f"{today.year}-01-01"
    if period == "30d":
        return (today - timedelta(days=29)).isoformat()
    return None


def plays_in_period(plays, period: str, today: Optional[date] = None) -> list:
    since = period_start(period, today)
    return [p for p in plays if _day(p) >= since] if since else list(plays)


@dataclass
class PlayFilters:
    period: str = "all"            # 'all' | 'year' | '30d'
    game_id: Optional[int] = None
    friend: Optional[str] = None   # must be a listed player of the play
    query: str = ""                # matched against game name, players and winner


def has_play_filters(f: PlayFilters) -> bool:
    return f.period != "all" or f.game_id is not None or bool(f.friend) or bool(f.query.strip())


def _names(s) -> list[str]:
    return [n.strip() for n in (s or "").split(",") if n.strip()]


def filter_plays(plays, f: PlayFilters, today: Optional[date] = None) -> list:
    q = f.query.strip().lower()
    friend = (f.friend or "").strip().lower() or None
    out = []
    for p in plays_in_period(plays, f.period, today):
        if f.game_id is not None and p["game_id"] != f.game_id:
            continue
        if friend and friend not in {n.lower() for n in _names(p["player_names"])}:
            continue
        if q and q not in f"{p['game_name'] or ''} {p['player_names'] or ''} {p['winner'] or ''}".lower():
            continue
        out.append(p)
    return out


def player_names_in(plays) -> list[str]:
    """Distinct player names across the plays (first-seen capitalization), A-Z."""
    seen: dict[str, str] = {}
    for p in plays:
        for n in _names(p["player_names"]):
            seen.setdefault(n.lower(), n)
    return sorted(seen.values(), key=str.lower)


def _value(p, key):
    try:
        return p[key]
    except (KeyError, IndexError):
        return None


def is_coop_win(winner) -> bool:
    """"All" is recorded when everybody wins together, so it is not a player."""
    return (winner or "").strip().lower() == "all"


def _top_winner(plays) -> str:
    """Who has won this game most: a name, "Tie", "Co-op" (only shared wins) or ""."""
    wins: dict[str, list] = {}
    for p in plays:
        name = (p["winner"] or "").strip()
        if name and not is_coop_win(name):
            wins.setdefault(name.lower(), [name, 0])[1] += 1
    if not wins:
        return "Co-op" if any(is_coop_win(p["winner"]) for p in plays) else ""
    best = max(n for _, n in wins.values())
    leaders = [name for name, n in wins.values() if n == best]
    return leaders[0] if len(leaders) == 1 else "Tie"


def leaderboard(plays) -> list[dict]:
    """Everyone who has won, most wins first. Shared ("All") wins are left out."""
    records: dict[str, dict] = {}
    for p in plays:
        winner = (p["winner"] or "").strip()
        if not winner or is_coop_win(winner):
            continue
        players = {n.lower(): n for n in _names(p["player_names"])}
        players.setdefault(winner.lower(), winner)
        for key, name in players.items():
            rec = records.setdefault(key, {"name": name, "wins": 0, "plays": 0, "last_win": ""})
            rec["plays"] += 1
            if key == winner.lower():
                rec["wins"] += 1
                rec["last_win"] = max(rec["last_win"], _day(p))
    out = [r for r in records.values() if r["wins"]]
    for r in out:
        r["rate"] = r["wins"] / r["plays"]
    out.sort(key=lambda r: (-r["wins"], -r["rate"], r["name"].lower()))
    return out


def friend_play_counts(plays) -> dict[str, tuple[int, str]]:
    """{lower-case name: (plays they were in, last day played)}."""
    out: dict[str, tuple[int, str]] = {}
    for p in plays:
        for key in {n.lower() for n in _names(p["player_names"])}:
            count, last = out.get(key, (0, ""))
            out[key] = (count + 1, max(last, _day(p)))
    return out


def most_played_games(plays) -> list[dict]:
    """Every game with at least one play, most played first (ties: most recent, then name)."""
    games: dict[int, dict] = {}
    for p in plays:
        day = _day(p)
        cur = games.get(p["game_id"])
        if cur:
            cur["count"] += 1
            cur["last_played"] = max(cur["last_played"], day)
        else:
            games[p["game_id"]] = {"game_id": p["game_id"], "name": p["game_name"] or "Unknown game",
                                   "count": 1, "last_played": day}
    out = list(games.values())
    for g in out:
        rows = [p for p in plays if p["game_id"] == g["game_id"]]
        g["minutes"] = sum(_value(p, "duration_minutes") or 0 for p in rows)
        g["top_winner"] = _top_winner(rows)
    out.sort(key=lambda g: g["name"].lower())
    out.sort(key=lambda g: g["last_played"], reverse=True)
    out.sort(key=lambda g: g["count"], reverse=True)
    return out


def player_records(plays) -> list[dict]:
    """Win rate per player. Only plays with a recorded winner other than "All" count:
    "All" is a co-op result and a blank winner means nothing was recorded. Names are
    matched case-insensitively."""
    records: dict[str, dict] = {}
    for p in plays:
        winner = (p["winner"] or "").strip().lower()
        if not winner or winner == "all":
            continue
        seen: set[str] = set()
        for raw in (p["player_names"] or "").split(","):
            name = raw.strip()
            key = name.lower()
            if not name or key in seen:
                continue
            seen.add(key)
            rec = records.setdefault(key, {"name": name, "plays": 0, "wins": 0, "rate": 0.0})
            rec["plays"] += 1
            if key == winner:
                rec["wins"] += 1
    out = list(records.values())
    for r in out:
        r["rate"] = r["wins"] / r["plays"]
    out.sort(key=lambda r: (-r["rate"], -r["wins"], -r["plays"], r["name"].lower()))
    return out


def plays_by_month(plays, months: int = 12, today: Optional[date] = None) -> list[dict]:
    """Plays per calendar month for the last `months` months, newest first (empty months included)."""
    today = today or date.today()
    counts: dict[str, int] = {}
    for p in plays:
        key = _day(p)[:7]
        if key:
            counts[key] = counts.get(key, 0) + 1
    out = []
    y, m = today.year, today.month
    for _ in range(months):
        key = f"{y}-{m:02d}"
        out.append({"key": key, "label": f"{MONTHS[m - 1]} {y}", "count": counts.get(key, 0)})
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def plays_this_year(plays, today: Optional[date] = None) -> int:
    return len(plays_in_period(plays, "year", today))
