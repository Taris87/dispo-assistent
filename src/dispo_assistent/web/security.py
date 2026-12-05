"""Tokens, CSRF and response headers of the web app (ARCHITECTURE 24.3, 24.5; SECURITY 4.12).

A session id is 32 random bytes; the database keeps only its SHA-256 hash, the id itself lives
only in the cookie. CSRF tokens are derived from a secret the browser keeps in an HttpOnly
cookie (the session id, before sign-in a separate login cookie): another site can neither read
the cookie nor compute the token, and the server needs no extra state.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

SESSION_COOKIE = "__Host-dispo_session"
LOGIN_COOKIE = "__Host-dispo_login"
CSRF_FIELD = "csrf_token"
CSRF_SESSION = "session"
CSRF_LOGIN = "login"

CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self'",
        "font-src 'self'",
        "connect-src 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
    )
)
SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token(secret: str, purpose: str) -> str:
    return hmac.new(secret.encode(), purpose.encode(), hashlib.sha256).hexdigest()


def csrf_valid(secret: str | None, purpose: str, presented: str | None) -> bool:
    if not secret or not presented:
        return False
    return hmac.compare_digest(csrf_token(secret, purpose), presented)


# --- one-time action tokens (WP 2.4; DATA_MODEL 3.12; SECURITY T4, T5) ---------------------------
#
# Every decision form carries a token "<nonce>.<mac>" made when the page is drawn: a new random
# nonce and an HMAC over candidate and nonce with the session id as key. Only this session can
# have made it, and only for this candidate. Its key "web:<nonce>" goes into
# `admin_actions.callback_id`, which is unique: a second use of the same token finds it there and
# changes nothing (idempotence like Telegram's callback_query.id).

ACTION_KEY_PREFIX = "web:"
_NONCE_HEX = 32
_MAC_HEX = 64


def _is_hex(text: str, length: int) -> bool:
    return len(text) == length and all(char in "0123456789abcdef" for char in text)


def _action_mac(secret: str, candidate_id: str, nonce: str) -> str:
    message = f"action:{candidate_id}:{nonce}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def action_token(secret: str, candidate_id: str) -> str:
    """A new one-time token for a decision about this candidate in this session."""
    nonce = secrets.token_hex(_NONCE_HEX // 2)
    return f"{nonce}.{_action_mac(secret, candidate_id, nonce)}"


def action_token_key(secret: str | None, candidate_id: str, presented: str | None) -> str | None:
    """The one-time key of a token this session made for this candidate, else None."""
    if not secret or not presented:
        return None
    nonce, _, mac = presented.partition(".")
    if not (_is_hex(nonce, _NONCE_HEX) and _is_hex(mac, _MAC_HEX)):
        return None  # also keeps non-ASCII text away from compare_digest
    if not hmac.compare_digest(_action_mac(secret, candidate_id, nonce), mac):
        return None
    return f"{ACTION_KEY_PREFIX}{nonce}"
