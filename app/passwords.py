"""Argon2id password hashing helpers."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

PASSWORD_HASHER = PasswordHasher(time_cost=2, memory_cost=19_456, parallelism=1)
_DUMMY_HASH = PASSWORD_HASHER.hash("invalid-login-placeholder")


def hash_password(password: str) -> str:
    return PASSWORD_HASHER.hash(password)


def verify_password(stored_hash: str | None, password: str) -> bool:
    """Verify with a dummy hash for unknown users to reduce timing leaks."""
    target_hash = stored_hash or _DUMMY_HASH
    try:
        valid = PASSWORD_HASHER.verify(target_hash, password)
    except (InvalidHashError, VerificationError, VerifyMismatchError):
        valid = False
    return bool(stored_hash) and valid


def password_needs_rehash(stored_hash: str) -> bool:
    try:
        return PASSWORD_HASHER.check_needs_rehash(stored_hash)
    except InvalidHashError:
        return True
