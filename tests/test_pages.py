"""How pages present themselves: error pages, titles, labels and the things assistive tech relies on."""
import re

from app.config import get_settings

from .conftest import login


def _title(html: str) -> str:
    return re.search(r"<title>(.*?)</title>", html, re.S).group(1)


def test_unknown_address_gets_the_app_error_page(client):
    # Signed out: still the app's page, with a way to sign in
    r = client.get("/no-such-page")
    assert r.status_code == 404 and "text/html" in r.headers["content-type"]
    assert "<h1>Not found</h1>" in r.text and "doesn&#39;t exist" in r.text and 'href="/login"' in r.text
    assert _title(r.text) == "Not found · Game Night"

    # Signed in: no "Sign in" button, and plain words rather than the bare HTTP phrase
    login(client)
    r = client.get("/no-such-page")
    assert r.status_code == 404 and "Not Found" not in r.text and 'href="/login"' not in r.text

    # A record that doesn't exist, raised without a message, reads the same way
    r = client.get("/games/99999")
    assert r.status_code == 404 and "doesn&#39;t exist" in r.text

    # An address that doesn't parse is a page too, not FastAPI's JSON list of errors
    for url in ("/games/abc", "/plays?page=x"):
        r = client.get(url)
        assert r.status_code == 404 and "<h1>Not found</h1>" in r.text, url

    # Scripts asking for JSON still get JSON
    r = client.get("/no-such-page", headers={"accept": "application/json"})
    assert r.status_code == 404 and r.json() == {"error": "Not Found"}


def test_a_form_post_that_does_not_parse_gets_a_page(client):
    csrf = login(client)
    r = client.post("/plays/abc/delete", data={"csrf": csrf})
    assert r.status_code == 422 and "<h1>That didn&#39;t go through</h1>" in r.text
    r = client.post("/plays/abc/delete", data={"csrf": csrf}, headers={"accept": "application/json"})
    assert r.status_code == 422 and r.json()["error"]


def test_wrong_method_gets_a_page(client):
    login(client)
    r = client.get("/logout")
    assert r.status_code == 405 and "<h1>Not found</h1>" in r.text


def test_game_form_title_is_clean_and_bgg_script_loads(client, monkeypatch):
    login(client)
    monkeypatch.setattr(get_settings(), "bgg_token", "bgg-tok")
    html = client.get("/games/new").text
    assert _title(html) == "Add game · Game Night"
    head = html.split("</head>")[0]
    assert re.search(r'<script src="/static/game-form\.js\?v=\w+" defer></script>', head)

    monkeypatch.setattr(get_settings(), "bgg_token", "")
    assert "game-form.js" not in client.get("/games/new").text


def test_every_page_title_names_the_app(client):
    login(client)
    for url in ("/", "/plays", "/plays/new", "/nights", "/games", "/games/new", "/players", "/pick", "/polls",
                "/live/new", "/admin", "/admin/permissions", "/admin/import", "/offline"):
        r = client.get(url)
        assert r.status_code == 200, url
        t = _title(r.text)
        assert t.endswith("Game Night") and "<" not in t, (url, t)


def test_pages_have_a_skip_link_and_mark_the_current_tab(client):
    login(client)
    html = client.get("/games").text
    assert '<a class="skip" href="#main">Skip to content</a>' in html and '<main id="main"' in html
    assert re.search(r'<a href="/games" class="on" aria-current="page">Games</a>', html)
    assert html.count('aria-current="page"') == 1


def test_form_controls_have_names(client):
    """Every visible input, select and textarea on the main pages has a label, an aria-label or a title."""
    login(client)
    for url in ("/plays", "/plays/new", "/games/new", "/players", "/pick", "/live/new", "/admin", "/admin/permissions",
                "/admin/import", "/login"):
        html = client.get(url).text
        labelled = set(re.findall(r'<label[^>]*\bfor="([^"]+)"', html))
        for tag in re.findall(r"<(?:input|select|textarea)\b[^>]*>", html):
            if re.search(r'type="(hidden|submit|checkbox|radio)"', tag):
                continue  # checkboxes and radios sit inside their <label>
            if "aria-label=" in tag or "title=" in tag:
                continue
            m = re.search(r'\bid="([^"]+)"', tag)
            assert m and m.group(1) in labelled, (url, tag)
