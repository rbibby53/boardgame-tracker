"""Sign-in through the provider: the whole flow against a pretend one, the daily re-check, the provider's
back-channel logout, and signing out."""
import base64
import json
import time
from urllib.parse import parse_qs, urlparse

import pytest
import respx
from httpx import Response
from itsdangerous import TimestampSigner
from joserfc import jwt
from joserfc.jwk import OctKey, RSAKey
from sqlalchemy import select

from app import auth
from app.config import get_settings
from app.models import Player
from tests.conftest import csrf_of, login

ISSUER = "https://auth.test/application/o/boardgames/"
LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"


class Provider:
    """The provider's side: its signing key, and the tokens it would send."""
    client_id = "boardgames"

    def __init__(self):
        self.key = RSAKey.generate_key(2048, parameters={"kid": "k1"})

    async def load_server_metadata(self):
        return {"issuer": ISSUER, "id_token_signing_alg_values_supported": ["RS256"]}

    async def fetch_jwk_set(self, force=False):
        return {"keys": [self.key.as_dict(private=False)]}

    def token(self, key=None, alg="RS256", **changes):
        claims = {"iss": ISSUER, "aud": self.client_id, "iat": int(time.time()), "jti": "j1", "sub": "abc",
                  "sid": "s1", "events": {LOGOUT_EVENT: {}}}
        claims.update(changes)
        return jwt.encode({"alg": alg, "kid": "k1"}, {k: v for k, v in claims.items() if v is not None},
                          key or self.key)


# The sign-in library (Authlib) uses httpx2 when it is installed, which it is since the Anthropic SDK came in;
# respx only patches httpx. Mocking one layer down, at the connection pool, catches either.
try:
    import httpcore2  # noqa: F401
    from respx.mocks import HTTPCoreMocker

    class HTTPCore2Mocker(HTTPCoreMocker):  # registers itself with respx under its name
        name = "httpcore2"
        targets = [t.replace("httpcore.", "httpcore2.", 1) for t in HTTPCoreMocker.targets]

    _LAYER = "httpcore2"
except ImportError:
    _LAYER = "httpcore"
provider_net = respx.mock(using=_LAYER, assert_all_called=False)


@pytest.fixture()
def provider(client, monkeypatch):
    """Logout tokens are checked against this provider's keys (sign-in itself stays on the dev picker)."""
    p = Provider()
    monkeypatch.setattr(get_settings(), "oidc_issuer", ISSUER)
    monkeypatch.setattr(get_settings(), "oidc_client_id", p.client_id)
    monkeypatch.setattr(auth, "_client", lambda: p)
    return p


def give_sub(db, name, sub):
    p = db.scalar(select(Player).where(Player.display_name == name))
    p.sub = sub
    db.commit()


def test_daily_recheck_waits_for_a_page_load(client, monkeypatch):
    tok = login(client)
    assert client.get("/games", follow_redirects=False).status_code == 200
    start = time.time()
    monkeypatch.setattr(auth.time, "time", lambda: start + 25 * 3600)
    r = client.get("/games?q=azul", follow_redirects=False)                 # page load: back through sign-in
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/games%3Fq%3Dazul"
    # saving something keeps working until the next page load, so nothing typed is lost...
    r = client.post("/games", data={"csrf": tok, "name": "Azul"}, follow_redirects=False)
    assert r.status_code == 303 and "/login" not in r.headers["location"]
    # ...but only for as long again
    monkeypatch.setattr(auth.time, "time", lambda: start + 49 * 3600)
    r = client.post("/games", data={"csrf": tok, "name": "Wingspan"}, headers={"Referer": "http://testserver/games/new"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/games/new"
    r = client.get("/api/bgg/search?q=a", headers={"Accept": "application/json"})
    assert r.status_code == 401 and "Reload" in r.json()["error"]
    # signing in again resets the clock
    client.post("/dev-login", data={"new_name": "Tester Two"})
    assert client.get("/games", follow_redirects=False).status_code == 200


def forget_when_they_signed_in(client, cookie="bg_session"):
    """Rewrite the session cookie as one from before sign-ins were timed: the same session without auth_at."""
    signer = TimestampSigner(get_settings().secret_key)
    data = json.loads(base64.b64decode(signer.unsign(client.cookies.get(cookie))))
    del data["auth_at"]
    client.cookies.delete(cookie)  # replace it: a second cookie of that name would leave the old one in use
    client.cookies.set(cookie, signer.sign(base64.b64encode(json.dumps(data).encode())).decode())


def test_a_session_from_before_the_upgrade_is_rechecked_on_a_page_load(client):
    tok = login(client)
    forget_when_they_signed_in(client)
    r = client.post("/games", data={"csrf": tok, "name": "Azul"}, follow_redirects=False)
    assert r.status_code == 303 and "/login" not in r.headers["location"]
    r = client.get("/games", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/games"


def test_recheck_can_be_turned_off(client, monkeypatch):
    login(client)
    monkeypatch.setattr(get_settings(), "reauth_hours", 0)
    start = time.time()
    monkeypatch.setattr(auth.time, "time", lambda: start + 20 * 24 * 3600)
    assert client.get("/games", follow_redirects=False).status_code == 200


def test_backchannel_logout_ends_that_persons_sessions(client, db, provider):
    """Signing out of the provider (or being deactivated there) ends the sessions here, for that person only."""
    tok = login(client, "Ryan")
    give_sub(db, "Ryan", "abc")
    db.add(Player(display_name="Morgan", source="sso", sub="other"))
    db.commit()

    r = client.post("/auth/backchannel-logout", data={"logout_token": provider.token(sub="other")})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert client.get("/games", follow_redirects=False).status_code == 200   # someone else's logout: still in

    assert client.post("/auth/backchannel-logout", data={"logout_token": provider.token()}).status_code == 200
    r = client.get("/games", follow_redirects=False)                         # at once, and for saving too
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/games"
    r = client.post("/games", data={"csrf": tok, "name": "Azul"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    client.post("/dev-login", data={"player_id": str(db.scalar(select(Player.id).where(Player.sub == "abc")))})
    assert client.get("/games", follow_redirects=False).status_code == 200   # a fresh sign-in counts again


def test_backchannel_logout_refuses_bad_tokens(client, db, provider):
    login(client, "Ryan")
    give_sub(db, "Ryan", "abc")
    bad = [
        "",                                                             # nothing sent
        "not-a-token",
        provider.token(key=RSAKey.generate_key(2048)),                  # signed by someone else
        provider.token(key=OctKey.import_key("s" * 40), alg="HS256"),   # shared-secret signature
        provider.token(aud="another-app"),
        provider.token(iss="https://evil.test/"),
        provider.token(events={"something-else": {}}),
        provider.token(events=None),
        provider.token(nonce="n"),                                      # an ID token, replayed as a logout token
        provider.token(sub=None),
        provider.token(exp=1),
    ]
    for t in bad:
        assert client.post("/auth/backchannel-logout", data={"logout_token": t}).status_code == 400, t
    assert client.get("/games", follow_redirects=False).status_code == 200   # and nobody was signed out


def test_signing_out_stays_signed_out(client):
    """The signed-out page must not forward to sign-in: the provider would sign the person straight back in."""
    tok = login(client)
    client.post("/logout", data={"csrf": tok}, follow_redirects=False)
    html = client.get("/", headers={"accept": "text/html"}).text
    assert "You're signed out" in html and "http-equiv" not in html and "Sign in again" in html
    client.get("/login")                                                     # choosing to sign in clears it
    client.cookies.clear()
    assert "http-equiv" in client.get("/", headers={"accept": "text/html"}).text


def test_groups_claim_can_be_renamed_or_a_single_string(db, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "oidc_groups_claim", "all_groups")
    p = auth.upsert_from_claims(db, {"sub": "z", "preferred_username": "zed", "groups": ["Kids"],
                                     "all_groups": ["Kids", "Game Admins"]})
    assert p.is_admin and p.groups == '["Game Admins", "Kids"]'
    monkeypatch.setattr(s, "oidc_groups_claim", "groups")
    p = auth.upsert_from_claims(db, {"sub": "y", "preferred_username": "why", "groups": "Game Admins"})
    assert p.is_admin


# ---------------------------------------------------------------- the real flow, against a pretend provider


@pytest.fixture()
def sso(client, monkeypatch):
    """The app as deployed: DEV_MODE off, a fresh OIDC client pointed at the pretend provider."""
    from authlib.integrations.starlette_client import OAuth
    s = get_settings()
    for k, v in {"dev_mode": False, "oidc_issuer": ISSUER, "oidc_client_id": "boardgames", "oidc_client_secret": "shh",
                 "oidc_allowed_group": "Board Gamers"}.items():
        monkeypatch.setattr(s, k, v)
    monkeypatch.setattr(auth, "oauth", OAuth())
    monkeypatch.setattr(auth, "_registered", False)
    return client


def pretend_provider(provider, claims):
    provider_net.get(ISSUER + ".well-known/openid-configuration").mock(return_value=Response(200, json={
        "issuer": ISSUER, "authorization_endpoint": ISSUER + "authorize", "token_endpoint": ISSUER + "token",
        "userinfo_endpoint": ISSUER + "userinfo", "jwks_uri": ISSUER + "jwks",
        "end_session_endpoint": ISSUER + "end-session/", "id_token_signing_alg_values_supported": ["RS256"]}))
    provider_net.get(ISSUER + "jwks").mock(return_value=Response(200, json={"keys": [provider.key.as_dict(private=False)]}))
    provider_net.get(ISSUER + "userinfo").mock(return_value=Response(200, json={"sub": claims["sub"]}))
    state = {}

    def token(request):
        assert parse_qs(request.content.decode())["code_verifier"]                # PKCE
        idt = provider.token(events=None, jti=None, nonce=state["nonce"], exp=int(time.time()) + 300, **claims)
        return Response(200, json={"access_token": "at", "token_type": "Bearer", "id_token": idt})

    provider_net.post(ISSUER + "token").mock(side_effect=token)
    return state


def start_sign_in(c, state, nxt="/"):
    r = c.get(f"/login?next={nxt}", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith(ISSUER + "authorize")
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["redirect_uri"] == ["http://testserver/auth/callback"]
    state["nonce"] = q["nonce"][0]
    return q["state"][0]


@provider_net
def test_sign_in_through_the_provider(sso):
    c, p = sso, Provider()
    state = pretend_provider(p, {"sub": "abc", "preferred_username": "rb", "name": "Ryan B", "email": "r@example.test",
                                 "groups": ["Board Gamers", "Game Admins"]})
    st = start_sign_in(c, state, "/games")
    r = c.get(f"/auth/callback?code=c1&state={st}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/games"            # back where they were headed
    assert c.get("/admin").status_code == 200                                     # an admin, from the group

    # the provider says they signed out: this browser goes back through sign-in
    assert c.post("/auth/backchannel-logout", data={"logout_token": p.token()}).status_code == 200
    r = c.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/admin"

    # signing out here goes to the provider's end-session, then the signed-out page stays put
    st = start_sign_in(c, state)
    c.get(f"/auth/callback?code=c2&state={st}", follow_redirects=False)
    r = c.post("/logout", data={"csrf": csrf_of(c)}, follow_redirects=False)
    assert r.headers["location"].startswith(ISSUER + "end-session/?client_id=boardgames&post_logout_redirect_uri=")
    assert "You're signed out" in c.get("/", headers={"accept": "text/html"}).text


@provider_net
def test_sign_in_refusals(sso):
    c, p = sso, Provider()
    state = pretend_provider(p, {"sub": "nope", "preferred_username": "stranger", "groups": ["Elsewhere"]})
    st = start_sign_in(c, state)
    r = c.get(f"/auth/callback?code=c1&state={st}", follow_redirects=False)
    assert r.status_code == 403 and "Board Gamers" in r.text                      # not in the allowed group
    assert c.get("/games", follow_redirects=False).status_code == 303             # and not signed in

    start_sign_in(c, state, "/games")
    r = c.get("/auth/callback?code=c1&state=made-up")                             # a stale or forged answer
    assert r.status_code == 400 and 'href="/login?next=/games"' in r.text and "Try again" in r.text
    r = c.get("/auth/callback?error=access_denied&error_description=nope&state=x")
    assert r.status_code == 400 and "cancelled" in r.text
    r = c.get("/auth/callback", follow_redirects=False)                           # opened by hand: start over
    assert r.status_code == 303 and r.headers["location"] == "/login"


@provider_net
def test_sign_in_when_the_provider_is_down(sso):
    provider_net.get(ISSUER + ".well-known/openid-configuration").mock(return_value=Response(503))
    r = sso.get("/login?next=/games")
    assert r.status_code == 502 and "answering right now" in r.text and 'href="/login?next=/games"' in r.text


def test_background_fetches_dont_count_as_a_page_load(client, monkeypatch):
    """The live game night panel refreshes itself; that must not be answered with a trip through sign-in."""
    login(client)
    start = time.time()
    monkeypatch.setattr(auth.time, "time", lambda: start + 25 * 3600)
    fetched = {"Sec-Fetch-Mode": "cors", "Accept": "text/html"}
    assert client.get("/games", headers=fetched, follow_redirects=False).status_code == 200
    r = client.get("/games", headers={"Sec-Fetch-Mode": "navigate"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    monkeypatch.setattr(auth.time, "time", lambda: start + 49 * 3600)           # past the grace: told to reload
    assert client.get("/games", headers=fetched, follow_redirects=False).status_code == 401
