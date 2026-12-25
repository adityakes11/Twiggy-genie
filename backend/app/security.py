import base64
import binascii
import hashlib
import hmac
import os
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import User, UserToken


PASSWORD_HASH_ITERATIONS = 600_000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    derived_key = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PASSWORD_HASH_ITERATIONS,
    )
    salt_text = base64.urlsafe_b64encode(salt).decode("ascii").rstrip("=")
    key_text = base64.urlsafe_b64encode(derived_key).decode("ascii").rstrip("=")
    return f"pbkdf2_sha256${PASSWORD_HASH_ITERATIONS}${salt_text}${key_text}"


def verify_password(password: str, password_hash: str) -> bool:
    try:
        algorithm, rounds_text, salt_text, expected_text = password_hash.split("$")
        rounds = int(rounds_text)
        if algorithm != "pbkdf2_sha256" or not 100_000 <= rounds <= 1_000_000:
            return False
        salt = _decode_base64(salt_text)
        expected = _decode_base64(expected_text)
    except (AttributeError, ValueError, binascii.Error):
        return False

    actual = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        rounds,
    )
    return hmac.compare_digest(actual, expected)


def _decode_base64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def find_valid_token(session: Session, token: str) -> UserToken | None:
    if not token or len(token) > 1024:
        return None
    token_row = session.scalar(
        select(UserToken).where(
            UserToken.token_hash == token_digest(token),
            UserToken.revoked_at.is_(None),
        )
    )
    if token_row is None or token_row.expires_at is None:
        return token_row
    expires_at = token_row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        return None
    return token_row


def user_for_token(session: Session, token: str) -> User | None:
    token_row = find_valid_token(session, token)
    if token_row is None:
        return None
    return session.get(User, token_row.user_id)
