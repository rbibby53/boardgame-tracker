import httpx
import pytest
import respx
from sqlalchemy import select

from app.authentik import SyncError, run_sync
from app.auth import upsert_from_claims
from app.config import get_settings
from app.models import Player, SyncLog

URL = "https://auth.example.test/api/v3/core/users/"


def ak_user(pk, username, name, groups=(), uid=None, avatar=""):
    return {"pk": pk, "username": username, "name": name, "email": f"{username}@example.test",
            "uid": uid or f"hash-{pk}", "uuid": f"uuid-{pk}", "avatar": avatar, "is_superuser": False,
            "groups_obj": [{"name": g} for g in groups], "attributes": {}}


def page(results, nxt=0):
    return httpx.Response(200, json={"pagination": {"next": nxt, "current": 1}, "results": results})


@respx.mock
def test_sync_paginates_creates_and_sets_admin(db):
    route = respx.get(URL).mock(side_effect=[
        page([ak_user(1, "ryan", "Ryan B", groups=["Game Night", "Game Admins"],
                      avatar="https://gravatar.test/a.png")], nxt=2),
        page([ak_user(2, "sarah", "Sarah", groups=["Game Night"])]),
    ])
    res = run_sync(db, get_settings())
    assert (res.created, res.updated, res.total) == (2, 0, 2)
    q = route.calls[0].request.url.params
    assert q.get_list("groups_by_name") == ["Game Night"]
    assert set(q.get_list("type")) == {"internal", "external"}
    ryan = db.scalar(select(Player).where(Player.username == "ryan"))
    assert ryan.sub == "hash-1" and ryan.is_admin and ryan.avatar_url.startswith("https://")
    assert not db.scalar(select(Player).where(Player.username == "sarah")).is_admin


@respx.mock
def test_sync_deactivates_removed_users_but_keeps_guests(db):
    db.add(Player(display_name="Guest", source="local"))
    db.commit()
    respx.get(URL).mock(return_value=page([ak_user(1, "ryan", "Ryan"), ak_user(2, "sarah", "Sarah")]))
    run_sync(db, get_settings())
    respx.get(URL).mock(return_value=page([ak_user(1, "ryan", "Ryan")]))
    res = run_sync(db, get_settings())
    assert res.deactivated == 1
    assert not db.scalar(select(Player).where(Player.username == "sarah")).is_active
    assert db.scalar(select(Player).where(Player.display_name == "Guest")).is_active


@respx.mock
def test_empty_result_does_not_wipe_roster(db):
    respx.get(URL).mock(return_value=page([ak_user(1, "ryan", "Ryan")]))
    run_sync(db, get_settings())
    respx.get(URL).mock(return_value=page([]))
    with pytest.raises(SyncError):
        run_sync(db, get_settings())
    assert db.scalar(select(Player).where(Player.username == "ryan")).is_active
    assert db.scalars(select(SyncLog).order_by(SyncLog.id.desc())).first().ok is False


@respx.mock
def test_auth_error_is_clear(db):
    respx.get(URL).mock(return_value=httpx.Response(403, json={"detail": "nope"}))
    with pytest.raises(SyncError, match="403"):
        run_sync(db, get_settings())


@respx.mock
def test_login_links_to_synced_player(db):
    respx.get(URL).mock(return_value=page([ak_user(7, "mike", "Mike", groups=["Game Night"])]))
    run_sync(db, get_settings())
    p = upsert_from_claims(db, {"sub": "hash-7", "preferred_username": "mike", "name": "Mike T",
                                "email": "mike@example.test", "groups": ["Game Night", "Game Admins"]})
    assert p.username == "mike" and p.display_name == "Mike T" and p.is_admin
    assert len(db.scalars(select(Player)).all()) == 1


def test_callback_route_logs_in(client, monkeypatch):
    from app import auth

    class FakeClient:
        async def authorize_access_token(self, request):
            return {"userinfo": {"sub": "abc", "preferred_username": "jen", "name": "Jen", "groups": []}}

        async def userinfo(self, token):
            return {"email": "jen@example.test"}

    monkeypatch.setattr(auth, "_client", lambda: FakeClient())
    r = client.get("/auth/callback?code=c&state=s", follow_redirects=False)
    assert r.status_code == 303
    assert "Jen" in client.get("/").text


def test_login_cannot_take_over_a_player_by_email(db):
    """Emails aren't unique in Authentik and people can edit their own: a new subject claiming someone's email
    gets their own player, not that person's (and not their admin role)."""
    ryan = upsert_from_claims(db, {"sub": "hash-1", "preferred_username": "ryan", "email": "ryan@example.test",
                                   "groups": ["Game Admins"]})
    assert ryan.is_admin
    other = upsert_from_claims(db, {"sub": "hash-99", "preferred_username": "mallory", "email": "Ryan@example.test"})
    assert other.id != ryan.id and not other.is_admin
    db.refresh(ryan)
    assert ryan.sub == "hash-1" and ryan.username == "ryan" and ryan.is_admin
    # the same subject signing in again still finds its own player
    assert upsert_from_claims(db, {"sub": "hash-1", "preferred_username": "ryan"}).id == ryan.id
    # a row with no subject yet is still linked by email
    db.add(Player(source="sso", display_name="Old", email="old@example.test"))
    db.commit()
    linked = upsert_from_claims(db, {"sub": "hash-5", "email": "OLD@example.test"})
    assert linked.display_name == "Old" and linked.sub == "hash-5"


def test_preferred_name_from_sign_in_and_sync(db):
    """A person's preferred name (OIDC `nickname`, Authentik attribute `nickname`) is shown instead of the full name."""
    claims = {"sub": "hash-8", "preferred_username": "robert.b", "name": "Robert Bibby", "email": "rob@example.test"}
    p = upsert_from_claims(db, {**claims, "nickname": "  Bobby \n B "})
    assert p.display_name == "Bobby B" and p.username == "robert.b"
    # Authentik's default profile scope sends the username as `nickname`: not a preferred name
    assert upsert_from_claims(db, {**claims, "nickname": "Robert.B"}).display_name == "Robert Bibby"
    # no nickname at all: the full name, as before
    assert upsert_from_claims(db, claims).display_name == "Robert Bibby"
    # without preferred_username the nickname is the username, never the display name
    q = upsert_from_claims(db, {"sub": "hash-9", "nickname": "casey", "name": "Casey Wood"})
    assert q.username == "casey" and q.display_name == "Casey Wood"


@respx.mock
def test_sync_keeps_the_preferred_name(db):
    bob = ak_user(8, "robert.b", "Robert Bibby", groups=["Game Night"])
    bob["attributes"] = {"nickname": "Bobby"}
    respx.get(URL).mock(return_value=page([bob, ak_user(9, "sarah", "Sarah", groups=["Game Night"])]))
    run_sync(db, get_settings())
    names = {p.username: p.display_name for p in db.scalars(select(Player)).all()}
    assert names == {"robert.b": "Bobby", "sarah": "Sarah"}


@respx.mock
def test_sync_ignores_a_nickname_that_is_only_the_username(db):
    bob = ak_user(8, "robert.b", "Robert Bibby", groups=["Game Night"])
    bob["attributes"] = {"nickname": "Robert.B"}
    respx.get(URL).mock(return_value=page([bob]))
    run_sync(db, get_settings())
    assert db.scalar(select(Player)).display_name == "Robert Bibby"  # the same name sign-in would give


def test_player_is_found_by_nickname_or_full_name(client, db):
    from tests.conftest import login

    csrf = login(client, "Ryan")
    bob = upsert_from_claims(db, {"sub": "h1", "preferred_username": "rb_77", "name": "Robert Bibby", "nickname": "Bobby"})
    upsert_from_claims(db, {"sub": "h2", "preferred_username": "casey", "name": "Casey Wood"})
    assert (bob.display_name, bob.full_name) == ("Bobby", "Robert Bibby")
    for q in ("bobby", "ROBERT", "robert bibby", "Bobby Bibby", "rb_77"):
        html = client.get("/players", params={"q": q}).text
        assert f'href="/players/{bob.id}"' in html and "casey" not in html, q
    assert "Nobody matches" in client.get("/players", params={"q": "Robert Wood"}).text
    assert "Robert Bibby" in client.get("/plays/new").text  # what "Find a player" looks through

    # typed as a guest by full name: the same person, not a second one
    r = client.post("/players", json={"name": "robert bibby"}, headers={"X-CSRF-Token": csrf}).json()
    assert r["id"] == bob.id and r["existing"] and r["name"] == "Bobby"

    # admins see the full name; other players don't
    assert "Robert Bibby" in client.get(f"/players/{bob.id}").text
    login(client, "Pat")
    pat = db.scalar(select(Player).where(Player.display_name == "Pat"))
    pat.is_admin = False
    db.commit()
    for url in ("/players", f"/players/{bob.id}"):
        assert "Robert" not in client.get(url).text, url


def test_import_and_live_night_know_people_by_full_name(client, db):
    from app import importer
    from app.models import LiveNight
    from tests.conftest import login

    csrf = login(client, "Ryan")
    bob = upsert_from_claims(db, {"sub": "h1", "preferred_username": "robert.b", "name": "Robert Bibby", "nickname": "Bobby"})
    _, by_name = importer._player_index(db)
    assert by_name["robert bibby"].id == by_name["bobby"].id == bob.id

    client.post("/live", data={"csrf": csrf, "title": "Friday"})
    night = db.scalar(select(LiveNight))
    client.post(f"/live/{night.id}/people", data={"csrf": csrf, "guest": "Robert Bibby"})
    db.expire_all()
    assert bob.id in {m.player_id for m in night.here}
    assert db.scalar(select(Player).where(Player.source == "local", Player.display_name == "Robert Bibby")) is None
