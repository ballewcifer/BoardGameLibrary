"""BoardGameGeek client.

Two ways to populate the library:

1. Import from BGG (File → Import from BGG…) — uses the built-in app token.
2. CSV import (File → Import collection CSV…) — no token needed.

Box / thumbnail images on BGG's CDN (cf.geekdo-images.com) are publicly
fetchable without authentication.
"""
from __future__ import annotations

import csv
import html as _html
import re
import ssl
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

def _unescape(s: Optional[str]) -> Optional[str]:
    """Decode HTML entities, twice — BGG double-encodes them in its XML
    (e.g. "Aeon&amp;#039;s End" → ElementTree → "Aeon&#039;s End" → "Aeon's End").
    The second pass is a no-op once the text is clean."""
    if not s:
        return s
    out = _html.unescape(s)
    if "&" in out:
        out = _html.unescape(out)
    return out


BASE = "https://boardgamegeek.com/xmlapi2"
USER_AGENT = "BoardGameLibrary/0.1 (personal-use)"
# BGG returns 403 to non-browser User-Agents on its HTML pages.
# Use a real Chrome UA for page scraping only.
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
THING_BATCH = 20

# ── Built-in application token ────────────────────────────────────────────────
# Loaded from secrets.py (gitignored) so the token never appears in tracked
# source but IS embedded in the compiled .exe — same approach as BG Stats.
# Fall back to the BGG_APP_TOKEN env var, then to empty (user must set in
# File → Settings → BGG API token).
try:
    from _secrets import BGG_APP_TOKEN  # type: ignore[import]
except ImportError:
    import os as _os
    BGG_APP_TOKEN: str = _os.environ.get("BGG_APP_TOKEN", "")


def _ssl_ctx() -> ssl.SSLContext:
    """Return an SSL context with a reliable CA bundle.

    Loads the OS/system certificate store first (via create_default_context),
    then layers certifi's bundle on top via load_verify_locations so that
    both sources are trusted.  On Windows, create_default_context() pulls
    from the Windows Certificate Store (SChannel), so setting SSL_CERT_FILE
    has no effect — we must add certifi explicitly after the fact.
    """
    ctx = ssl.create_default_context()
    try:
        import certifi  # noqa: PLC0415
        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass
    return ctx


# BGG's collection status flags, in the order we resolve a single "primary"
# status when more than one is set at once (e.g. a game can be own=1 AND
# fortrade=1 simultaneously — "I own it but I'll trade it"). Owning it is
# always the most useful single label; after that we favor the flags that
# represent active intent over passive history ("prevowned").
STATUS_FLAGS = ("own", "fortrade", "preordered", "wanttobuy", "wanttoplay", "wishlist", "prevowned", "want", "incollection")
# "incollection" is a synthetic, lowest-priority status: BGG keeps a collection
# row (with every status checkbox at 0) for games the user only rated,
# commented on or played. There is no such XML/CSV attribute, so it always
# reads as false from BGG data; it is assigned by the parsers when a row
# exists but resolve_status() finds no real flag. It is NOT owned.
_REAL_STATUS_FLAGS = tuple(f for f in STATUS_FLAGS if f != "incollection")

# Human-readable labels for UI (filter dropdowns, badges) — keyed by the same
# strings stored in bgg_status.
STATUS_LABELS = {
    "own": "Owned",
    "fortrade": "For Trade",
    "preordered": "Preordered",
    "wanttobuy": "Want to Buy",
    "wanttoplay": "Want to Play",
    "wishlist": "Wishlist",
    "prevowned": "Previously Owned",
    "want": "Want",
    "incollection": "In Collection",
}

# Badge colors for each non-"own" status, so they visually stand apart from
# each other and from the Available/Out/Overdue loan badge (green/amber/red)
# an owned game gets instead. Same palette as the mobile app (lib/bgg.ts) for
# parity. "own" is included only for completeness; it's never used for a
# badge — owned games use the loan-status badge system instead.
STATUS_COLORS = {
    "own":        {"bg": "#E6F4EA", "text": "#1E6E32"},
    "wishlist":   {"bg": "#F3E8FF", "text": "#6D28D9"},  # purple
    "fortrade":   {"bg": "#CCFBF1", "text": "#0F766E"},  # teal
    "preordered": {"bg": "#E0E7FF", "text": "#4338CA"},  # indigo
    "wanttobuy":  {"bg": "#FCE7F3", "text": "#BE185D"},  # pink
    "wanttoplay": {"bg": "#CFFAFE", "text": "#0E7490"},  # cyan
    "prevowned":  {"bg": "#F1F5F9", "text": "#475569"},  # slate
    "want":       {"bg": "#FFEDD5", "text": "#C2410C"},  # orange
    "incollection": {"bg": "#E2E8F0", "text": "#334155"},  # light slate (neutral)
}


def resolve_status(flags: dict) -> Optional[str]:
    """Pick one status string from a dict of {flag_name: bool}, in STATUS_FLAGS
    priority order. Returns None if no flag is set (e.g. a manually-added game
    with no BGG collection data)."""
    for key in _REAL_STATUS_FLAGS:
        if flags.get(key):
            return key
    return None


def resolve_collection_row_status(flags: dict) -> str:
    """Status for a row that EXISTS in a BGG collection: the highest-priority
    flag set, or "incollection" when every checkbox is 0."""
    return resolve_status(flags) or "incollection"


@dataclass
class CollectionEntry:
    bgg_id: int
    name: str
    year: Optional[int]
    image_url: Optional[str]
    thumbnail_url: Optional[str]
    my_rating: Optional[float]
    my_comment: Optional[str]
    own: bool
    bgg_status: Optional[str] = None
    # Parsed from <stats> when stats=1 is included in the request
    min_players: Optional[int] = None
    max_players: Optional[int] = None
    min_playtime: Optional[int] = None
    max_playtime: Optional[int] = None
    avg_rating: Optional[float] = None


@dataclass
class GameDetails:
    bgg_id: int
    name: str
    year: Optional[int] = None
    image_url: Optional[str] = None
    thumbnail_url: Optional[str] = None
    min_players: Optional[int] = None
    max_players: Optional[int] = None
    min_playtime: Optional[int] = None
    max_playtime: Optional[int] = None
    playing_time: Optional[int] = None
    min_age: Optional[int] = None
    weight: Optional[float] = None
    avg_rating: Optional[float] = None
    description: Optional[str] = None
    categories: list[str] = field(default_factory=list)
    mechanics: list[str] = field(default_factory=list)
    designers: list[str] = field(default_factory=list)
    publishers: list[str] = field(default_factory=list)
    best_players: Optional[str] = None
    my_rating: Optional[float] = None
    my_comment: Optional[str] = None
    is_expansion: bool = False
    base_game_id: Optional[int] = None
    base_game_name: Optional[str] = None
    # Every inbound "boardgameexpansion" link BGG returned, in XML order — an expansion can be
    # cross-linked to more than one base game (e.g. a game and its Legacy edition both show up),
    # and base_game_id/base_game_name above is just the first. _save_games_to_db() uses this
    # list to prefer whichever candidate is actually in the user's own library.
    base_game_candidates: list[tuple[int, str]] = field(default_factory=list)
    bgg_status: Optional[str] = None


def derive_cooperative(mechanics: list[str]) -> Optional[int]:
    """BGG tags cooperative games as a mechanic ("Cooperative Game",
    "Semi-Cooperative Game") rather than a separate field. Returns 1
    (cooperative), 0 (competitive), or None if no mechanics data is
    available at all (e.g. a manually-added game with no BGG match) --
    callers should leave a game's existing value alone in that case rather
    than treat it as competitive."""
    if not mechanics:
        return None
    return 1 if any("cooperative" in m.lower() for m in mechanics) else 0


def _http_get(
    url: str,
    timeout: int = 30,
    token: Optional[str] = None,
    opener: Optional[urllib.request.OpenerDirector] = None,
) -> tuple[int, bytes]:
    """GET *url* with optional Bearer token and/or session-cookie opener.

    BG Stats approach: send both the app Bearer token (identifies the app to
    BGG) AND the user's session cookies (from a prior _bgg_login call) so that
    private collections are accessible without requiring the user to make their
    collection public.

    Use the plain app USER_AGENT here, NOT BROWSER_UA: BGG's WAF now returns 403
    to a spoofed desktop-browser UA on the xmlapi2 endpoints (search/thing/
    collection), while an honest app identifier is accepted. BROWSER_UA stays in
    use only for the HTML page-scraping fallbacks, where BGG still wants it.
    """
    headers = {"User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        if opener:
            # Authenticated opener carries session cookies automatically
            with opener.open(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        else:
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as resp:
                return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        if e.code == 401:
            # If we have session cookies but no token, the session alone may be
            # sufficient — let the caller decide whether to retry.
            if not token:
                raise PermissionError(
                    "BGG requires an API token, but this build has none embedded. "
                    "Please reinstall the latest version of the app."
                ) from e
            raise PermissionError(
                "Your collection is private. Add your BGG password in File → Settings\n"
                "so the app can log in and access it."
            ) from e
        raise


def _fetch_xml(url: str, *, token: Optional[str] = None, max_attempts: int = 10,
               backoff: float = 2.0,
               on_status: Optional[Callable[[str], None]] = None,
               opener: Optional[urllib.request.OpenerDirector] = None) -> ET.Element:
    """GET a BGG XML endpoint, retrying on HTTP 202 (queued)."""
    for attempt in range(1, max_attempts + 1):
        status, body = _http_get(url, token=token, opener=opener)
        if status == 200:
            return ET.fromstring(body)
        if status == 202:
            if on_status:
                on_status(f"BGG queued the request (attempt {attempt}/{max_attempts}); retrying...")
            time.sleep(backoff)
            continue
        raise RuntimeError(f"Unexpected HTTP {status} from {url}")
    raise TimeoutError(f"BGG kept returning 202 after {max_attempts} attempts: {url}")


def _f(value: Optional[str]) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        f = float(value)
    except ValueError:
        return None
    return f if f != 0 else None


def _i(value: Optional[str]) -> Optional[int]:
    f = _f(value)
    return int(f) if f is not None else None


def fetch_collection(
    username: str,
    *,
    own_only: bool = True,
    token: Optional[str] = None,
    on_status: Optional[Callable[[str], None]] = None,
    opener: Optional[urllib.request.OpenerDirector] = None,
) -> list[CollectionEntry]:
    params = {"username": username, "stats": "1"}
    if own_only:
        params["own"] = "1"
    url = f"{BASE}/collection?{urllib.parse.urlencode(params)}"
    if on_status:
        on_status(f"Fetching collection for {username}...")
    root = _fetch_xml(url, token=token, on_status=on_status, opener=opener)
    return parse_collection_xml(root)


def parse_collection_xml(root) -> list[CollectionEntry]:
    """Turn a BGG /collection XML root into CollectionEntry rows (one per
    objectid). Split out from fetch_collection so it can be tested offline."""
    entries: list[CollectionEntry] = []
    seen_ids: dict[int, int] = {}          # objectid -> index in entries
    merged_flags: dict[int, dict] = {}     # objectid -> OR of all rows' flags
    for item in root.findall("item"):
        bgg_id = int(item.get("objectid", "0"))
        if not bgg_id:
            continue
        status_el = item.find("status")
        row_flags = {f: (status_el is not None and status_el.get(f) == "1") for f in STATUS_FLAGS}
        # BGG collections can list the same objectid more than once (different
        # collids) — dedupe so callers that report len(entries) don't
        # overcount, and OR the status flags across the rows so a real flag
        # (e.g. own) on any row wins over an all-zero row, whatever the order.
        if bgg_id in seen_ids:
            mf = merged_flags[bgg_id]
            for f in STATUS_FLAGS:
                mf[f] = mf[f] or row_flags[f]
            e = entries[seen_ids[bgg_id]]
            e.own = mf["own"]
            e.bgg_status = resolve_collection_row_status(mf)
            continue
        seen_ids[bgg_id] = len(entries)
        merged_flags[bgg_id] = dict(row_flags)
        name_el = item.find("name")
        year_el = item.find("yearpublished")
        image_el = item.find("image")
        thumb_el = item.find("thumbnail")
        stats_el = item.find("stats")
        rating_el = item.find("./stats/rating")
        my_rating = rating_el.get("value") if rating_el is not None else None
        comment_el = item.find("comment")
        own = row_flags["own"]
        bgg_status = resolve_collection_row_status(row_flags)

        # Parse player counts / playtime from <stats> (present when stats=1)
        min_players = max_players = min_playtime = max_playtime = None
        avg_rating = None
        if stats_el is not None:
            min_players  = _i(stats_el.get("minplayers"))
            max_players  = _i(stats_el.get("maxplayers"))
            min_playtime = _i(stats_el.get("minplaytime"))
            max_playtime = _i(stats_el.get("maxplaytime"))
            avg_el = stats_el.find("./rating/average")
            if avg_el is not None:
                avg_rating = _f(avg_el.get("value"))

        entries.append(CollectionEntry(
            bgg_id=bgg_id,
            name=_unescape((name_el.text or "").strip()) if name_el is not None else f"#{bgg_id}",
            year=_i(year_el.text) if year_el is not None and year_el.text else None,
            image_url=_maybe_protocol(image_el.text) if image_el is not None else None,
            thumbnail_url=_maybe_protocol(thumb_el.text) if thumb_el is not None else None,
            my_rating=_f(my_rating) if my_rating not in ("N/A", None) else None,
            my_comment=_unescape((comment_el.text or "").strip()) if comment_el is not None and comment_el.text else None,
            own=own,
            bgg_status=bgg_status,
            min_players=min_players,
            max_players=max_players,
            min_playtime=min_playtime,
            max_playtime=max_playtime,
            avg_rating=avg_rating,
        ))
    return entries


def import_from_username(
    username: str,
    *,
    token: Optional[str] = None,
    on_status: Optional[Callable[[str], None]] = None,
    opener: Optional[urllib.request.OpenerDirector] = None,
) -> list[GameDetails]:
    """Import a BGG username's full collection (all statuses — owned, wishlist,
    for trade, etc; see STATUS_FLAGS), tagging each game with its bgg_status.

    Pass *opener* from _bgg_login() to access private collections without
    requiring the user to make their collection public (BG Stats approach).

    Step 1: fetch /collection — returns game list + image URLs + basic stats.
    Step 2: fetch /thing in batches — adds weight, categories, designers, best-at.
    """
    if on_status:
        on_status(f"Fetching collection for {username}…")
    entries = fetch_collection(username, token=token, on_status=on_status,
                                opener=opener, own_only=False)
    if not entries:
        return []

    # Seed GameDetails from the collection response (image URLs already normalised).
    result: dict[int, GameDetails] = {}
    for e in entries:
        result[e.bgg_id] = GameDetails(
            bgg_id=e.bgg_id,
            name=e.name,
            year=e.year,
            image_url=e.image_url,
            thumbnail_url=e.thumbnail_url,
            min_players=e.min_players,
            max_players=e.max_players,
            min_playtime=e.min_playtime,
            max_playtime=e.max_playtime,
            avg_rating=e.avg_rating,
            my_rating=e.my_rating,
            my_comment=e.my_comment,
            bgg_status=e.bgg_status,
        )

    # Enrich with /thing details (weight, categories, designers, best-at, etc.).
    if on_status:
        on_status(f"Fetching full game details for {len(result)} games…")
    try:
        things = fetch_things(list(result.keys()), token=token, on_status=on_status)
        for d in things:
            existing = result.get(d.bgg_id)
            if existing is None:
                result[d.bgg_id] = d
                continue
            # Prefer /thing details but keep collection image URLs + user fields.
            d.image_url     = d.image_url     or existing.image_url
            d.thumbnail_url = d.thumbnail_url or existing.thumbnail_url
            d.my_rating     = existing.my_rating
            d.my_comment    = existing.my_comment
            d.bgg_status    = existing.bgg_status
            result[d.bgg_id] = d
    except PermissionError:
        if on_status:
            on_status(
                f"Note: full details require an API token — imported {len(result)} games "
                "with basic info + images."
            )
    except Exception as exc:
        if on_status:
            on_status(f"Warning: could not fetch full details ({exc}). Using basic collection data.")

    return list(result.values())


def _parse_thing(item: ET.Element) -> GameDetails:
    bgg_id = int(item.get("id", "0"))
    is_expansion = item.get("type", "") == "boardgameexpansion"
    name = ""
    for n in item.findall("name"):
        if n.get("type") == "primary":
            name = _unescape(n.get("value", "")) or ""
            break
    year_el = item.find("yearpublished")
    image_el = item.find("image")
    thumb_el = item.find("thumbnail")
    desc_el = item.find("description")
    minp = item.find("minplayers")
    maxp = item.find("maxplayers")
    minpt = item.find("minplaytime")
    maxpt = item.find("maxplaytime")
    pt = item.find("playingtime")
    minage = item.find("minage")

    weight = None
    avg = None
    avg_el = item.find("./statistics/ratings/average")
    if avg_el is not None:
        avg = _f(avg_el.get("value"))
    weight_el = item.find("./statistics/ratings/averageweight")
    if weight_el is not None:
        weight = _f(weight_el.get("value"))

    categories: list[str] = []
    mechanics: list[str] = []
    designers: list[str] = []
    publishers: list[str] = []
    base_game_id: Optional[int] = None
    base_game_name: Optional[str] = None
    base_game_candidates: list[tuple[int, str]] = []
    for link in item.findall("link"):
        ltype = link.get("type", "")
        value = _unescape(link.get("value", "")) or ""
        if ltype == "boardgamecategory":
            categories.append(value)
        elif ltype == "boardgamemechanic":
            mechanics.append(value)
        elif ltype == "boardgamedesigner":
            designers.append(value)
        elif ltype == "boardgamepublisher":
            publishers.append(value)
        elif ltype == "boardgameexpansion" and link.get("inbound") == "true":
            # BGG marks the reverse relationship on an expansion's own /thing page with
            # inbound="true" — this item IS an expansion of that base game. An expansion can
            # have more than one of these (e.g. cross-linked to both a game and its Legacy
            # edition), so keep every one; base_game_id below is just the first, and the
            # caller (_save_games_to_db) picks the best match against the user's own library.
            bid = link.get("id")
            if bid:
                cid = _i(bid)
                if cid is not None:
                    base_game_candidates.append((cid, value))
                if base_game_id is None:
                    base_game_id = cid
                    base_game_name = value

    best_players = _best_players_from_poll(item)

    return GameDetails(
        bgg_id=bgg_id,
        name=name,
        year=_i(year_el.get("value")) if year_el is not None else None,
        image_url=(image_el.text or None) if image_el is not None else None,
        thumbnail_url=(thumb_el.text or None) if thumb_el is not None else None,
        min_players=_i(minp.get("value")) if minp is not None else None,
        max_players=_i(maxp.get("value")) if maxp is not None else None,
        min_playtime=_i(minpt.get("value")) if minpt is not None else None,
        max_playtime=_i(maxpt.get("value")) if maxpt is not None else None,
        playing_time=_i(pt.get("value")) if pt is not None else None,
        min_age=_i(minage.get("value")) if minage is not None else None,
        weight=weight,
        avg_rating=avg,
        description=_unescape((desc_el.text or "").strip()) if desc_el is not None and desc_el.text else None,
        categories=categories,
        mechanics=mechanics,
        designers=designers,
        publishers=publishers,
        best_players=best_players,
        is_expansion=is_expansion,
        base_game_id=base_game_id,
        base_game_name=base_game_name,
        base_game_candidates=base_game_candidates,
    )


def _best_players_from_poll(item: ET.Element) -> Optional[str]:
    """Return a comma-separated list of player counts the community rates 'Best'."""
    poll = item.find("./poll[@name='suggested_numplayers']")
    if poll is None:
        return None
    best_counts: list[tuple[int, str]] = []
    for results in poll.findall("results"):
        np = results.get("numplayers", "")
        best_votes = 0
        rec_votes = 0
        not_votes = 0
        for r in results.findall("result"):
            v = int(r.get("numvotes", "0"))
            if r.get("value") == "Best":
                best_votes = v
            elif r.get("value") == "Recommended":
                rec_votes = v
            elif r.get("value") == "Not Recommended":
                not_votes = v
        if best_votes > rec_votes and best_votes > not_votes and best_votes > 0:
            best_counts.append((best_votes, np))
    if not best_counts:
        return None
    best_counts.sort(reverse=True)
    return ", ".join(np for _, np in best_counts)


def fetch_things(
    ids: Iterable[int],
    *,
    token: Optional[str] = None,
    on_status: Optional[Callable[[str], None]] = None,
) -> list[GameDetails]:
    ids = [i for i in ids if i]
    if not ids:
        return []
    out: list[GameDetails] = []
    for start in range(0, len(ids), THING_BATCH):
        chunk = ids[start:start + THING_BATCH]
        if on_status:
            on_status(f"Fetching game details {start + 1}-{start + len(chunk)} of {len(ids)}...")
        url = f"{BASE}/thing?id={','.join(map(str, chunk))}&stats=1"
        root = _fetch_xml(url, token=token, on_status=on_status)
        for it in root.findall("item"):
            out.append(_parse_thing(it))
        time.sleep(0.5)  # be polite to BGG
    return out


def _search_raw(query: str, token: Optional[str]) -> list[tuple[int, str, Optional[int], bool]]:
    """BGG search → (bgg_id, name, year, is_expansion) in BGG's own order."""
    params = urllib.parse.urlencode({
        "query": query,
        "type": "boardgame,boardgameexpansion",
    })
    url = f"{BASE}/search?{params}"
    try:
        root = _fetch_xml(url, token=token)
    except Exception as exc:
        raise RuntimeError(f"BGG Search failed: {exc}") from exc

    out: list[tuple[int, str, Optional[int], bool]] = []
    for item in root.findall("item"):
        bgg_id = int(item.get("id", "0"))
        if not bgg_id:
            continue
        name = ""
        for n in item.findall("name"):
            if n.get("type") == "primary":
                name = _unescape(n.get("value", "").strip()) or ""
                break
        if not name:
            continue
        year_el = item.find("yearpublished")
        year = _i(year_el.get("value")) if year_el is not None else None
        out.append((bgg_id, name, year, item.get("type", "") == "boardgameexpansion"))
    return out


def _rank(query: str, rows):
    """Closest name first (a leading article is ignored), then newest. BGG's search returns neither
    relevance nor popularity, so plain newest-first buried a base game under its own expansions."""
    strip = lambda s: re.sub(r"^(?:the|an?)\s+", "", s, flags=re.I)
    q = strip(query.strip().lower())

    def rel(name: str) -> int:
        n = strip(name.lower())
        if n == q:
            return 0
        if n.startswith(q):
            return 1
        return 2 if q in n else 3
    return sorted(rows, key=lambda r: (rel(r[1]), -(r[2] or 0)))


def search_games(
    query: str,
    *,
    token: Optional[str] = None,
) -> list[tuple[int, str, Optional[int]]]:
    """Search BGG for board games matching *query*.

    BGG now requires a Bearer token even on the /search endpoint.

    Returns (bgg_id, name, year) tuples, closest name match first.
    """
    return [(i, n, y) for i, n, y, _ in _rank(query, _search_raw(query, token))]


_PROMO_RE = re.compile(r"\bpromos?\b|\bpromotional\b", re.I)
_EXPANSION_NAME_RE = re.compile(r"\bexpansion\b", re.I)
SECTION_TITLES = {"game": "Main games", "expansion": "Expansions", "promo": "Promos"}


def classify_result(name: str, is_expansion: bool = False) -> str:
    """'game', 'expansion' or 'promo'. BGG has no promo type, and its expansion type is unreliable
    (plenty of expansions come back typed as games), so the name is used too."""
    if _PROMO_RE.search(name):
        return "promo"
    if is_expansion or _EXPANSION_NAME_RE.search(name):
        return "expansion"
    return "game"


def search_games_grouped(
    query: str,
    *,
    token: Optional[str] = None,
) -> list[tuple[str, list[tuple[int, str, Optional[int]]]]]:
    """Search BGG and split the results into Main games, then Expansions, then Promos
    (empty sections left out). Within a section, closest name match first."""
    ranked = _rank(query, _search_raw(query, token))
    sections = []
    for kind in ("game", "expansion", "promo"):
        rows = [(i, n, y) for i, n, y, e in ranked if classify_result(n, e) == kind]
        if rows:
            sections.append((SECTION_TITLES[kind], rows))
    return sections


# ---------- BGG play history (read) ----------

def fetch_plays(
    username: str,
    *,
    token: Optional[str] = None,
    on_status: Optional[Callable[[str], None]] = None,
) -> list[dict]:
    """Fetch all plays logged by *username* on BGG.

    Paginates automatically (BGG returns 100 plays per page).
    Returns a list of dicts with keys:
        bgg_id, game_name, played_at (YYYY-MM-DD), quantity,
        player_names (comma-str), notes
    """
    plays: list[dict] = []
    page = 1
    while True:
        params = urllib.parse.urlencode({"username": username, "page": page})
        url = f"{BASE}/plays?{params}"
        if on_status:
            on_status(f"Fetching BGG plays page {page}…")
        try:
            root = _fetch_xml(url, token=token)
        except Exception as exc:
            raise RuntimeError(f"BGG plays fetch failed: {exc}") from exc

        items = root.findall("play")
        if not items:
            break
        for play in items:
            item_el = play.find("item")
            if item_el is None:
                continue
            bgg_id_str = item_el.get("objectid", "")
            try:
                bgg_id = int(bgg_id_str)
            except ValueError:
                continue
            game_name = _unescape(item_el.get("name", "")) or ""
            played_at = play.get("date", "")
            quantity  = int(play.get("quantity", "1") or "1")
            comments_el = play.find("comments")
            notes = _unescape((comments_el.text or "").strip()) if comments_el is not None else ""
            players_el = play.find("players")
            player_names = ""
            if players_el is not None:
                names = [
                    _unescape(p.get("name", "").strip())
                    for p in players_el.findall("player")
                    if p.get("name", "").strip()
                ]
                player_names = ", ".join(n for n in names if n)
            for _ in range(max(quantity, 1)):
                plays.append({
                    "bgg_id":       bgg_id,
                    "game_name":    game_name,
                    "played_at":    played_at,
                    "player_names": player_names,
                    "notes":        notes,
                })
        # If fewer than 100 items returned we've hit the last page
        if len(items) < 100:
            break
        page += 1
    return plays


# ---------- BGG play logging (write path) ----------

def _bgg_login(username: str, password: str):
    """POST credentials to BGG and return (CookieJar, opener) on success.

    BGG's login endpoint returns 200 on success, 400 on wrong credentials.
    The opener carries the session cookies for subsequent authenticated requests.

    NOTE: Do NOT add HTTPSHandler(context=...) to the opener — the custom SSL
    context causes certificate failures on Windows.  The default opener uses the
    OS certificate store which works correctly.
    """
    import json as _json
    import http.cookiejar

    jar = http.cookiejar.CookieJar()
    # Plain opener — no custom SSL handler so Windows cert store is used
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar),
    )
    payload = _json.dumps({
        "credentials": {"username": username, "password": password},
    }).encode()
    req = urllib.request.Request(
        "https://boardgamegeek.com/login/api/v1",
        data=payload,
        headers={
            "User-Agent":   BROWSER_UA,
            "Content-Type": "application/json",
            "Accept":       "application/json",
        },
        method="POST",
    )
    try:
        with opener.open(req, timeout=15) as resp:
            if resp.status == 200:
                return jar, opener
            # Any non-200 success (unlikely but safe)
            return None, None
    except urllib.error.HTTPError as e:
        if e.code == 400:
            raise ValueError("BGG login failed — username or password is incorrect.") from e
        raise RuntimeError(f"BGG login HTTP {e.code}") from e
    except Exception as exc:
        raise RuntimeError(f"BGG login failed: {exc}") from exc


def log_play_to_bgg(
    username: str,
    password: str,
    bgg_id: int,
    played_at: str,
    player_names: str = "",
    notes: str = "",
) -> tuple[bool, str]:
    """Log a play to the user's BGG profile.

    Authenticates with BGG then POSTs to geekplay.php.
    Returns (success: bool, message: str).
    """
    import json as _json

    jar, opener = _bgg_login(username, password)
    if jar is None:
        return False, "BGG login failed — check username/password in Settings."

    players = [p.strip() for p in player_names.split(",") if p.strip()]

    # Build form data
    data: dict[str, str] = {
        "objectid":   str(bgg_id),
        "objecttype": "thing",
        "action":     "save",
        "playdate":   played_at[:10],   # YYYY-MM-DD
        "quantity":   "1",
        "ajax":       "1",
        "comments":   notes,
    }
    for i, name in enumerate(players):
        data[f"players[{i}][name]"] = name
        data[f"players[{i}][username]"] = ""

    req = urllib.request.Request(
        "https://boardgamegeek.com/geekplay.php",
        data=urllib.parse.urlencode(data).encode(),
        headers={
            "User-Agent":      BROWSER_UA,
            "Content-Type":    "application/x-www-form-urlencoded",
            "X-Requested-With": "XMLHttpRequest",
            "Referer":         f"https://boardgamegeek.com/boardgame/{bgg_id}",
        },
        method="POST",
    )
    try:
        with opener.open(req, timeout=15) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            result = _json.loads(body)
            play_id = result.get("playid")
            if play_id:
                return True, f"Logged to BGG (play #{play_id})"
            # BGG may return errors list
            errors = result.get("error") or result.get("errors") or "unknown error"
            return False, f"BGG rejected the play: {errors}"
    except Exception as exc:
        return False, f"BGG play log failed: {exc}"


# ---------- CSV import (the no-token path) ----------

def _pick(row: dict[str, str], *names: str) -> Optional[str]:
    """Return the first non-empty value among the given column names."""
    for n in names:
        v = row.get(n)
        if v is not None and v != "":
            return v
    return None


def _maybe_protocol(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    if url.startswith("//"):
        return "https:" + url
    return url


def import_collection_csv(csv_path: Path) -> list[GameDetails]:
    """Parse a BGG 'Export collection' CSV file and return GameDetails for every
    row. The export's column set varies by year; we look up fields by several
    possible header names. Owned, want-to-buy, wishlist, etc. are all imported
    — the user chose what to include when they exported.
    """
    games: list[GameDetails] = []
    csv_seen: dict[int, int] = {}
    csv_flags: dict[int, dict] = {}
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            obj_id = _pick(row, "objectid", "objectID", "id")
            if not obj_id:
                continue
            try:
                bgg_id = int(obj_id)
            except ValueError:
                continue

            name = _pick(row, "objectname", "name", "originalname") or f"#{bgg_id}"
            year = _i(_pick(row, "yearpublished", "year_published", "year", "originalyear"))
            image_url = _maybe_protocol(_pick(row, "image"))
            thumb_url = _maybe_protocol(_pick(row, "thumbnail"))
            min_players = _i(_pick(row, "minplayers", "min_players"))
            max_players = _i(_pick(row, "maxplayers", "max_players"))
            playing_time = _i(_pick(row, "playingtime", "playing_time"))
            min_playtime = _i(_pick(row, "minplaytime", "min_playtime"))
            max_playtime = _i(_pick(row, "maxplaytime", "max_playtime"))
            min_age = _i(_pick(row, "minage", "min_age"))
            weight = _f(_pick(row, "avgweight", "weight"))
            avg_rating = _f(_pick(row, "average", "baverage", "avg_rating"))

            details = GameDetails(
                bgg_id=bgg_id,
                name=name,
                year=year,
                image_url=image_url,
                thumbnail_url=thumb_url,
                min_players=min_players,
                max_players=max_players,
                min_playtime=min_playtime,
                max_playtime=max_playtime,
                playing_time=playing_time,
                min_age=min_age,
                weight=weight,
                avg_rating=avg_rating,
            )
            details.my_rating = _f(_pick(row, "rating"))
            details.my_comment = _pick(row, "comment")
            # BGG's CSV export has one 0/1 column per status flag (own, fortrade, etc.)
            row_flags = {f: row.get(f) == "1" for f in _REAL_STATUS_FLAGS}
            has_status_cols = any(f in row for f in _REAL_STATUS_FLAGS)
            if bgg_id in csv_seen:
                # Same objectid on several rows: OR the flags (own wins).
                mf = csv_flags[bgg_id]
                for k in _REAL_STATUS_FLAGS:
                    mf[k] = mf[k] or row_flags[k]
                if has_status_cols:
                    games[csv_seen[bgg_id]].bgg_status = resolve_collection_row_status(mf)
                continue
            csv_seen[bgg_id] = len(games)
            csv_flags[bgg_id] = dict(row_flags)
            # A row exists but no checkbox is set -> "incollection" (not owned).
            # A CSV with no status columns at all keeps the legacy None.
            details.bgg_status = (resolve_collection_row_status(row_flags)
                                  if has_status_cols else None)
            games.append(details)
    return games


@dataclass
class PageData:
    """Data scraped from a BGG game page (no API token required)."""
    image_url: Optional[str] = None
    best_players: Optional[str] = None   # e.g. "3", "3-4", "2, 4"


def get_bgg_page_data(bgg_id: int, *, timeout: int = 15) -> PageData:
    """Scrape a BGG game page and return box-art URL + community best-at data.

    BGG game pages are publicly accessible without an API token.
    Both pieces of data come from a single HTTP request.
    """
    page_url = f"https://boardgamegeek.com/boardgame/{bgg_id}"
    try:
        req = urllib.request.Request(page_url, headers={
            "User-Agent":      BROWSER_UA,
            "Accept":          "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.5",
        })
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as resp:
            html = resp.read(200000).decode("utf-8", errors="ignore")
    except Exception as exc:
        raise RuntimeError(f"Could not fetch BGG page for #{bgg_id}: {exc}") from exc

    result = PageData()

    # ---- box-art image URL ----
    # __itemrep is the portrait box-art thumbnail (~246x300).
    m = re.search(
        r"https://cf\.geekdo-images\.com/[^\s\"'<>]+__itemrep[^\s\"'<>]+",
        html,
    )
    if m:
        result.image_url = m.group(0)
    else:
        # Fall back to og:image (landscape crop).
        for pat in (
            r'property=[^>]*og:image[^>]*content="([^"]+)"',
            r'content="([^"]+)"[^>]*property=[^>]*og:image',
        ):
            m = re.search(pat, html)
            if m:
                url = m.group(1)
                result.image_url = url if url.startswith("http") else ("https:" + url)
                break

    # ---- best-at player count from GEEK.geekitemPreload JSON ----
    # BGG embeds  item.polls.userplayers.best  as [{min, max}, …] in the page.
    # We use brace-counting to extract the full (large) JSON object reliably.
    m = re.search(r"GEEK\.geekitemPreload\s*=\s*(\{)", html)
    if m:
        try:
            import json as _json
            start = m.start(1)
            depth = 0
            raw_json = ""
            for i, ch in enumerate(html[start:], start):
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        raw_json = html[start : i + 1]
                        break
            preload = _json.loads(raw_json) if raw_json else {}
            best_list = (
                preload.get("item", preload)   # data lives under "item" key
                       .get("polls", {})
                       .get("userplayers", {})
                       .get("best", [])
            )
            parts: list[str] = []
            for entry in best_list:
                lo = entry.get("min")
                hi = entry.get("max")
                if lo is None:
                    continue
                if hi is None or hi == lo:
                    parts.append(str(lo))
                else:
                    parts.append(f"{lo}-{hi}")
            if parts:
                result.best_players = ", ".join(parts)
        except Exception:
            pass

    return result


def get_image_url_from_api(bgg_id: int) -> Optional[str]:
    """Fetch an image URL for a game via the BGG XML API.

    The /thing endpoint is public — no Bearer token required.
    Returns the full image URL, or None if unavailable.
    """
    url = f"{BASE}/thing?id={bgg_id}"
    try:
        status, body = _http_get(url)
        if status != 200:
            return None
        root = ET.fromstring(body)
        item = root.find("item")
        if item is None:
            return None
        for tag in ("image", "thumbnail"):
            el = item.find(tag)
            if el is not None and el.text and el.text.strip():
                return _maybe_protocol(el.text.strip())
    except Exception:
        pass
    return None


def fetch_game_details_from_page(bgg_id: int, *, fallback_name: str = "") -> Optional[GameDetails]:
    """Scrape full game details from a BGG game page without any API token.

    BGG embeds all game data as a JSON blob (GEEK.geekitemPreload) in every
    public game page.  This single request returns name, year, player counts,
    playtime, weight, description, categories, mechanics, designers, publishers,
    best-players, and an image URL — everything the XML API provides.
    Returns None on any error so callers can fall back gracefully.
    """
    import json as _json
    import html as _html

    page_url = f"https://boardgamegeek.com/boardgame/{bgg_id}"
    try:
        req = urllib.request.Request(page_url, headers={
            "User-Agent":      BROWSER_UA,
            "Accept":          "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.5",
        })
        with urllib.request.urlopen(req, timeout=20, context=_ssl_ctx()) as resp:
            html_text = resp.read(500_000).decode("utf-8", errors="ignore")
    except Exception:
        return None

    # Extract the embedded JSON blob via brace-counting
    m = re.search(r"GEEK\.geekitemPreload\s*=\s*(\{)", html_text)
    if not m:
        return None
    try:
        start = m.start(1)
        depth = 0
        raw_json = ""
        for i, ch in enumerate(html_text[start:], start):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    raw_json = html_text[start: i + 1]
                    break
        if not raw_json:
            return None
        preload = _json.loads(raw_json)
        item = preload.get("item", preload)

        # ── basic fields ──────────────────────────────────────────────────────
        g_name = _unescape(item.get("name")) or fallback_name or f"#{bgg_id}"
        g_year = item.get("yearpublished")
        g_min_players  = item.get("minplayers")
        g_max_players  = item.get("maxplayers")
        g_min_playtime = item.get("minplaytime")
        g_max_playtime = item.get("maxplaytime")
        g_playing_time = item.get("playingtime")
        g_min_age      = item.get("minage")

        # Description: strip HTML tags and unescape HTML entities
        raw_desc = item.get("description") or ""
        raw_desc = re.sub(r"<[^>]+>", "", raw_desc).strip()
        g_description = _unescape(raw_desc) or None

        # Expansion flag
        is_expansion = item.get("type", "boardgame") == "boardgameexpansion"

        # ── stats ─────────────────────────────────────────────────────────────
        stats = item.get("stats") or {}
        g_avg_rating = stats.get("average")
        g_weight     = stats.get("averageweight")

        # ── links (categories / mechanics / designers / publishers) ───────────
        links = item.get("links") or {}
        def _names(key):
            return [x.get("name", "") for x in links.get(key, []) if x.get("name")]
        g_categories = _names("boardgamecategory")
        g_mechanics  = _names("boardgamemechanic")
        g_designers  = _names("boardgamedesigner")
        g_publishers = _names("boardgamepublisher")

        # Base game this is an expansion of, if any (mirrors _parse_thing's XML "inbound"
        # link handling — see the comment there, including why every candidate is kept, not
        # just the first. Field names in this page-scraped JSON blob are unverified from this
        # environment).
        g_base_game_id: Optional[int] = None
        g_base_game_name: Optional[str] = None
        g_base_game_candidates: list[tuple[int, str]] = []
        for x in links.get("boardgameexpansion", []):
            if x.get("inbound") and x.get("id"):
                try:
                    cid = int(x["id"])
                except (TypeError, ValueError):
                    continue
                cname = _unescape(x.get("name", "")) or ""
                g_base_game_candidates.append((cid, cname))
                if g_base_game_id is None:
                    g_base_game_id = cid
                    g_base_game_name = cname

        # ── best-players from poll ────────────────────────────────────────────
        best_list = (item.get("polls") or {}).get("userplayers", {}).get("best", [])
        parts: list[str] = []
        for entry in best_list:
            lo, hi = entry.get("min"), entry.get("max")
            if lo is None:
                continue
            parts.append(str(lo) if (hi is None or hi == lo) else f"{lo}-{hi}")
        g_best_players = ", ".join(parts) or None

        # ── image URL ─────────────────────────────────────────────────────────
        images = item.get("images") or {}
        g_image_url: Optional[str] = None
        for key in ("square200", "previewthumb", "thumb", "medium", "large"):
            raw = images.get(key)
            if raw:
                g_image_url = raw if raw.startswith("http") else "https:" + raw
                break
        if not g_image_url:
            m2 = re.search(
                r"https://cf\.geekdo-images\.com/[^\s\"'<>]+__itemrep[^\s\"'<>]+",
                html_text,
            )
            if m2:
                g_image_url = m2.group(0)

        def _int(v):
            try:
                return int(v) if v is not None else None
            except (TypeError, ValueError):
                return None

        def _float(v):
            try:
                return float(v) if v is not None else None
            except (TypeError, ValueError):
                return None

        return GameDetails(
            bgg_id=bgg_id,
            name=g_name,
            year=_int(g_year),
            min_players=_int(g_min_players),
            max_players=_int(g_max_players),
            min_playtime=_int(g_min_playtime),
            max_playtime=_int(g_max_playtime),
            playing_time=_int(g_playing_time),
            min_age=_int(g_min_age),
            description=g_description,
            avg_rating=_float(g_avg_rating),
            weight=_float(g_weight),
            categories=g_categories,
            mechanics=g_mechanics,
            designers=g_designers,
            publishers=g_publishers,
            best_players=g_best_players,
            image_url=g_image_url,
            is_expansion=is_expansion,
            base_game_id=g_base_game_id,
            base_game_name=g_base_game_name,
            base_game_candidates=g_base_game_candidates,
        )
    except Exception:
        return None


# Keep old name as a thin alias so existing call-sites still work.
def get_bgg_image_url(bgg_id: int, *, timeout: int = 15) -> Optional[str]:
    return get_bgg_page_data(bgg_id, timeout=timeout).image_url


def download_image(url: str, dest: Path, *, timeout: int = 30) -> Path:
    """Download an image to dest. Returns dest."""
    if not url:
        raise ValueError("No URL provided")
    if url.startswith("//"):
        url = "https:" + url
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as resp, \
            open(dest, "wb") as f:
        f.write(resp.read())
    return dest


if __name__ == "__main__":
    import sys

    def log(msg: str) -> None:
        print(msg, file=sys.stderr)

    user = sys.argv[1] if len(sys.argv) > 1 else "Ballewcifer"
    coll = fetch_collection(user, on_status=log)
    print(f"Got {len(coll)} owned items.")
    for entry in coll[:5]:
        print(f"  {entry.bgg_id}: {entry.name} ({entry.year})")
