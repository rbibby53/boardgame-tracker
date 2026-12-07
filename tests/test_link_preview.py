"""Link previews: signed-out visitors get a public splash carrying the OG card (no app data)."""

IMESSAGE = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_11_1) AppleWebKit/601.2.4 (KHTML, like Gecko) "
            "Version/9.0.1 Safari/601.2.4 facebookexternalhit/1.1 Facebot Twitterbot/1.0")


def test_signed_out_gets_splash_with_og_card(client):
    r = client.get("/games?shelf=true", headers={"Accept": "text/html,application/xhtml+xml"}, follow_redirects=False)
    assert r.status_code == 200
    assert r.headers["x-login-splash"] == "1" and r.headers["cache-control"] == "no-store"
    assert 'property="og:image" content="http://testserver/static/og.png"' in r.text
    assert 'name="twitter:card" content="summary_large_image"' in r.text
    assert 'http-equiv="refresh" content="0;url=/login?next=/games%3Fshelf%3Dtrue"' in r.text
    assert "<table" not in r.text and "/plays/" not in r.text.split("</head>")[1]  # nothing from the app


def test_preview_bots_get_no_refresh(client):
    for ua in (IMESSAGE, "WhatsApp/2.23.20.0", "Slackbot-LinkExpanding 1.0", "Discordbot/2.0", "TelegramBot (like TwitterBot)"):
        r = client.get("/", headers={"User-Agent": ua})
        assert r.status_code == 200 and "og:title" in r.text and "http-equiv" not in r.text, ua


def test_offline_cached_page_keeps_redirect(client):
    # sw.js caches /plays/new for offline use; an older worker must never store the splash there.
    r = client.get("/plays/new", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/plays/new"


def test_card_image_and_robots_header(client):
    r = client.get("/static/og.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert client.get("/healthz").headers["x-robots-tag"] == "noindex, nofollow"
    assert 'X-Login-Splash' in open("app/static/sw.js").read()


def test_signed_in_still_normal(client):
    from .conftest import login
    login(client)
    r = client.get("/")
    assert r.status_code == 200 and "x-login-splash" not in r.headers and "og:image" in r.text


def test_files_and_non_page_requests_keep_redirect(client):
    for path in ("/photos/abc", "/photos/abc/thumb", "/covers/1"):
        r = client.get(path, headers={"Accept": "text/html", "User-Agent": "WhatsApp/2"}, follow_redirects=False)
        assert r.status_code in (303, 401) and "x-login-splash" not in r.headers, path
    r = client.get("/games", headers={"Accept": "image/avif,image/webp,*/*"}, follow_redirects=False)
    assert r.status_code == 303
