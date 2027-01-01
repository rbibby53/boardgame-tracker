"""Scores from a photo of the paper score pad: what is sent, how the answer is cleaned up, and what happens
when Claude can't answer (fake API client, no network)."""
import base64
import io
import json
import types

import anthropic
import pytest
from PIL import Image

try:  # the Anthropic SDK builds its errors on httpx2 when that is what it was installed with
    import httpx2 as sdk_httpx
except ImportError:  # pragma: no cover
    import httpx as sdk_httpx

from .conftest import login

REQ = sdk_httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def photo(size=(3000, 2000), fmt="PNG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (250, 250, 240)).save(out, fmt)
    return out.getvalue()


class FakeClaude:
    """Stands in for anthropic.Anthropic(): .messages.create() returns a reply or raises."""

    def __init__(self):
        self.reply, self.error, self.stop_reason, self.calls = {"players": [], "readable": False, "note": ""}, None, "end_turn", []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        if self.error is not None:
            raise self.error
        return types.SimpleNamespace(stop_reason=self.stop_reason,
                                     content=[types.SimpleNamespace(type="thinking", thinking=""),
                                              types.SimpleNamespace(type="text", text=json.dumps(self.reply))])


@pytest.fixture()
def ai(client, monkeypatch):
    from app import claude
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "anthropic_api_key", "test-key")
    claude.reset()
    fc = FakeClaude()
    monkeypatch.setattr(claude, "_client", lambda: fc)
    yield client, fc, {"X-CSRF-Token": login(client), "Accept": "application/json"}
    claude.reset()


def send(c, h, data=None, name="pad.png"):
    return c.post("/plays/scan", files={"photo": (name, data if data is not None else photo(), "image/png")}, headers=h)


def test_off_without_a_key(client):
    h = {"X-CSRF-Token": login(client), "Accept": "application/json"}
    assert 'id="scanBox"' not in client.get("/plays/new").text
    assert send(client, h).status_code == 404


def test_photo_is_resized_and_the_answer_cleaned(ai):
    c, fc, h = ai
    assert 'id="scanBox"' in c.get("/plays/new").text
    fc.reply = {"players": [{"name": "  Ryan ", "total": 42.0, "rounds": [10, 12.5, 19.5]},
                            {"name": "Gma", "total": -3, "rounds": [1, -2, -2]},
                            {"name": "", "total": 5, "rounds": []}], "readable": True, "note": ""}
    r = send(c, h)
    assert r.status_code == 200, r.text
    assert r.json() == {"players": [{"name": "Ryan", "total": 42, "rounds": [10, 12.5, 19.5]},
                                    {"name": "Gma", "total": -3, "rounds": [1, -2, -2]}], "readable": True, "note": ""}
    sent = fc.calls[0]
    assert sent["model"] == "claude-haiku-5-5" and sent["output_config"]["format"]["type"] == "json_schema"
    img = sent["messages"][0]["content"][0]
    assert img["type"] == "image" and img["source"]["media_type"] == "image/jpeg"
    im = Image.open(io.BytesIO(base64.standard_b64decode(img["source"]["data"])))
    assert im.format == "JPEG" and max(im.size) == 1568  # scaled down, re-encoded: no location or device data
    # nothing from the database goes along: only the photo and the fixed instructions
    assert "Tester" not in json.dumps(sent["messages"]) and "Tester" not in sent["system"]


def test_uneven_rounds_fall_back_to_totals(ai):
    c, fc, h = ai
    fc.reply = {"players": [{"name": "A", "total": 9, "rounds": [4, 5]}, {"name": "B", "total": 7, "rounds": [7]}],
                "readable": False, "note": "B's second round is smudged."}
    j = send(c, h).json()
    assert [p["rounds"] for p in j["players"]] == [[], []] and [p["total"] for p in j["players"]] == [9, 7]
    assert j["readable"] is False and j["note"] == "B's second round is smudged."


def test_bad_files_and_failures_are_plain(ai):
    c, fc, h = ai
    r = send(c, h, b"not an image", "notes.txt")
    assert r.status_code == 400 and "isn't an image" in r.json()["error"] and not fc.calls
    assert c.post("/plays/scan", headers=h).status_code == 400
    fc.stop_reason = "refusal"
    r = send(c, h)
    assert r.status_code == 503 and "Type the scores in" in r.json()["error"]
    fc.stop_reason = "end_turn"
    fc.error = anthropic.PaymentRequiredError("budget", response=sdk_httpx.Response(402, request=REQ), body=None)
    n = len(fc.calls)
    assert send(c, h).status_code == 503
    fc.error = None
    assert send(c, h).status_code == 503 and len(fc.calls) == n + 1  # paused after a spent budget: not asked again


def test_daily_limit_and_permission(ai, monkeypatch):
    c, fc, h = ai
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "claude_daily_limit", 1)
    fc.reply = {"players": [{"name": "A", "total": 1, "rounds": []}], "readable": True, "note": ""}
    assert send(c, h).status_code == 200
    r = send(c, h)
    assert r.status_code == 503 and "enough photos for today" in r.json()["error"] and len(fc.calls) == 1
    # without the CSRF token nothing is read
    assert c.post("/plays/scan", files={"photo": ("p.png", photo(), "image/png")}, headers={"Accept": "application/json"}).status_code == 400
