"""Passwords only as Argon2id hash (argon2-cffi), never in plain text, arguments or logs
(RULES.md rule 14). Unknown accounts cost the same time as known ones, so the answer time does
not tell whether an account exists (SECURITY T19)."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_LENGTH = 12
MAX_LENGTH = 1024  # bounds the hashing work per request

_hasher = PasswordHasher()
# A hash of a random value nobody knows; checked against when there is no real hash to check.
_DUMMY_HASH = _hasher.hash("dummy-" + __name__)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def spend_verification_time(password: str) -> None:
    verify_password(_DUMMY_HASH, password)


def password_problem(password: str) -> str | None:
    """A German message when the password does not meet the rules, else None."""
    if len(password.strip()) < MIN_LENGTH:
        return f"Das Passwort braucht mindestens {MIN_LENGTH} Zeichen."
    if len(password) > MAX_LENGTH:
        return f"Das Passwort darf höchstens {MAX_LENGTH} Zeichen haben."
    return None
