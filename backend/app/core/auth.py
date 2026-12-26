"""Authentication security primitives; no HTTP, DB, or email delivery side effects."""
import hashlib
import re
import secrets
from dataclasses import dataclass
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_PASSWORDS = PasswordHasher()
_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class InvalidCredentials(Exception):
    """Password or stored hash did not verify."""


def normalize_email(email: str) -> str:
    if not isinstance(email, str):
        raise ValueError("email must be a string")
    value = email.strip().lower()
    if len(value) > 254 or not _EMAIL.fullmatch(value):
        raise ValueError("invalid email address")
    return value


def validate_password(password: str) -> None:
    if not isinstance(password, str) or len(password) < 12 or len(password) > 1024:
        raise ValueError("password must contain 12 to 1024 characters")


def hash_password(password: str) -> str:
    validate_password(password)
    return _PASSWORDS.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _PASSWORDS.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError, TypeError):
        return False


def new_opaque_token() -> str:
    """Generate a high-entropy bearer token; persist only its digest."""
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    if not isinstance(token, str) or len(token) < 32 or len(token) > 512:
        raise ValueError("invalid token")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class IssuedToken:
    plaintext: str
    digest: str


def issue_token() -> IssuedToken:
    value = new_opaque_token()
    return IssuedToken(value, token_digest(value))
