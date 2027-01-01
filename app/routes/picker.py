import asyncio
import random
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from .. import claude, suggest
from ..auth import current_user, verify_csrf
from ..config import get_settings
from ..db import get_db
from ..models import Favorite, Game, Play, Player, Poll
from ..templating import render

router = APIRouter()
SORTS = {"stale": "Least recently played", "fewest": "Fewest plays", "random": "Random"}


def _int(v: str | None) -> int | None:
    try:
        return int(v) if v not in (None, "") else None
    except ValueError:
        return None


def find_games(db: Session, user: Player, n: int | None, limit: int | None, sort: str, shelf: str | None):
    """The games that fit tonight: (results, shelf actually used, any_owned, has favourites)."""
    any_owned = bool(db.scalar(select(func.count(Game.id)).where(Game.owned.is_(True), Game.archived.is_(False))))
    favs = set(db.scalars(select(Favorite.game_id).where(Favorite.player_id == user.id)).all())
    if shelf not in ("own", "all", "fav") or (shelf == "fav" and not favs):
        shelf = "own" if any_owned else "all"
    q = (select(Game, func.count(Play.id), func.max(Play.played_at), func.avg(Play.duration_min))
         .outerjoin(Play).where(Game.archived.is_(False)).group_by(Game.id)
         .options(selectinload(Game.children), selectinload(Game.parent)))
    if shelf == "own":
        q = q.where(Game.owned.is_(True))
    elif shelf == "fav":  # a starred box (Jackbox pack) brings its mini-games
        q = q.where(or_(Game.id.in_(favs), Game.parent_id.in_(favs)))
    rows = db.execute(q).all()

    results = []
    for g, count, last, avg_dur in rows:
        if g.is_box and g.children:  # a box of games: suggest its mini-games (own player counts), not the box
            continue
        length = g.play_time_min or (round(avg_dur) if avg_dur else None)
        notes = []
        if n is not None:
            if (g.min_players and n < g.min_players) or (g.max_players and n > g.max_players):
                continue
            if not (g.min_players or g.max_players):
                notes.append("player count not set")
        if limit is not None and length is not None and length > limit:
            continue
        if limit is not None and length is None:
            notes.append("length unknown")
        results.append({"game": g, "plays": count, "last": last, "length": length,
                        "length_src": "box" if g.play_time_min else ("your average" if avg_dur else None),
                        "notes": notes})

    if sort == "stale":
        results.sort(key=lambda r: (r["last"] or datetime.min, r["game"].name.lower()))
    elif sort == "fewest":
        results.sort(key=lambda r: (r["plays"], r["game"].name.lower()))
    else:
        random.shuffle(results)

    return results, shelf, any_owned, bool(favs)


@router.get("/pick")
def pick(request: Request, players: str | None = None, minutes: str | None = None, sort: str = "stale",
         shelf: str | None = None, surprise: int = 0, user: Player = Depends(current_user),
         db: Session = Depends(get_db)):
    n, limit = _int(players), _int(minutes)
    sort = sort if sort in SORTS else "stale"
    results, shelf, any_owned, has_favs = find_games(db, user, n, limit, sort, shelf)
    chosen = random.choice(results) if surprise and results else None
    open_polls = db.scalars(select(Poll).where(Poll.closed_at.is_(None)).order_by(Poll.created_at.desc())
                            .limit(5)).all()
    return render(request, "pick.html", {
        "results": results, "chosen": chosen, "sorts": SORTS, "any_owned": any_owned, "open_polls": open_polls,
        "has_favs": has_favs,
        "f": {"players": n, "minutes": limit, "sort": sort, "shelf": shelf},
        "searched": players is not None or minutes is not None,
        "vote_title": "What should we play" + (f" ({n} players)" if n else "") + "?",
    })


@router.post("/pick/suggest", dependencies=[Depends(verify_csrf)])
async def suggest_games(request: Request, user: Player = Depends(current_user), db: Session = Depends(get_db)):
    """"Help us pick": Claude chooses up to three games from the picker's own list to fit what the group typed
    (app/suggest.py). Optional (ANTHROPIC_API_KEY). Only game facts and the typed wish are sent."""
    if not get_settings().ai_enabled:
        raise HTTPException(404, "Suggestions aren't set up on this server.")
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    wish = " ".join(str(body.get("wish") or "").split())
    if len(wish) < 3:
        raise HTTPException(400, "Say what you're in the mood for, in a few words.")
    n, limit = _int(str(body.get("players") or "")), _int(str(body.get("minutes") or ""))
    results, _, _, _ = find_games(db, user, n, limit, "stale", body.get("shelf") if isinstance(body.get("shelf"), str) else None)
    if not results:
        raise HTTPException(400, "No games fit that player count and time. Loosen them and try again.")
    cands = suggest.candidates(results)
    try:
        answer = await asyncio.to_thread(suggest.pick, cands, wish, n, limit)
    except claude.Unavailable as e:
        raise HTTPException(503, str(e)) from e
    by_id = {r["game"].id: r for r in results}
    picks = []
    for p in answer["picks"]:
        r = by_id[p["id"]]
        g = r["game"]
        picks.append({"id": g.id, "name": g.name, "has_cover": g.has_cover, "why": p["why"], "how": p["how"],
                      "length": r["length"], "last": r["last"].date().isoformat() if r["last"] else None})
    return {"picks": picks, "note": answer["note"], "considered": len(cands), "of": len(results)}
