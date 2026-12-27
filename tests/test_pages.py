"""How pages present themselves: error pages, titles, labels and the things assistive tech relies on."""
import re

from app.config import get_settings

from .conftest import login


def _title(html: str) -> str:
    return re.search(r"<title>(.*?)</title>", html, re.S).group(1)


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
