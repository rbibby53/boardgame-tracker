from app.auth import _safe_next


def test_safe_next_keeps_local_paths():
    assert _safe_next("/plays/new") == "/plays/new"
    assert _safe_next("/games?shelf=true&q=a") == "/games?shelf=true&q=a"
    assert _safe_next(None) == "/" and _safe_next("") == "/"


def test_safe_next_refuses_other_sites():
    for bad in ("//evil.example", "https://evil.example", "/\\evil.example", "/\t/evil.example",
                "/\n/evil.example", "/\r\nLocation: https://evil.example", "evil.example", "/\x7f/evil"):
        assert _safe_next(bad) == "/", repr(bad)
