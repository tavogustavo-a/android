"""Claves, sesión y límite de intentos de acceso."""

from __future__ import annotations

import hashlib
import secrets
import time

PBKDF2_ROUNDS = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, rounds, salt_hex, hash_hex = stored.split("$")
        rounds_i = int(rounds)
        if algo != "pbkdf2_sha256" or not 100_000 <= rounds_i <= 500_000:
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            rounds_i,
        )
        return secrets.compare_digest(digest, bytes.fromhex(hash_hex))
    except (ValueError, TypeError):
        return False


def tokens_match(expected: str, provided: str) -> bool:
    if not expected or not provided:
        return False
    try:
        return secrets.compare_digest(expected, provided)
    except Exception:
        return False


class LoginLimiter:
    def __init__(self, max_attempts: int = 5, window_seconds: int = 900) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._attempts: dict[str, list[float]] = {}

    def too_many(self, key: str) -> bool:
        now = time.time()
        recent = [stamp for stamp in self._attempts.get(key, []) if now - stamp < self.window_seconds]
        self._attempts[key] = recent
        return len(recent) >= self.max_attempts

    def add(self, key: str) -> None:
        self._attempts.setdefault(key, []).append(time.time())

    def clear(self, key: str) -> None:
        self._attempts.pop(key, None)
