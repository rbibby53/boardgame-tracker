""""Help us pick" and "How do you play?": what is sent, how the answer is checked, and what happens when Claude
can't answer (fake API client, no network)."""
import json
import types
from datetime import datetime

import pytest

from app.models import Game, Play, PlaySeat, Player

from .conftest import login


class FakeClaude:
    def __init__(self):
        self.reply, self.stop_reason, self.calls = {"picks": [], "note": ""}, "end_turn", []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        return types.SimpleNamespace(stop_reason=self.stop_reason,
                                     content=[types.SimpleNamespace(type="text", text=json.dumps(self.reply))])


@pytest.fixture()
def ai(client, db, monkeypatch):
    from app import claude, suggest
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "anthropic_api_key", "test-key")
    claude.reset()
    suggest.reset()
    fc = FakeClaude()
    monkeypatch.setattr(claude, "_client", lambda: fc)
    h = {"X-CSRF-Token": login(client), "Accept": "application/json"}
    p = Player(display_name="Secret Name")
    quick = Game(name="Quick", min_players=2, max_players=5, play_time_min=20, year=2019)
    long = Game(name="Long", min_players=1, max_players=4, play_time_min=180)
    duo = Game(name="Duo", min_players=2, max_players=2, play_time_min=15)
    db.add_all([p, quick, long, duo])
    db.commit()
    pl = Play(game=quick, played_at=datetime(2026, 1, 1), duration_min=25)
    pl.seats.append(PlaySeat(player=p))
    db.add(pl)
    db.commit()
    yield client, fc, h, {"quick": quick.id, "long": long.id, "duo": duo.id}
    claude.reset()
    suggest.reset()


def test_off_without_a_key(client, db):
    h = {"X-CSRF-Token": login(client), "Accept": "application/json"}
    g = Game(name="Quick")
    db.add(g)
    db.commit()
    assert 'id="wishForm"' not in client.get("/pick").text
    assert 'id="teachBtn"' not in client.get(f"/games/{g.id}").text
    assert client.post("/pick/suggest", json={"wish": "something fun"}, headers=h).status_code == 404
    assert client.post(f"/games/{g.id}/teach", headers=h).status_code == 404


def test_picks_come_only_from_the_filtered_list(ai):
    c, fc, h, ids = ai
    assert 'id="wishForm"' in c.get("/pick").text
    fc.reply = {"picks": [{"id": ids["quick"], "why": " Fast  and light. ", "how": "A card game."},
                          {"id": ids["long"], "why": "too long, filtered out", "how": ""},
                          {"id": 99999, "why": "invented", "how": ""},
                          {"id": ids["quick"], "why": "again", "how": ""}], "note": ""}
    r = c.post("/pick/suggest", json={"wish": "quick and silly", "players": "4", "minutes": "60"}, headers=h)
    assert r.status_code == 200, r.text
    j = r.json()
    assert [p["name"] for p in j["picks"]] == ["Quick"] and j["picks"][0]["why"] == "Fast and light."
    assert j["picks"][0]["last"] == "2026-01-01" and j["considered"] == 1
    sent = json.loads(fc.calls[0]["messages"][0]["content"])
    assert sent["wish"] == "quick and silly" and sent["players_tonight"] == 4
    assert [g["name"] for g in sent["shortlist"]] == ["Quick"]  # Long is over an hour, Duo is for two
    assert sent["shortlist"][0]["times_played"] == 1 and sent["shortlist"][0]["last_played"] == "2026-01-01"
    assert "Secret Name" not in json.dumps(fc.calls[0]["messages"])  # no player names leave
    assert fc.calls[0]["output_config"]["format"]["type"] == "json_schema"


def test_pick_needs_a_wish_and_games(ai):
    c, fc, h, _ = ai
    assert c.post("/pick/suggest", json={"wish": " "}, headers=h).status_code == 400
    assert c.post("/pick/suggest", json={"wish": "anything", "players": "12"}, headers=h).status_code == 400
    assert not fc.calls
    assert c.post("/pick/suggest", json={"wish": "anything"}).status_code == 400  # no CSRF token
    fc.reply = {"picks": [], "note": "Nothing here is a co-op."}
    j = c.post("/pick/suggest", json={"wish": "a co-op"}, headers=h).json()
    assert j["picks"] == [] and j["note"] == "Nothing here is a co-op."
    fc.stop_reason = "refusal"
    r = c.post("/pick/suggest", json={"wish": "a co-op"}, headers=h)
    assert r.status_code == 503 and "list below" in r.json()["error"]


def test_teach_is_cached_and_admits_not_knowing(ai):
    c, fc, h, ids = ai
    assert 'id="teachBtn"' in c.get(f"/games/{ids['quick']}").text
    fc.reply = {"known": True, "summary": "Race to empty your hand.", "setup": ["Deal seven cards each."],
                "turn": ["Play a card.", ""], "end": "First to 100 wins.", "forgotten": ["a", "b", "c", "d"]}
    j = c.post(f"/games/{ids['quick']}/teach", headers=h).json()
    assert j["known"] and j["turn"] == ["Play a card."] and j["forgotten"] == ["a", "b", "c"]
    sent = json.loads(fc.calls[0]["messages"][0]["content"])
    assert sent["name"] == "Quick" and sent["year"] == 2019 and "Secret Name" not in json.dumps(sent)
    assert c.post(f"/games/{ids['quick']}/teach", headers=h).json() == j and len(fc.calls) == 1  # from the cache
    fc.reply = {"known": False, "summary": "made up anyway", "setup": ["x"], "turn": ["y"], "end": "z", "forgotten": []}
    j = c.post(f"/games/{ids['duo']}/teach", headers=h).json()
    assert j == {"known": False, "summary": "", "setup": [], "turn": [], "end": "", "forgotten": []}
    assert c.post("/games/99999/teach", headers=h).status_code == 404
