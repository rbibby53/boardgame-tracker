import asyncio
import contextlib
import logging
import re
from http import HTTPStatus
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import auth, backup
from .authentik import run_sync
from .config import get_settings
from .db import SessionLocal
from .routes import admin, games, live, media, nights, pages, picker, players, plays, polls
from .templating import render

log = logging.getLogger("boardgames")

# Link-preview fetchers (iMessage sends facebookexternalhit + Twitterbot): they get the splash without a meta refresh.
PREVIEW_BOTS = re.compile(r"facebookexternalhit|facebot|twitterbot|slackbot|discordbot|telegrambot|whatsapp|linkedinbot|"
                          r"redditbot|embedly|pinterest|skypeuripreview|iframely|mastodon|bluesky|signal|google-pagerenderer|"
                          r"applebot|bot\b|preview", re.I)
# Pages the service worker caches for offline use keep the plain redirect (see _login_required).
NO_SPLASH = {"/plays/new"}
# Files (photos, covers) are never answered with the splash, only with the plain redirect.
NO_SPLASH_PREFIXES = ("/photos/", "/covers/", "/static/")
# Page title and plain-words message for errors raised without one.
ERROR_PAGES = {
    400: ("That didn't go through", "Go back, refresh the page, and try again."),
    403: ("Not allowed", "Your role doesn't allow that. Ask an admin if it should."),
    404: ("Not found", "That page doesn't exist, or it has been removed."),
    405: ("Not found", "That address can't be opened that way."),
    409: ("That didn't go through", ""),
    413: ("Too big", "That file is too big to upload."),
}
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx logs every request URL at INFO; webhook URLs (Discord, ntfy topic, Home Assistant) are secrets in themselves.
logging.getLogger("httpx").setLevel(logging.WARNING)


def run_migrations() -> None:
    from alembic import command
    from alembic.config import Config

    root = Path(__file__).resolve().parent.parent
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    command.upgrade(cfg, "head")


async def _sync_loop():
    s = get_settings()
    interval = max(5, s.authentik_sync_interval_minutes) * 60
    await asyncio.sleep(5)
    while True:
        try:
            def _go():
                with SessionLocal() as db:
                    run_sync(db, s)

            await asyncio.to_thread(_go)
        except Exception:  # logged + recorded in sync_log by run_sync
            pass
        await asyncio.sleep(interval)


async def _backup_loop():
    while True:
        await asyncio.sleep(backup.seconds_until_next())
        try:
            await asyncio.to_thread(backup.run_backup)
        except Exception:
            log.exception("Scheduled backup failed")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    run_migrations()
    if s.dev_mode:
        log.warning("DEV_MODE is on: SSO is bypassed. Never expose this instance.")
    log.info("Serving at %s (put your reverse proxy in front; see README > Reverse proxy)", s.base_url)
    if not s.secure_cookies and s.base_host.split(":")[0] not in ("localhost", "127.0.0.1"):
        log.warning("BASE_URL is plain http on a real hostname: session cookies aren't marked Secure and the "
                    "app can't be installed on phones. Terminate TLS at your proxy and use an https BASE_URL.")
    tasks = []
    if s.sync_enabled and s.authentik_sync_interval_minutes > 0:
        tasks.append(asyncio.create_task(_sync_loop()))
    if s.is_sqlite and s.backup_keep > 0:
        tasks.append(asyncio.create_task(_backup_loop()))
    yield
    for t in tasks:
        t.cancel()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title=s.app_name, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=s.secret_key,
        session_cookie="bg_session",
        max_age=60 * 60 * 24 * 30,
        same_site="lax",
        https_only=s.secure_cookies,
    )
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

    for r in (auth.router, pages.router, plays.router, games.router, players.router, live.router, nights.router, picker.router, polls.router, media.router, games.api, admin.router):
        app.include_router(r)

    @app.exception_handler(auth.ReauthRequired)
    async def _reauth(request: Request, exc):
        # Re-check of the sign-in (silent while the provider remembers them): daily on a page load, or at once when
        # the provider says they signed out. Anything else gets a 401 or a trip through sign-in back to the page.
        if auth.wants_json(request):
            return JSONResponse({"error": "Your sign-in needs a refresh. Reload the page to keep going."},
                                status_code=401)
        nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        if request.method != "GET":
            ref = request.headers.get("referer", "")
            base = get_settings().base_url
            nxt = ref[len(base):] if ref.startswith(base + "/") else "/"
        return RedirectResponse(f"/login?next={quote(nxt, safe='/')}", status_code=303)

    @app.exception_handler(auth.LoginRequired)
    async def _login_required(request: Request, exc):
        if request.url.path.startswith(("/api/", "/export/")) or request.method != "GET":
            return JSONResponse({"error": "login required"}, status_code=401)
        nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        # Link previews (iMessage, WhatsApp, Slack...) never get past a redirect to the identity provider, so signed-out
        # visitors get a small public page carrying the OG card instead; people are forwarded by a meta refresh (none
        # for preview bots). /plays/new keeps the plain redirect: the service worker caches that page for offline use
        # and an older worker would otherwise store the splash. The splash shows no app data.
        ua = request.headers.get("user-agent", "")
        bot = bool(PREVIEW_BOTS.search(ua))
        wants_page = bot or "text/html" in request.headers.get("accept", "")
        if not wants_page or request.url.path in NO_SPLASH or request.url.path.startswith(NO_SPLASH_PREFIXES):
            return RedirectResponse(f"/login?next={quote(nxt, safe='/')}", status_code=303)
        # Someone who just signed out stays on it until they choose to sign in again.
        resp = render(request, "splash.html", {"login_url": f"/login?next={quote(nxt, safe='/')}",
                                               "bot": bot, "signed_out": bool(request.session.get("signed_out"))})
        resp.headers["X-Login-Splash"] = "1"   # sw.js never caches a response carrying this
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def _wants_json(request: Request) -> bool:
        return request.headers.get("accept", "").startswith("application/json") or \
            request.headers.get("content-type", "").startswith("application/json")

    # Starlette's own errors too (an address that doesn't exist, the wrong method), which otherwise came back as raw
    # JSON. An error raised without a message gets plain words instead of the bare HTTP phrase ("Not Found").
    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException):
        if _wants_json(request):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
        title, plain = ERROR_PAGES.get(exc.status_code, ("Something went wrong", ""))
        detail = exc.detail
        if not detail or detail == HTTPStatus(exc.status_code).phrase:
            detail = plain or detail
        return render(request, "error.html", {"title": title, "detail": detail}, exc.status_code)

    # An address or form field that doesn't parse (/games/abc, ?page=x): a page instead of FastAPI's JSON list.
    @app.exception_handler(RequestValidationError)
    async def _bad_request(request: Request, exc: RequestValidationError):
        if _wants_json(request):
            return JSONResponse({"error": "That request wasn't understood.", "detail": jsonable_encoder(exc.errors())},
                                status_code=422)
        if request.method in ("GET", "HEAD"):
            return render(request, "error.html", {"title": ERROR_PAGES[404][0], "detail": ERROR_PAGES[404][1]}, 404)
        return render(request, "error.html", {
            "title": "That didn't go through",
            "detail": "Something in that form wasn't filled in the way it's needed. Go back, check it, and try again.",
        }, 422)

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        # Not for search engines. (Lets the reverse proxy drop its own noindex switch, which also blocks link previews.)
        resp.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
        return resp

    return app


app = create_app()
