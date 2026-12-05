"""Building blocks of the web sign-in: tokens, CSRF, passwords, headers (SECURITY T19 to T22,
ARCHITECTURE 24.3 and 24.5, RULES.md rules 13 and 14)."""

import hashlib

import pytest

from dispo_assistent.web import passwords, security


def test_session_tokens_are_long_random_and_never_stored_as_such() -> None:
    tokens = {security.new_token() for _ in range(50)}
    assert len(tokens) == 50
    assert all(len(token) >= 43 for token in tokens)  # 32 random bytes, URL-safe
    token = tokens.pop()
    assert security.token_hash(token) == hashlib.sha256(token.encode()).hexdigest()
    assert token not in security.token_hash(token)


def test_csrf_token_is_bound_to_secret_and_purpose() -> None:
    token = security.csrf_token("secret-a", "session")
    assert token == security.csrf_token("secret-a", "session")
    assert token != security.csrf_token("secret-b", "session")
    assert token != security.csrf_token("secret-a", "login")
    assert "secret-a" not in token


@pytest.mark.parametrize(
    ("secret", "presented", "expected"),
    [
        ("secret-a", "RIGHT", True),
        ("secret-a", "wrong", False),
        ("secret-a", "", False),
        ("secret-a", None, False),
        (None, "RIGHT", False),
        ("", "RIGHT", False),
    ],
)
def test_csrf_check(secret: str | None, presented: str | None, expected: bool) -> None:
    right = security.csrf_token("secret-a", "session")
    given = right if presented == "RIGHT" else presented
    assert security.csrf_valid(secret, "session", given) is expected


def test_security_headers_allow_no_foreign_source_and_no_framing() -> None:
    headers = security.SECURITY_HEADERS
    policy = headers["Content-Security-Policy"]
    directives = dict(part.strip().split(" ", 1) for part in policy.split(";"))
    assert directives["default-src"] == "'none'"
    for directive in ("script-src", "style-src", "img-src", "font-src", "form-action"):
        assert directives[directive] == "'self'", directive
    assert directives["frame-ancestors"] == "'none'"
    assert "unsafe-inline" not in policy
    assert "http" not in policy  # no CDN, no foreign map tiles (rule 13)
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Strict-Transport-Security"].startswith("max-age=")


def test_password_is_stored_as_argon2id_hash_only() -> None:
    hashed = passwords.hash_password("richtig-langes-Passwort-1")
    assert hashed.startswith("$argon2id$")
    assert "richtig-langes-Passwort-1" not in hashed
    assert passwords.verify_password(hashed, "richtig-langes-Passwort-1")
    assert not passwords.verify_password(hashed, "falsches-Passwort-1")
    assert not passwords.needs_rehash(hashed)


def test_password_check_survives_a_broken_hash() -> None:
    assert not passwords.verify_password("not-a-hash", "irgendwas-12345")


def test_dummy_check_spends_the_time_of_a_real_check() -> None:
    passwords.spend_verification_time("irgendwas-12345")  # no exception, no result


@pytest.mark.parametrize(
    ("candidate", "problem"),
    [
        ("kurz", "mindestens 12 Zeichen"),
        ("            ", "mindestens 12 Zeichen"),
        ("x" * 1025, "höchstens 1024 Zeichen"),
        ("ausreichend-lang", None),
    ],
)
def test_password_rules(candidate: str, problem: str | None) -> None:
    found = passwords.password_problem(candidate)
    if problem is None:
        assert found is None
    else:
        assert found is not None and problem in found


# --- one-time action tokens of the decisions (WP 2.4; DATA_MODEL 3.12; SECURITY T4, T5) ---

CANDIDATE = "0193a1b2-0000-7000-8000-000000000001"
OTHER = "0193a1b2-0000-7000-8000-000000000002"


def test_every_action_token_is_new_and_names_its_one_time_key() -> None:
    tokens = {security.action_token("session-a", CANDIDATE) for _ in range(50)}
    assert len(tokens) == 50
    token = tokens.pop()
    key = security.action_token_key("session-a", CANDIDATE, token)
    assert key is not None and key.startswith("web:")
    assert "session-a" not in token and "session-a" not in key
    # the key is what admin_actions.callback_id keeps; it never repeats for another token
    assert key != security.action_token_key("session-a", CANDIDATE, tokens.pop())


@pytest.mark.parametrize(
    ("secret", "candidate", "change"),
    [
        ("session-b", CANDIDATE, None),  # another session
        ("session-a", OTHER, None),  # another candidate
        ("session-a", CANDIDATE, "nonce"),  # nonce changed, mac kept
        ("session-a", CANDIDATE, "mac"),  # mac changed
        ("session-a", CANDIDATE, "empty"),
        ("session-a", CANDIDATE, "none"),
        ("session-a", CANDIDATE, "garbage"),
        ("session-a", CANDIDATE, "umlaut"),
        ("", CANDIDATE, None),
    ],
)
def test_a_manipulated_action_token_has_no_key(
    secret: str, candidate: str, change: str | None
) -> None:
    token: str | None = security.action_token("session-a", CANDIDATE)
    assert token is not None
    nonce, mac = token.split(".")
    if change == "nonce":
        token = f"{'0' * len(nonce)}.{mac}"
    elif change == "mac":
        token = f"{nonce}.{'0' * len(mac)}"
    elif change == "empty":
        token = ""
    elif change == "none":
        token = None
    elif change == "garbage":
        token = "<script>.x.y"
    elif change == "umlaut":
        token = f"{nonce}.{'ä' * len(mac)}"
    assert security.action_token_key(secret, candidate, token) is None
