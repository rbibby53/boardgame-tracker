from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

import asyncio
from collections import Counter

from .. import bgg, claude, media, ratings, stats, suggest
from ..auth import current_user, require, verify_csrf
from ..config import get_settings
from ..db import get_db
from ..models import (SCORING_TYPES, CategoryScore, Favorite, Game, GameCategory, GameExpansion, Play, Player,
                      natural_key, play_expansions)
from ..templating import flash, render

router = APIRouter(prefix="/games")
api = APIRouter(prefix="/api/bgg")


@api.get("/search")
async def bgg_search(q: str = "", user: Player = Depends(require("manage_games"))):
    try:
        return {"results": await asyncio.to_thread(bgg.search, q[:100])}
    except bgg.BggError as e:
        return JSONResponse({"error": str(e)}, 502)


@api.get("/thing/{bgg_id}")
async def bgg_thing(bgg_id: int, user: Player = Depends(require("manage_games"))):
    try:
        return await asyncio.to_thread(bgg.thing, bgg_id)
    except bgg.BggError as e:
        return JSONResponse({"error": str(e)}, 502)


def _cover_from_bgg(game: Game) -> str | None:
    """Download the BGG cover for game.bgg_id. Returns an error message or None."""
    try:
        info = bgg.thing(game.bgg_id)
        if not info.get("image"):
            return "BoardGameGeek has no image for this game."
        media.save_cover(game.id, bgg.fetch_image(info["image"]))
    except (bgg.BggError, media.ImageError) as e:
        return str(e)
    game.has_cover = True
    return None


async def _maybe_bgg_cover(request: Request, db: Session, game: Game) -> None:
    form = await request.form()
    if form.get("bgg_cover") == "1" and game.bgg_id and bgg.enabled():
        err = await asyncio.to_thread(_cover_from_bgg, game)
        db.commit()
        if err:
            flash(request, f"Saved, but the cover didn't download: {err}", "err")


def _int_or_none(v) -> int | None:
    v = (v or "").strip() if isinstance(v, str) else v
    return int(v) if v not in (None, "") else None


def _sync_categories(db: Session, game: Game, raw: str) -> str | None:
    names: list[str] = []
    for line in raw.splitlines():
        n = line.strip()[:80]
        if n and n.lower() not in {x.lower() for x in names}:
            names.append(n)
    if len(names) > 30:
        return "That's a lot of score sheet lines. Keep it to 30 or fewer."
    existing = {c.name.lower(): c for c in game.categories}
    keep = set()
    for pos, name in enumerate(names):
        cat = existing.get(name.lower())
        if cat is None:
            cat = GameCategory(name=name)
            game.categories.append(cat)
        cat.name, cat.position, cat.archived = name, pos, False
        keep.add(name.lower())
    for key, cat in existing.items():
        if key in keep:
            continue
        used = cat.id is not None and db.scalar(
            select(func.count()).select_from(CategoryScore).where(CategoryScore.category_id == cat.id))
        if used:
            cat.archived = True
            cat.position = 1000 + cat.position
        else:
            game.categories.remove(cat)
    return None


async def _read_game_form(request: Request, game: Game, db: Session) -> str | None:
    form = await request.form()
    name = (form.get("name") or "").strip()[:200]
    if not name:
        return "Name is required."
    scoring = form.get("scoring") or "high"
    if scoring not in SCORING_TYPES:
        return "Unknown scoring type."
    try:
        mn, mx = _int_or_none(form.get("min_players")), _int_or_none(form.get("max_players"))
        bgg = _int_or_none(form.get("bgg_id"))
    except ValueError:
        return "Player counts and BGG ID must be numbers."
    if mn and mx and mn > mx:
        return "Min players is greater than max players."
    game.name = name
    game.scoring = scoring
    game.uses_rounds = form.get("uses_rounds") == "on"
    game.owned = form.get("owned") == "on"
    game.round_label = (form.get("round_label") or "").strip()[:40] or None
    try:
        pt = _int_or_none(form.get("play_time_min"))
        yr = _int_or_none(form.get("year"))
    except ValueError:
        return "Play time and year must be numbers."
    game.min_players, game.max_players, game.bgg_id = mn, mx, bgg
    game.play_time_min, game.year = pt, yr
    game.notes = (form.get("notes") or "").strip() or None
    names = [n.strip()[:100] for n in (form.get("round_names") or "").splitlines() if n.strip()]
    if len(names) > 50:
        return "Keep the round names to 50 or fewer."
    game.round_names = "\n".join(names) or None
    game.is_box = form.get("is_box") == "on"
    err = _read_parent(db, game, form.get("parent_id"))
    return err or _sync_categories(db, game, form.get("categories") or "") or _sync_expansions(db, game, form)


def _sync_expansions(db: Session, game: Game, form) -> str | None:
    """Expansion rows from the game form: exp_id_N / exp_name_N / exp_owned_N. A blank name removes the row;
    one that's been used on a play is archived instead, so old plays keep it."""
    try:
        n = min(int(form.get("exp_count") or 0), 80)
    except ValueError:
        n = 0
    by_id = {e.id: e for e in game.expansions if e.id is not None}
    keep: set[int] = set()
    seen: set[str] = set()
    pos = 0
    for i in range(n):
        name = (form.get(f"exp_name_{i}") or "").strip()[:150]
        if not name:
            continue
        if name.lower() in seen:
            return f"'{name}' is listed twice under expansions."
        seen.add(name.lower())
        try:
            eid = _int_or_none(form.get(f"exp_id_{i}"))
        except ValueError:
            eid = None
        e = by_id.get(eid) or next((x for x in game.expansions if x.name.lower() == name.lower()), None)
        if e is None:
            e = GameExpansion(name=name)
            game.expansions.append(e)
        e.name, e.owned, e.position, e.archived = name, form.get(f"exp_owned_{i}") == "on", pos, False
        pos += 1
        keep.add(id(e))
    for e in list(game.expansions):
        if id(e) in keep:
            continue
        used = e.id is not None and db.scalar(select(func.count()).select_from(play_expansions)
                                              .where(play_expansions.c.expansion_id == e.id))
        if used:
            e.archived, e.position = True, 1000 + e.position
        else:
            game.expansions.remove(e)
    return None


def _read_parent(db: Session, game: Game, raw) -> str | None:
    """'Part of': a mini-game in a box, or a variant of a game. One level only."""
    try:
        pid = _int_or_none(raw)
    except ValueError:
        return "Unknown game."
    if pid is None:
        game.parent_id = None
        return None
    parent = db.get(Game, pid)
    if parent is None:
        return "Unknown game."
    if game.id is not None and parent.id == game.id:
        return "A game can't be part of itself."
    if parent.parent_id is not None:
        return f"{parent.name} is itself part of {parent.parent.name}. Pick {parent.parent.name} instead."
    if game.id is not None and game.children:
        return f"{game.name} has its own {game.family_word}, so it can't be part of another game."
    if game.is_box:
        return "A box of games can't be part of another game."
    # parent_id, not the relationship: assigning game.parent would cascade a new game into the session
    # before the duplicate-name check, and that query's autoflush would then hit the UNIQUE constraint.
    game.parent_id = parent.id
    if parent.is_box:
        game.owned = parent.owned  # a mini-game is on the shelf when its box is; a variant has its own box
    return None


def _parent_choices(db: Session, exclude: Game | None = None) -> tuple[list[Game], list[Game]]:
    """(boxes, other top-level games) for the 'Part of' picker."""
    top = db.scalars(select(Game).where(Game.parent_id.is_(None), Game.archived.is_(False))
                     .options(selectinload(Game.children))).all()
    top = sorted((g for g in top if exclude is None or g.id != exclude.id), key=lambda g: natural_key(g.name))
    return [g for g in top if g.is_box], [g for g in top if not g.is_box]


def _favorite_ids(db: Session, user: Player) -> set[int]:
    return set(db.scalars(select(Favorite.game_id).where(Favorite.player_id == user.id)).all())


def _form_ctx(db: Session, game: Game | None, **extra) -> dict:
    boxes, games = _parent_choices(db, exclude=game)
    return {"bgg_enabled": bgg.enabled(), "game": game, "boxes": boxes, "base_games": games, **extra}


@router.get("")
def list_games(request: Request, archived: bool = False, shelf: bool = False, fav: bool = False,
               user: Player = Depends(current_user), db: Session = Depends(get_db)):
    favs = _favorite_ids(db, user)
    q = (select(Game, func.count(Play.id), func.max(Play.played_at)).outerjoin(Play)
         .where(Game.archived.is_(archived)).group_by(Game.id).order_by(Game.name))
    if shelf:
        q = q.where(Game.owned.is_(True))
    if fav:
        q = q.where(Game.id.in_(favs or {-1}))
    rows = db.execute(q).all()
    # Mini-games and variants are listed under their box / base game; one whose parent isn't in this view
    # (archived, or off the shelf) stands alone with a "part of" / "variant of" note.
    shown = {g.id for g, _, _ in rows}
    kids: dict[int, list] = {}
    for g, n, last in rows:
        if g.parent_id in shown:
            kids.setdefault(g.parent_id, []).append((g, n, last))
    entries = []
    for g, n, last in rows:
        if g.parent_id in shown:
            continue
        ch = kids.get(g.id, [])
        lasts = [x for x in (last, *(c[2] for c in ch)) if x]
        entries.append({"game": g, "plays": n + sum(c[1] for c in ch), "last": max(lasts) if lasts else None,
                        "children": sorted(ch, key=lambda c: natural_key(c[0].name))})
    entries.sort(key=lambda e: natural_key(e["game"].name))
    any_owned = bool(db.scalar(select(func.count(Game.id)).where(Game.owned.is_(True))))
    return render(request, "games/list.html", {"entries": entries, "archived": archived, "shelf": shelf,
                                               "any_owned": any_owned, "fav": fav, "favs": favs,
                                               "here": str(request.url.path) + ("?" + request.url.query if request.url.query else "")})


@router.get("/new")
def new_game(request: Request, parent: int | None = None, user: Player = Depends(require("manage_games")),
             db: Session = Depends(get_db)):
    return render(request, "games/form.html", _form_ctx(db, None, prefill_parent=parent))


@router.post("", dependencies=[Depends(verify_csrf)])
async def create_game(request: Request, user: Player = Depends(require("manage_games")), db: Session = Depends(get_db)):
    game = Game()
    err = await _read_game_form(request, game, db)
    if not err and db.scalar(select(Game).where(func.lower(Game.name) == game.name.lower())):
        err = f"'{game.name}' already exists."
    if err:
        return render(request, "games/form.html", _form_ctx(db, None, error=err, form=await request.form()), 422)
    db.add(game)
    db.commit()
    flash(request, f"Added {game.name}.")
    await _maybe_bgg_cover(request, db, game)
    nxt = (await request.form()).get("next")
    if nxt == "log":
        return RedirectResponse(f"/plays/new?game={game.id}", status_code=303)
    return RedirectResponse(f"/games/{game.id}", status_code=303)


def _player_span(games: list[Game]) -> tuple[int | None, int | None]:
    mins = [g.min_players for g in games if g.min_players]
    maxs = [g.max_players for g in games if g.max_players]
    return (min(mins) if mins else None, max(maxs) if maxs else None)


@router.get("/{game_id}")
def show_game(game_id: int, request: Request, user: Player = Depends(current_user), db: Session = Depends(get_db)):
    game = db.get(Game, game_id)
    if game is None:
        raise HTTPException(404)
    kids = sorted(game.children, key=lambda c: natural_key(c.name))
    rt = ratings.table(db)
    is_fav = game.id in _favorite_ids(db, user)
    exp_uses = dict(db.execute(select(play_expansions.c.expansion_id, func.count())
                               .where(play_expansions.c.expansion_id.in_([e.id for e in game.expansions] or [-1]))
                               .group_by(play_expansions.c.expansion_id)).all())
    if game.is_box and kids:
        # A box: plays and standings across its mini-games. Scores, records, score sheets and ratings belong
        # to each mini-game (they score differently), so those stay on the mini-game pages.
        plays = stats.load_plays(db, game_ids=[game.id, *(c.id for c in kids)])
        records = stats.records(game, plays)
        records.update(best=None, margin=None)
        return render(request, "games/show.html", {
            "game": game, "rt": rt, "box_view": True, "is_fav": is_fav, "exp_uses": exp_uses, "kids": kids, "kid_plays": _count_by_game(plays),
            "span": _player_span(kids), "rating_series": None, "board": stats.leaderboard(plays, include_coop=True),
            "records": records, "recent": list(reversed(plays[-10:])), "play_count": len(plays),
            "score_series": None, "sheet": None, "wins_series": stats.cumulative_wins_series(plays),
        })
    plays = stats.load_plays(db, game_id=game_id)
    family_board, kid_plays = None, {}
    if kids:
        # A base game with variants: its own stats as usual, plus the variants and standings across all versions.
        family = stats.load_plays(db, game_ids=[game.id, *(c.id for c in kids)])
        kid_plays = _count_by_game(family)
        if len(family) > len(plays):
            family_board = stats.leaderboard(family, include_coop=True)
    return render(request, "games/show.html", {
        "game": game,
        "rt": rt,
        "is_fav": is_fav,
        "exp_uses": exp_uses,
        "box_view": False,
        "kids": kids,
        "kid_plays": kid_plays,
        "family_board": family_board,
        "rating_series": ratings.series(rt, plays, game_id=game_id),
        "board": stats.leaderboard(plays, include_coop=True),
        "records": stats.records(game, plays),
        "recent": list(reversed(plays[-10:])),
        "play_count": len(plays),
        "score_series": stats.score_series(plays),
        "sheet": stats.category_stats(game, plays),
        "wins_series": stats.cumulative_wins_series(plays),
    })


def _count_by_game(plays: list[Play]) -> Counter:
    return Counter(p.game_id for p in plays)


@router.post("/{game_id}/favorite", dependencies=[Depends(verify_csrf)])
async def toggle_favorite(game_id: int, request: Request, user: Player = Depends(current_user),
                          db: Session = Depends(get_db)):
    """Star / unstar a game for the signed-in player. Anyone signed in can keep favorites."""
    if db.get(Game, game_id) is None:
        raise HTTPException(404)
    fav = db.get(Favorite, (user.id, game_id))
    if fav:
        db.delete(fav)
    else:
        db.add(Favorite(player_id=user.id, game_id=game_id))
    db.commit()
    if "application/json" in request.headers.get("accept", ""):
        return {"favorite": fav is None}
    nxt = (await request.form()).get("next") or ""
    return RedirectResponse(nxt if nxt.startswith("/") and not nxt.startswith("//") else f"/games/{game_id}",
                            status_code=303)


@router.get("/{game_id}/edit")
def edit_game(game_id: int, request: Request, user: Player = Depends(require("manage_games")), db: Session = Depends(get_db)):
    game = db.get(Game, game_id)
    if game is None:
        raise HTTPException(404)
    return render(request, "games/form.html", _form_ctx(db, game))


@router.post("/{game_id}/teach", dependencies=[Depends(verify_csrf)])
async def teach_game(game_id: int, user: Player = Depends(current_user), db: Session = Depends(get_db)):
    """"How do you play?": a short reminder of the rules from Claude's general knowledge (app/suggest.py).
    Optional (ANTHROPIC_API_KEY). Only the game's name and its basic facts are sent."""
    if not get_settings().ai_enabled:
        raise HTTPException(404, "This isn't set up on this server.")
    game = db.get(Game, game_id)
    if game is None:
        raise HTTPException(404)
    if game.is_box and game.children:
        raise HTTPException(400, "Open one of the games in this box.")
    _ = game.parent  # loaded here, read in the worker thread
    try:
        return await asyncio.to_thread(suggest.teach, game)
    except claude.Unavailable as e:
        raise HTTPException(503, str(e)) from e


@router.post("/{game_id}", dependencies=[Depends(verify_csrf)])
async def update_game(game_id: int, request: Request, user: Player = Depends(require("manage_games")),
                      db: Session = Depends(get_db)):
    game = db.get(Game, game_id)
    if game is None:
        raise HTTPException(404)
    err = await _read_game_form(request, game, db)
    if not err:
        dupe = db.scalar(select(Game).where(func.lower(Game.name) == game.name.lower(), Game.id != game.id))
        if dupe:
            err = f"'{game.name}' already exists."
    if err:
        db.rollback()
        return render(request, "games/form.html", _form_ctx(db, db.get(Game, game_id), error=err,
                                                            form=await request.form()), 422)
    game.cascade_to_children()
    db.commit()
    flash(request, "Game updated. Existing plays keep the winners they were saved with.")
    await _maybe_bgg_cover(request, db, game)
    return RedirectResponse(f"/games/{game.id}", status_code=303)


@router.post("/{game_id}/archive", dependencies=[Depends(verify_csrf)])
def archive_game(game_id: int, request: Request, user: Player = Depends(require("archive_games")),
                 db: Session = Depends(get_db)):
    game = db.get(Game, game_id)
    if game is None:
        raise HTTPException(404)
    game.archived = not game.archived
    game.cascade_to_children(archived=True)
    db.commit()
    extra = f" with its {len(game.children)} mini-games" if game.is_box and game.children else ""
    flash(request, f"{game.name} {'archived' if game.archived else 'restored'}{extra}.")
    return RedirectResponse(f"/games/{game.id}", status_code=303)


@router.post("/{game_id}/delete", dependencies=[Depends(verify_csrf)])
def delete_game(game_id: int, request: Request, user: Player = Depends(require("archive_games")),
                db: Session = Depends(get_db)):
    game = db.get(Game, game_id)
    if game is None:
        raise HTTPException(404)
    if db.scalar(select(func.count()).select_from(Play).where(Play.game_id == game_id)):
        flash(request, "This game has plays logged. Archive it instead, or delete its plays first.", "err")
        return RedirectResponse(f"/games/{game.id}", status_code=303)
    freed = len(game.children)
    kind = game.family_word
    for c in list(game.children):  # mini-games / variants survive as standalone games
        c.parent_id = None
    db.delete(game)
    db.commit()
    media.delete_cover(game_id)
    flash(request, "Game deleted." + (f" Its {freed} {kind} are standalone games now." if freed else ""))
    return RedirectResponse("/games", status_code=303)
