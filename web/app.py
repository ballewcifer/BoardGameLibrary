"""Board Game Library — Flask web app.

Reuses db.py, bgg.py, config.py, and paths.py from the parent directory.
Run with:  python web/app.py
Then open  http://localhost:5000  on any device on the same Wi-Fi.
"""
from __future__ import annotations

import json
import random
import sys
import threading
from datetime import datetime
from pathlib import Path

# ── Pull in the shared library modules ────────────────────────────────────────
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db
import bgg as _bgg
import config as _config
from paths import IMAGES_DIR

from flask import (
    Flask, render_template, request, redirect, url_for,
    flash, jsonify, send_file, abort, Response,
)

app = Flask(__name__)
app.secret_key = "bgl-flask-secret-2025"

# ── Ensure the database is ready ──────────────────────────────────────────────
db.init_db()
# Backfill an existing single-collection library into one named collection
with db.connect() as _c:
    _u = _config.load().get("bgg_username", "")
    db.ensure_collection_migration(_c, default_username=_u, default_name=_u or "My Collection")
    # One-time: the old claimed_member_id (a Friend) becomes claimed_bgg_username.
    _s = _config.load()
    if db.migrate_claimed_member(_c, _s):
        _config.save(_s)

# ── Background sync state ─────────────────────────────────────────────────────
_sync_lock   = threading.Lock()
_sync_status = {"running": False, "message": "Idle", "error": None, "left_count": 0}


# ═══════════════════════════════════════════════════════════════════════════════
# Helper
# ═══════════════════════════════════════════════════════════════════════════════

def _settings():
    return _config.load()


def _row_to_dict(row):
    """Convert sqlite3.Row → plain dict (safe to pass to jsonify / templates)."""
    if row is None:
        return None
    return dict(zip(row.keys(), tuple(row)))


@app.template_filter("usdate")
def _usdate(iso):
    """Format an ISO date/timestamp for display as US-style MM/DD/YYYY, no time."""
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).strftime("%m/%d/%Y")
    except ValueError:
        return iso


# ═══════════════════════════════════════════════════════════════════════════════
# Image serving
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/img/<int(signed=True):bgg_id>")
def game_image(bgg_id):
    with db.connect() as c:
        game = db.get_game(c, bgg_id)
    if game and game["image_path"] and Path(game["image_path"]).exists():
        return send_file(game["image_path"])
    abort(404)


# ═══════════════════════════════════════════════════════════════════════════════
# Dashboard
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/")
def dashboard():
    with db.connect() as c:
        summary     = db.stats_summary(c)
        checked_out = db.currently_checked_out(c)
        recent      = [_row_to_dict(r) for r in db.recent_plays(c, limit=8)]
        top_games   = [_row_to_dict(r) for r in db.top_games_by_plays(c, limit=5)]
        top_wins    = [_row_to_dict(r) for r in db.top_winners(c, limit=5)]
        checked_out = [_row_to_dict(r) for r in checked_out]

    today = datetime.now().date().isoformat()
    for loan in checked_out:
        loan["overdue"] = bool(loan.get("due_date") and loan["due_date"] < today)

    left_bgg = _left_bgg_games() if _sync_status.get("left_count") else []
    return render_template("dashboard.html",
                           left_bgg=left_bgg,
                           summary=summary,
                           checked_out=checked_out,
                           recent=recent,
                           top_games=top_games,
                           top_wins=top_wins,
                           today=today)


# ═══════════════════════════════════════════════════════════════════════════════
# Games
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/games")
def games():
    q          = request.args.get("q", "").strip()
    tag_filter = request.args.get("tag", "")
    status     = request.args.get("status", "all")   # all | available | out | favs
    coop       = request.args.get("coop", "any")     # any | coop | competitive
    # Multi-select: any combination of "owned" + a bgg.STATUS_FLAGS value, or
    # just ["all"] (the default, so newly synced wishlist / for-trade items
    # aren't hidden). Repeated query params (?bstatus=wishlist&bstatus=fortrade)
    # carry the selection; db.list_games()/count_games() combine them (see
    # db._status_where()).
    bstatuses  = request.args.getlist("bstatus") or ["all"]
    show_exp   = request.args.get("exp", "") == "1"
    unplayed   = request.args.get("unplayed", "") == "1"   # owned + marked "not played yet"
    collection = request.args.get("collection", "all")
    compare    = request.args.get("compare", "off")          # off | shared | only | diff
    compare_other_raw = request.args.get("compare_other", "")

    with db.connect() as c:
        rows      = db.list_games(c, search=q, status=bstatuses)
        total_games_unfiltered = db.count_games(c, status="all")
        open_loans = {r["game_id"]: _row_to_dict(r)
                      for r in db.currently_checked_out(c)}
        play_cts   = db.play_counts(c)
        all_tags   = db.all_tags(c)
        collections = [_row_to_dict(r) for r in db.list_collections(c) if r["game_count"] > 0]
        gc_map     = db.game_collection_map(c)
        owner_labels = db.game_owner_labels(c)
        members    = [_row_to_dict(r) for r in db.list_users(c)]

    member_name = {u["id"]: f"{u['first_name']} {u['last_name']}".strip() for u in members}
    for col in collections:
        col["owner_name"] = member_name.get(col.get("owner_user_id"))

    coll_ids = {col["id"] for col in collections}
    multi = len(collections) >= 2

    def _to_cid(v):
        try:
            cid = int(v)
        except (TypeError, ValueError):
            return None
        return cid if cid in coll_ids else None

    active_cid = None if collection in ("", "all") else _to_cid(collection)
    other_cid  = _to_cid(compare_other_raw)
    if not multi:
        active_cid, compare, other_cid = None, "off", None
    elif compare in ("only", "diff") and active_cid is None and collections:
        active_cid = collections[0]["id"]   # these modes need a specific library

    games_list = []
    for g in rows:
        gd = _row_to_dict(g)
        gd["play_count"] = play_cts.get(g["bgg_id"], 0)
        gd["loan"]       = open_loans.get(g["bgg_id"])
        gd["owners"]     = owner_labels.get(g["bgg_id"], [])

        if not show_exp and g["is_expansion"]:
            continue
        if tag_filter:
            tags = [t.strip() for t in (g["tags"] or "").split(",") if t.strip()]
            if tag_filter not in tags:
                continue
        # Only owned games are ever loanable, so only they can be "Available".
        if status == "available" and (g["own"] != 1 or g["bgg_id"] in open_loans):
            continue
        if status == "out" and g["bgg_id"] not in open_loans:
            continue
        if status == "favs" and not g["is_favorite"]:
            continue
        if coop == "coop" and g["is_cooperative"] != 1:
            continue
        if coop == "competitive" and g["is_cooperative"] != 0:
            continue
        if unplayed and not (g["own"] == 1 and g["is_unplayed"]):
            continue

        # collection tab / comparison filter
        if multi:
            member = gc_map.get(g["bgg_id"], set())
            if compare == "shared":
                if not coll_ids <= member:
                    continue
            elif compare == "only":
                if active_cid is None or member != {active_cid}:
                    continue
            elif compare == "diff":
                if active_cid is not None and other_cid is not None \
                        and not (active_cid in member and other_cid not in member):
                    continue
            elif active_cid is not None and active_cid not in member:
                continue

        games_list.append(gd)

    return render_template("games.html",
                           games=games_list,
                           q=q,
                           tag_filter=tag_filter,
                           status=status,
                           coop=coop,
                           bstatuses=bstatuses,
                           bgg_status_labels=_bgg.STATUS_LABELS,
                           bgg_status_flags=_bgg.STATUS_FLAGS,
                           bgg_status_colors=_bgg.STATUS_COLORS,
                           show_exp=show_exp,
                           unplayed=unplayed,
                           all_tags=all_tags,
                           collections=collections,
                           members=members,
                           multi=multi,
                           active_collection=active_cid,
                           compare=compare,
                           compare_other=other_cid,
                           total_games_unfiltered=total_games_unfiltered)


@app.route("/collections/claim", methods=["POST"])
def claim_collection():
    """Claim a collection for a member (or release it with user_id empty)."""
    cid = request.form.get("collection_id", type=int)
    uid = request.form.get("user_id", type=int)   # None/0 → release
    if not cid:
        flash("No collection selected.", "error")
        return redirect(url_for("games"))
    with db.connect() as c:
        db.claim_collection(c, cid, uid or None)
    flash("Collection ownership updated.", "success")
    return redirect(url_for("games"))


@app.route("/api/random_game")
def api_random_game():
    """Return a random game matching the given criteria, or {game: null}."""
    players    = request.args.get("players", "Any")
    max_time   = request.args.get("max_time", "Any")     # 30|60|90|120|Any
    complexity = request.args.get("complexity", "Any")   # light|medium|heavy|Any
    coop       = request.args.get("coop", "Any")         # coop|competitive|Any
    available  = request.args.get("available", "1") == "1"
    unplayed_only = request.args.get("unplayed", "0") == "1"   # only "not played yet" games
    collection = request.args.get("collection", "all")

    with db.connect() as c:
        rows        = db.list_games(c)
        open_loans  = {r["game_id"] for r in db.currently_checked_out(c)}
        collections = [r for r in db.list_collections(c) if r["game_count"] > 0]
        gc_map      = db.game_collection_map(c)

    coll_ids = {col["id"] for col in collections}
    multi    = len(collections) >= 2
    try:
        active_cid = int(collection) if collection not in ("", "all") else None
    except ValueError:
        active_cid = None
    if active_cid not in coll_ids:
        active_cid = None

    def matches(g) -> bool:
        if db.is_expansion_or_promo(g["name"], g["is_expansion"]):
            return False
        if available and g["bgg_id"] in open_loans:
            return False
        if unplayed_only and not (g["own"] == 1 and g["is_unplayed"]):
            return False
        if multi and active_cid is not None \
                and active_cid not in gc_map.get(g["bgg_id"], set()):
            return False
        if players != "Any":
            mn, mx = g["min_players"], g["max_players"]
            if players == "8+":
                if not mx or mx < 8:
                    return False
            else:
                n = int(players)
                lo = mn if mn else 1
                hi = mx if mx else mn
                if not hi or not (lo <= n <= hi):
                    return False
        if max_time != "Any":
            lim = int(max_time)
            pt = g["playing_time"] or g["max_playtime"] or g["min_playtime"]
            if pt is None or pt > lim:
                return False
        if complexity != "Any":
            w = g["weight"]
            if w is None:
                return False
            if complexity == "light"  and not (1.0 <= w <= 2.0):
                return False
            if complexity == "medium" and not (2.0 < w <= 3.0):
                return False
            if complexity == "heavy"  and not (w > 3.0):
                return False
        if coop == "coop" and g["is_cooperative"] != 1:
            return False
        if coop == "competitive" and g["is_cooperative"] != 0:
            return False
        return True

    pool = [g for g in rows if matches(g)]
    if not pool:
        return jsonify({"game": None})
    g  = random.choice(pool)
    gd = _row_to_dict(g)
    gd["checked_out"] = g["bgg_id"] in open_loans
    return jsonify({"game": gd})


@app.route("/collections/clear", methods=["POST"])
def clear_collections():
    """Clear the selected collections; games kept only by them are deleted."""
    ids = [int(i) for i in request.form.getlist("collection_ids") if i.isdigit()]
    if not ids:
        flash("No collections selected.", "error")
        return redirect(url_for("games"))
    with db.connect() as c:
        # Collections synced from BGG are looked up (and recreated if
        # missing) by username -- clearing one without also forgetting its
        # username would have the next sync silently bring it right back.
        placeholders = ",".join("?" * len(ids))
        cleared_usernames = [r["bgg_username"] for r in c.execute(
            f"SELECT bgg_username FROM collections WHERE id IN ({placeholders})", ids)]
        deleted = db.clear_collections(c, ids)
        s = _config.load()
        changed = False
        # If the device's claimed collection was just cleared, drop the claim
        # so a new collection can be claimed.
        if db.reset_claim_if_cleared(s, cleared_usernames):
            changed = True
        username = s.get("bgg_username")
        if username and username in cleared_usernames:
            s["bgg_username"] = ""
            changed = True
        if changed:
            _config.save(s)
    for gid in deleted:
        for p in IMAGES_DIR.glob(f"{gid}.*"):
            try:
                p.unlink()
            except OSError:
                pass
    flash(f"Cleared {len(ids)} collection{'s' if len(ids) != 1 else ''}; "
          f"deleted {len(deleted)} game{'s' if len(deleted) != 1 else ''}.", "success")
    return redirect(url_for("games"))


@app.route("/games/<int(signed=True):bgg_id>")
def game_detail(bgg_id):
    with db.connect() as c:
        game = _row_to_dict(db.get_game(c, bgg_id))
        if not game:
            abort(404)
        loan      = _row_to_dict(db.open_loan_for_game(c, bgg_id))
        plays     = [_row_to_dict(r) for r in db.list_plays(c, game_id=bgg_id)]
        stats     = db.game_play_stats(c, bgg_id)
        ps_n, ps_first, ps_last = db.play_summary(c, bgg_id)
        play_summary = {
            "count": ps_n, "first": ps_first, "last": ps_last,
            "recent": plays[:10],           # list_plays is newest first
            "earlier": max(0, len(plays) - 10),
        }
        # Only members allowed to borrow this game (owners of a claimed
        # collection that contains it, plus members who claimed nothing).
        allowed   = db.members_allowed_to_checkout(c, bgg_id)
        users     = [_row_to_dict(r) for r in db.list_users(c) if r["id"] in allowed]
        # If this device has claimed its synced collection as its own, only
        # games in that collection may be checked out here.
        claimed = _config.load().get("claimed_bgg_username")
        can_checkout_here = (not claimed) or db.game_in_username_collection(c, claimed, bgg_id)
        base_game = _row_to_dict(db.get_game(c, game["base_game_id"])) if game.get("base_game_id") else None
        owned_expansions = [_row_to_dict(r) for r in db.list_expansions_of(c, bgg_id)]
        game["owners"] = db.game_owner_labels(c).get(bgg_id, [])

    today = datetime.now().date().isoformat()
    if loan:
        loan["overdue"] = bool(loan.get("due_date") and loan["due_date"] < today)

    return render_template("game_detail.html",
                           game=game,
                           loan=loan,
                           plays=plays,
                           stats=stats,
                           play_summary=play_summary,
                           users=users,
                           can_checkout_here=can_checkout_here,
                           today=today,
                           base_game=base_game,
                           owned_expansions=owned_expansions,
                           bgg_status_labels=_bgg.STATUS_LABELS,
                           bgg_status_flags=_bgg.STATUS_FLAGS,
                           bgg_status_colors=_bgg.STATUS_COLORS)


# ── Checkout ──────────────────────────────────────────────────────────────────

@app.route("/games/<int(signed=True):bgg_id>/checkout", methods=["POST"])
def checkout(bgg_id):
    name     = request.form.get("friend_name", "").strip()
    due_date = request.form.get("due_date", "").strip() or None
    notes    = request.form.get("notes", "").strip()
    if not name:
        flash("Please select or type a friend.", "error")
        return redirect(url_for("game_detail", bgg_id=bgg_id))
    try:
        with db.connect() as c:
            game = db.get_game(c, bgg_id)
            if not game or game["own"] != 1:
                flash("Only games you own can be checked out.", "error")
                return redirect(url_for("game_detail", bgg_id=bgg_id))
            claimed = _config.load().get("claimed_bgg_username")
            if claimed and not db.game_in_username_collection(c, claimed, bgg_id):
                flash("This game isn't in your claimed collection, so it can't be "
                      "checked out here.", "error")
                return redirect(url_for("game_detail", bgg_id=bgg_id))
            # New name, not a current friend — auto-create them, same as
            # logging a play with a new player name does.
            db.ensure_players_as_members(c, name)
            match = next(
                (u for u in db.list_users(c)
                 if f"{u['first_name']} {u['last_name']}".strip().casefold() == name.casefold()),
                None)
            user_id = match["id"]
            if not db.user_can_checkout(c, user_id, bgg_id):
                flash("That friend has claimed a collection and can only check out "
                      "games from it.", "error")
                return redirect(url_for("game_detail", bgg_id=bgg_id))
            db.check_out(c, bgg_id, user_id, notes=notes, due_date=due_date)
        flash("Checked out successfully.", "success")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(request.referrer or url_for("games"))


@app.route("/games/<int(signed=True):bgg_id>/checkin", methods=["POST"])
def checkin(bgg_id):
    try:
        with db.connect() as c:
            db.check_in(c, bgg_id)
        flash("Checked in successfully.", "success")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(request.referrer or url_for("games"))


# ── Favorite / tag ────────────────────────────────────────────────────────────

@app.route("/games/<int(signed=True):bgg_id>/favorite", methods=["POST"])
def toggle_favorite(bgg_id):
    with db.connect() as c:
        game = db.get_game(c, bgg_id)
        if game:
            db.set_favorite(c, bgg_id, not bool(game["is_favorite"]))
    return redirect(request.referrer or url_for("games"))


@app.route("/games/<int(signed=True):bgg_id>/update", methods=["POST"])
def update_game(bgg_id):
    best_players = request.form.get("best_players", "").strip() or None
    has_insert   = 1 if request.form.get("has_insert") else 0
    my_rating_s  = request.form.get("my_rating", "").strip()
    try:
        my_rating = int(my_rating_s) if my_rating_s else None
    except ValueError:
        my_rating = None
    tags       = request.form.get("tags", "").strip()
    my_comment = request.form.get("my_comment", "").strip() or None
    coop       = {"coop": 1, "competitive": 0}.get(request.form.get("is_cooperative", ""))
    status     = request.form.get("bgg_status", "own") or None     # "" = No status
    if status is not None and status not in _bgg.STATUS_FLAGS:
        status = "own"
    own = 1 if status == "own" else 0
    with db.connect() as c:
        c.execute(
            "UPDATE games SET best_players=?, my_rating=?, my_comment=?, is_cooperative=?, "
            "bgg_status=?, own=? WHERE bgg_id=?",
            (best_players, my_rating, my_comment, coop, status, own, bgg_id),
        )
        db.set_tags(c, bgg_id, tags)
        db.set_insert(c, bgg_id, bool(has_insert))
        # The checkbox is only rendered for an owned game with no plays; the
        # hidden marker tells us it was on the form (an unchecked box sends
        # nothing). db.set_unplayed enforces the same rule server-side.
        if request.form.get("unplayed_present"):
            db.set_unplayed(c, [bgg_id], bool(request.form.get("is_unplayed")))
    flash("Game updated.", "success")
    return redirect(url_for("game_detail", bgg_id=bgg_id))


@app.route("/games/bulk_update", methods=["POST"])
def bulk_update_games():
    bgg_ids = request.form.getlist("bgg_ids", type=int)
    if request.form.get("unplayed") in ("1", "0"):
        # Mark / clear "not played yet" on the selection. Marking skips games
        # that aren't owned or already have a logged play.
        value = request.form.get("unplayed") == "1"
        if bgg_ids:
            with db.connect() as c:
                changed, skipped = db.set_unplayed(c, bgg_ids, value)
            if not value:
                flash(f"Cleared the mark on {changed} game{'s' if changed != 1 else ''}.", "success")
            elif changed == 0:
                flash(db.UNPLAYED_NONE_ELIGIBLE, "error")
            else:
                msg = f"Marked {changed} game{'s' if changed != 1 else ''} as not played yet."
                if skipped:
                    msg += (f" Skipped {skipped} (games with a logged play, and games "
                            f"you don't own, can't be marked).")
                flash(msg, "success")
        return redirect(request.referrer or url_for("games"))
    has_insert = request.form.get("has_insert") == "1"
    if bgg_ids:
        with db.connect() as c:
            for bgg_id in bgg_ids:
                db.set_insert(c, bgg_id, has_insert)
        verb = "Marked" if has_insert else "Cleared 3D insert on"
        flash(f"{verb} {len(bgg_ids)} game{'s' if len(bgg_ids) != 1 else ''}.", "success")
    return redirect(request.referrer or url_for("games"))


# ═══════════════════════════════════════════════════════════════════════════════
# Members
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/members")
def members():
    with db.connect() as c:
        users    = [_row_to_dict(r) for r in db.list_users(c)]
        open_map = {}
        for loan in db.currently_checked_out(c):
            uid = loan["user_id"] if "user_id" in loan.keys() else None
            if uid:
                open_map.setdefault(uid, []).append(loan["game_name"])
    return render_template("members.html", users=users, open_map=open_map)


@app.route("/members/add", methods=["POST"])
def add_member():
    first = request.form.get("first_name", "").strip()
    last  = request.form.get("last_name",  "").strip()
    bgg   = request.form.get("bgg_username", "").strip()
    with db.connect() as c:
        error = db.validate_friend(c, first, last)
        if error:
            flash(error, "error")
            return redirect(url_for("members"))
        db.add_user(c, first, last, bgg)
    flash(f"Added {first} {last}.", "success")
    return redirect(url_for("members"))


@app.route("/members/<int:user_id>/edit", methods=["POST"])
def edit_member(user_id):
    first = request.form.get("first_name", "").strip()
    last  = request.form.get("last_name",  "").strip()
    bgg   = request.form.get("bgg_username", "").strip()
    with db.connect() as c:
        if c.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is None:
            flash("That friend no longer exists.", "error")
            return redirect(url_for("members"))
        error = db.validate_friend(c, first, last, exclude_id=user_id)
        if error:
            flash(error, "error")
            return redirect(url_for("members"))
        db.update_user(c, user_id, first, last, bgg)
    flash(f"Updated {first} {last}.", "success")
    return redirect(url_for("members"))


@app.route("/members/<int:user_id>/delete", methods=["POST"])
def delete_member(user_id):
    with db.connect() as c:
        db.delete_user(c, user_id)
    flash("Friend removed.", "success")
    return redirect(url_for("members"))


# ═══════════════════════════════════════════════════════════════════════════════
# Checkout history
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/history")
def history():
    user_id  = request.args.get("user_id", type=int)
    game_id  = request.args.get("game_id",  type=int)
    status   = request.args.get("status", "all")    # all | active | returned
    mode     = request.args.get("mode", "checkouts")  # checkouts | plays

    with db.connect() as c:
        rows  = [_row_to_dict(r) for r in db.loan_history(c, game_id=game_id, user_id=user_id)]
        users = [_row_to_dict(r) for r in db.list_users(c)]
        plays = [_row_to_dict(r) for r in db.list_plays(c)]

    today = datetime.now().date().isoformat()
    for r in rows:
        r["overdue"] = bool(
            r.get("due_date") and not r.get("returned_at") and r["due_date"] < today
        )

    if status == "active":
        rows = [r for r in rows if not r.get("returned_at")]
    elif status == "returned":
        rows = [r for r in rows if r.get("returned_at")]

    return render_template("history.html",
                           rows=rows,
                           users=users,
                           plays=plays,
                           status=status,
                           mode=mode,
                           filter_user=user_id,
                           today=today)


@app.route("/history/<int:loan_id>/edit", methods=["POST"])
def edit_loan(loan_id):
    out_val   = request.form.get("checked_out_at", "").strip() or None
    ret_val   = request.form.get("returned_at",    "").strip() or None
    due_val   = request.form.get("due_date",        "").strip() or None
    notes_val = request.form.get("notes",           "").strip() or None
    if not out_val:
        flash("Checked-out date is required.", "error")
        return redirect(url_for("history"))
    with db.connect() as c:
        c.execute(
            "UPDATE loans SET checked_out_at=?, returned_at=?, due_date=?, notes=? WHERE id=?",
            (out_val, ret_val, due_val, notes_val, loan_id),
        )
    flash("Loan record updated.", "success")
    return redirect(url_for("history"))


@app.route("/history/<int:loan_id>/return_now", methods=["POST"])
def return_now(loan_id):
    with db.connect() as c:
        c.execute("UPDATE loans SET returned_at=? WHERE id=?",
                  (db.now_iso(), loan_id))
    flash("Marked as returned.", "success")
    return redirect(request.referrer or url_for("history"))


# ═══════════════════════════════════════════════════════════════════════════════
# Plays
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/plays")
def plays():
    game_id = request.args.get("game_id", type=int)
    with db.connect() as c:
        rows  = [_row_to_dict(r) for r in db.list_plays(c, game_id=game_id)]
        games = [_row_to_dict(r) for r in db.list_games(c, owned_only=False)]
        summary = None
        filter_name = None
        if game_id is not None:
            filter_name = next((g["name"] for g in games if g["bgg_id"] == game_id), None)
            if filter_name is not None:
                n, first, last = db.play_summary(c, game_id)
                summary = {"count": n, "first": first, "last": last}
    return render_template("plays.html",
                           rows=rows,
                           games=games,
                           filter_game=game_id,
                           filter_name=filter_name,
                           play_summary=summary)


@app.route("/plays/add", methods=["POST"])
def add_play():
    game_id   = request.form.get("game_id", type=int)
    played_at = request.form.get("played_at", "").strip()
    players   = request.form.get("player_names", "").strip()
    winner    = request.form.get("winner", "").strip()
    notes     = request.form.get("notes", "").strip()
    duration  = request.form.get("duration_minutes", "").strip()
    scores    = request.form.get("scores", "").strip() or None

    if not game_id or not played_at:
        flash("Game and date are required.", "error")
        return redirect(url_for("plays"))

    dur = None
    if duration:
        try:
            dur = int(duration)
        except ValueError:
            pass

    with db.connect() as c:
        db.log_play(c, game_id, played_at, players, winner, notes,
                    duration_minutes=dur, scores=scores)
    flash("Play logged.", "success")
    return redirect(request.referrer or url_for("plays"))


@app.route("/plays/<int:play_id>/edit", methods=["POST"])
def edit_play(play_id):
    game_id   = request.form.get("game_id", type=int)
    played_at = request.form.get("played_at", "").strip()
    players   = request.form.get("player_names", "").strip()
    winner    = request.form.get("winner", "").strip()
    notes     = request.form.get("notes", "").strip()
    duration  = request.form.get("duration_minutes", "").strip()
    scores    = request.form.get("scores", "").strip() or None

    if not game_id or not played_at:
        flash("Game and date are required.", "error")
        return redirect(url_for("plays"))

    dur = None
    if duration:
        try:
            dur = int(duration)
        except ValueError:
            pass

    with db.connect() as c:
        db.update_play(c, play_id, game_id, played_at, players, winner, notes,
                       duration_minutes=dur, scores=scores)
    flash("Play updated.", "success")
    return redirect(url_for("plays"))


@app.route("/plays/<int:play_id>/delete", methods=["POST"])
def delete_play(play_id):
    with db.connect() as c:
        db.delete_play(c, play_id)
    flash("Play deleted.", "success")
    return redirect(url_for("plays"))


# ═══════════════════════════════════════════════════════════════════════════════
# BGG search (JSON — used by the Add Game modal)
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/api/search")
def api_search():
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify([])
    try:
        # BGG requires a Bearer token on all endpoints. The token is embedded
        # at build time and always used — never a per-user setting (parity with
        # the desktop and mobile apps).
        sections = _bgg.search_games_grouped(q, token=_bgg.BGG_APP_TOKEN or None)
        # Flattened in section order (Main games, Expansions, Promos); each item says which one.
        flat = [{"id": bgg_id, "name": name, "year": year, "section": title}
                for title, rows in sections for bgg_id, name, year in rows]
        return jsonify(flat[:40])
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/game/<int(signed=True):bgg_id>")
def api_game_details(bgg_id):
    """Fetch full game details from BGG (used by Add Game confirm step)."""
    try:
        _things = _bgg.fetch_things([bgg_id], token=_bgg.BGG_APP_TOKEN or None)
        details = _things[0] if _things else None
        if details is None:
            return jsonify({"error": "Not found"}), 404
        return jsonify({
            "bgg_id":      details.bgg_id,
            "name":        details.name,
            "year":        details.year,
            "min_players": details.min_players,
            "max_players": details.max_players,
            "playing_time": details.playing_time,
            "weight":      details.weight,
            "avg_rating":  details.avg_rating,
            "description": (details.description or "")[:500],
            "image_url":   details.image_url,
            "thumbnail_url": details.thumbnail_url,
            "is_expansion": details.is_expansion,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/games/add", methods=["POST"])
def add_game():
    """Save a game fetched from BGG."""
    bgg_id = request.form.get("bgg_id", type=int)
    if not bgg_id:
        flash("No BGG ID provided.", "error")
        return redirect(url_for("games"))
    status = request.form.get("status", "") or None     # optional: "" = No status
    if status is not None and status not in _bgg.STATUS_FLAGS:
        status = None
    try:
        _things = _bgg.fetch_things([bgg_id], token=_bgg.BGG_APP_TOKEN or None)
        details = _things[0] if _things else None
        if details is None:
            flash("Game not found on BGG.", "error")
            return redirect(url_for("games"))
        row = {
            "bgg_id":        details.bgg_id,
            "name":          details.name,
            "year":          details.year,
            "image_url":     details.image_url,
            "thumbnail_url": details.thumbnail_url,
            "image_path":    None,
            "min_players":   details.min_players,
            "max_players":   details.max_players,
            "min_playtime":  details.min_playtime,
            "max_playtime":  details.max_playtime,
            "playing_time":  details.playing_time,
            "min_age":       details.min_age,
            "weight":        details.weight,
            "avg_rating":    details.avg_rating,
            "my_rating":     None,
            "description":   details.description,
            "categories":    ", ".join(details.categories) if details.categories else None,
            "mechanics":     ", ".join(details.mechanics)  if details.mechanics  else None,
            "designers":     ", ".join(details.designers)  if details.designers  else None,
            "publishers":    ", ".join(details.publishers) if details.publishers else None,
            "best_players":  details.best_players,
            "my_comment":    None,
            "own":           1 if status == "own" else 0,
            "bgg_status":    status,
            "last_synced":   db.now_iso(),
            "is_expansion":  int(details.is_expansion),
            "is_cooperative": _bgg.derive_cooperative(details.mechanics),
            "base_game_id":   details.base_game_id,
            "base_game_name": details.base_game_name,
        }
        with db.connect() as c:
            db.upsert_game(c, row)
        flash(f'Added "{details.name}" to your library.', "success")
    except Exception as e:
        flash(f"Error adding game: {e}", "error")
    return redirect(url_for("games"))


@app.route("/games/add-manual", methods=["POST"])
def add_game_manual():
    """Save a game entered entirely by hand — no BGG lookup involved."""
    name = request.form.get("name", "").strip()
    if not name:
        flash("Name is required.", "error")
        return redirect(url_for("games"))
    status = request.form.get("status", "") or None     # optional: "" = No status
    if status is not None and status not in _bgg.STATUS_FLAGS:
        status = None

    def _i(field):
        v = request.form.get(field, "").strip()
        try:
            return int(v) if v else None
        except ValueError:
            return None

    def _f(field):
        v = request.form.get(field, "").strip()
        try:
            return float(v) if v else None
        except ValueError:
            return None

    def _s(field):
        return request.form.get(field, "").strip() or None

    coop_raw = request.form.get("is_cooperative", "")
    is_cooperative = {"coop": 1, "competitive": 0}.get(coop_raw)

    try:
        with db.connect() as c:
            bgg_id = db.next_manual_id(c)
            row = {
                "bgg_id":        bgg_id,
                "name":          name,
                "year":          _i("year"),
                "image_url":     None,
                "thumbnail_url": None,
                "image_path":    None,
                "min_players":   _i("min_players"),
                "max_players":   _i("max_players"),
                "min_playtime":  _i("min_playtime"),
                "max_playtime":  _i("max_playtime"),
                "playing_time":  _i("playing_time"),
                "min_age":       _i("min_age"),
                "weight":        _f("weight"),
                "avg_rating":    None,
                "my_rating":     None,
                "description":   _s("description"),
                "categories":    _s("categories"),
                "mechanics":     _s("mechanics"),
                "designers":     _s("designers"),
                "publishers":    _s("publishers"),
                "best_players":  _s("best_players"),
                "my_comment":    None,
                "own":           1 if status == "own" else 0,
                "bgg_status":    status,
                "last_synced":   db.now_iso(),
                "is_expansion":  1 if request.form.get("is_expansion") == "1" else 0,
                "is_cooperative": is_cooperative,
                "base_game_id":   None,
                "base_game_name": None,
            }
            db.upsert_game(c, row)
        flash(f'Added "{name}" to your library.', "success")
    except Exception as e:
        flash(f"Error adding game: {e}", "error")
    return redirect(url_for("games"))


@app.route("/compare")
def compare():
    """Two collections side by side: only in A, in both, only in B (the phone app's Compare screen)."""
    with db.connect() as c:
        cols = [_row_to_dict(r) for r in db.list_collections(c) if r["game_count"]]
        if len(cols) < 2:
            flash("Add or sync at least two collections to compare them.", "info")
            return redirect(url_for("games"))
        ids = [x["id"] for x in cols]
        a = request.args.get("a", type=int)
        b = request.args.get("b", type=int)
        a = a if a in ids else ids[0]
        b = b if b in ids and b != a else next(i for i in ids if i != a)
        res = db.compare_collections(c, a, b)
        buckets = {k: [_row_to_dict(g) for g in v] for k, v in res.items()}
    name = {x["id"]: x["name"] for x in cols}
    return render_template("compare.html", collections=cols, a=a, b=b,
                           a_name=name[a], b_name=name[b], buckets=buckets)


# ═══════════════════════════════════════════════════════════════════════════════
# BGG Sync
# ═══════════════════════════════════════════════════════════════════════════════

def _run_sync(claim_as_mine: bool = False):
    global _sync_status
    settings = _settings()
    username = settings.get("bgg_username", "")
    token    = _bgg.BGG_APP_TOKEN or ""

    def on_status(msg):
        _sync_status["message"] = msg

    try:
        # import_from_username fetches /collection (all BGG statuses — own,
        # wishlist, fortrade, etc.) then enriches every game via /thing
        # (weight, categories, designers, best-at...) and returns GameDetails.
        games = _bgg.import_from_username(username, token=token, on_status=on_status)
        total = len(games)
        with db.connect() as c:
            for i, g in enumerate(games, 1):
                if i == 1 or i % 10 == 0 or i == total:
                    _sync_status["message"] = f"Saving {i} of {total} games…"
                row = {
                    "bgg_id":       g.bgg_id,
                    "name":         g.name,
                    "year":         g.year,
                    "image_url":    g.image_url,
                    "thumbnail_url":g.thumbnail_url,
                    "image_path":   None,
                    "min_players":  g.min_players,
                    "max_players":  g.max_players,
                    "min_playtime": g.min_playtime,
                    "max_playtime": g.max_playtime,
                    "playing_time": g.playing_time,
                    "min_age":      g.min_age,
                    "weight":       g.weight,
                    "avg_rating":   g.avg_rating,
                    "my_rating":    g.my_rating,
                    "description":  g.description,
                    "categories":   ", ".join(g.categories) if g.categories else None,
                    "mechanics":    ", ".join(g.mechanics)  if g.mechanics  else None,
                    "designers":    ", ".join(g.designers)  if g.designers  else None,
                    "publishers":   ", ".join(g.publishers) if g.publishers else None,
                    "best_players": g.best_players,
                    "my_comment":   g.my_comment,
                    # BGG collection status, when known, determines real ownership;
                    # unknown status defaults to owned (matches prior behavior).
                    "own":          1 if g.bgg_status in (None, "own") else 0,
                    "last_synced":  db.now_iso(),
                    "is_expansion": int(g.is_expansion),
                    "is_cooperative": _bgg.derive_cooperative(g.mechanics),
                    "base_game_id": g.base_game_id,
                    "base_game_name": g.base_game_name,
                    "bgg_status":   g.bgg_status,
                }
                existing = db.get_game(c, g.bgg_id)
                skip = set()
                if existing:
                    if existing["image_path"]:
                        row["image_path"] = existing["image_path"]
                    skip = db.get_manual_fields(c, g.bgg_id)
                db.upsert_game(c, row, skip_fields=skip)

            # Link every synced game (owned, wishlist, for-trade, etc.) to this
            # collection so "Clear Collection" removes all of them, and collection
            # comparisons reflect the full BGG collection.
            if username:
                cid = db.get_or_create_collection(c, username, username)
                all_ids = [g.bgg_id for g in games]
                db.replace_collection_games(c, cid, all_ids)

                # Optionally claim this collection as this device's own. The
                # BGG username being synced is the identity — no name is asked
                # for and no Friend is created. An existing claim is kept.
                if claim_as_mine:
                    s = _config.load()
                    if not s.get("claimed_bgg_username"):
                        s["claimed_bgg_username"] = username
                        _config.save(s)

        _sync_status["message"] = f"Sync complete — {len(games)} games."
        _sync_status["left_count"] = len(_left_bgg_games())
    except Exception as e:
        _sync_status["error"]   = str(e)
        _sync_status["message"] = f"Sync failed: {e}"
    finally:
        _sync_status["running"] = False


@app.route("/sync", methods=["POST"])
def sync():
    # Credentials are entered/updated from the Sync dialog (parity with mobile)
    new_username = request.form.get("bgg_username", "").strip()
    if new_username:
        s = _config.load()
        s["bgg_username"] = new_username
        _config.save(s)
    claim_as_mine = request.form.get("claim_as_mine") == "1"
    with _sync_lock:
        if _sync_status["running"]:
            flash("Sync already in progress.", "info")
            return redirect(url_for("dashboard"))
        if not _config.load().get("bgg_username", "").strip():
            flash("Enter your BGG username to sync.", "error")
            return redirect(url_for("dashboard"))
        _sync_status["running"] = True
        _sync_status["message"] = "Starting sync…"
        _sync_status["error"]   = None
    threading.Thread(target=_run_sync,
                     kwargs={"claim_as_mine": claim_as_mine},
                     daemon=True).start()
    flash("BGG sync started — refresh in a moment.", "info")
    return redirect(url_for("dashboard"))


def _left_bgg_games() -> list[dict]:
    """Games no longer in any synced BGG collection that the user hasn't chosen to keep."""
    kept = set(_config.load().get("kept_unsynced_ids") or [])
    with db.connect() as c:
        return [g for g in db.games_in_no_collection(c) if g["bgg_id"] not in kept]


@app.route("/sync/left", methods=["POST"])
def sync_left():
    """After a sync: remove the ticked games that are no longer on BGG; remember the rest as kept
    so they aren't offered again (the phone app does the same)."""
    left = {g["bgg_id"]: g for g in _left_bgg_games()}
    remove = {int(x) for x in request.form.getlist("remove") if x.lstrip("-").isdigit()} & set(left)
    if request.form.get("action") == "keep":
        remove = set()
    with db.connect() as c:
        for gid in remove:
            db.delete_game(c, gid)
    s = _config.load()
    s["kept_unsynced_ids"] = sorted(set(s.get("kept_unsynced_ids") or []) | (set(left) - remove))
    _config.save(s)
    _sync_status["left_count"] = 0
    n = len(remove)
    flash(f"Removed {n} game{'s' if n != 1 else ''} from the library." if n else "Kept them. You won't be asked about these games again.", "success")
    return redirect(url_for("dashboard"))


@app.route("/api/sync_status")
def sync_status():
    return jsonify(_sync_status)


# ═══════════════════════════════════════════════════════════════════════════════
# Backup export / import — same JSON schema as Desktop's "Export for Mobile"
# and the mobile app's own backup, so files are interchangeable between all
# three platforms.
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/backup/export")
def backup_export():
    # Version-5 backup: the whole library (see db.build_backup_payload) —
    # games, collections + membership, friends, plays, loans, customisations.
    with db.connect() as c:
        payload = db.build_backup_payload(c)
    body = json.dumps(payload, indent=2, default=str)
    filename = f"bgl-backup-{datetime.now():%Y-%m-%d}.json"
    return Response(
        body,
        mimetype="application/json",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.route("/backup/import", methods=["POST"])
def backup_import():
    file = request.files.get("backup_file")
    if not file or not file.filename:
        flash("No file selected.", "error")
        return redirect(url_for("dashboard"))
    try:
        data = json.load(file.stream)
    except Exception:
        flash("Could not read that file — is it a valid backup JSON?", "error")
        return redirect(url_for("dashboard"))
    if not db.is_backup_payload(data):
        flash("This doesn't appear to be a Board Game Library backup.", "error")
        return redirect(url_for("dashboard"))

    # Merge: adds games missing locally, then friends, collections, plays, loans
    # and per-game customisations; never overwrites an existing game row.
    try:
        with db.connect() as c:
            counts = db.restore_backup_tables(c, data, images_dir=IMAGES_DIR)
    except Exception as e:
        flash(f"Import failed: {e}", "error")
        return redirect(url_for("dashboard"))

    flash("Import complete — " + db.summarize_import(counts, sep=", "), "success")
    return redirect(url_for("dashboard"))


# ═══════════════════════════════════════════════════════════════════════════════
# Template helpers
# ═══════════════════════════════════════════════════════════════════════════════

@app.context_processor
def inject_globals():
    return {
        "now": datetime.now(),
        "sync_status": _sync_status,
        "bgg_username": _config.load().get("bgg_username", ""),
        "claimed_username": _config.load().get("claimed_bgg_username") or "",
    }


# ═══════════════════════════════════════════════════════════════════════════════
# Run
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import socket
    host = "0.0.0.0"    # Listen on all interfaces so phones on the same Wi-Fi can connect
    port = 5000
    local_ip = socket.gethostbyname(socket.gethostname())
    print(f"\n  Board Game Library Web App")
    print(f"  Local:   http://localhost:{port}")
    print(f"  Network: http://{local_ip}:{port}  <-- open this on your phone\n")
    app.run(host=host, port=port, debug=False)
