"""One-time codes for two-factor sign-in: authenticator app codes (TOTP) and recovery codes.

An authenticator app and the server share a random secret. Every 30 seconds both compute
a six-digit code from the secret and the time (RFC 6238, with HMAC-SHA1, as every
authenticator app supports), so a code proves the person holds the phone the secret was
scanned into. A code is accepted from the 30 seconds before and after the current ones,
for a phone clock a little off or a code typed as it changed.

Recovery codes stand in for the phone when it is lost. Each is random enough (80 bits)
that its SHA-256 hash, which is all the server keeps, cannot be guessed back from a
stolen database, as with API keys.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

STEP_SECONDS: int = 30
"""How long each authenticator code lasts."""
DIGITS: int = 6
"""Digits in an authenticator code."""
DRIFT_STEPS: int = 1
"""Steps before and after the current one whose codes are also accepted."""
SECRET_BYTES: int = 20
"""The secret's length: 160 bits, as RFC 4226 recommends for HMAC-SHA1."""
ISSUER: str = "PyQxel"
"""The name authenticator apps show beside the account."""

RECOVERY_CODE_COUNT: int = 10
"""Recovery codes made at a time."""
RECOVERY_ALPHABET: str = "abcdefghjkmnpqrstuvwxyz23456789"
"""Letters and digits for recovery codes, without those easily misread (0, o, 1, l, i)."""
RECOVERY_CODE_LENGTH: int = 16
"""Characters in a recovery code, shown in groups of four: about 79 bits."""


def new_secret() -> str:
    """A new shared secret, in the base32 that authenticator apps read."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    padded = secret.upper() + "=" * (-len(secret) % 8)
    return base64.b32decode(padded)


def clock() -> float:
    """The time now, in seconds since 1970; tests move it on by hand."""
    return time.time()


def current_step(now: float | None = None) -> int:
    """The number of the 30-second step ``now`` (by default, the time now) falls in."""
    return int((clock() if now is None else now) // STEP_SECONDS)


def code_at(secret: str, step: int) -> str:
    """The authenticator code for ``secret`` in ``step`` (RFC 4226's HOTP of the step)."""
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**DIGITS).zfill(DIGITS)


def authenticator_code(text: str) -> str | None:
    """``text`` as an authenticator code, without spaces or dashes, or ``None`` if it is
    not six digits."""
    code = "".join(character for character in text if character not in " -")
    return code if len(code) == DIGITS and code.isascii() and code.isdigit() else None


def matching_step(secret: str, code: str, now: float | None = None) -> int | None:
    """The step whose code ``code`` is, within ``DRIFT_STEPS`` of now, or ``None``.

    Every candidate is compared in constant time, so how long a check takes says nothing
    about how close a guess came.
    """
    middle = current_step(now)
    found: int | None = None
    for step in range(middle - DRIFT_STEPS, middle + DRIFT_STEPS + 1):
        if hmac.compare_digest(code_at(secret, step), code) and found is None:
            found = step
    return found


def setup_uri(secret: str, account: str) -> str:
    """The ``otpauth://`` link a QR code carries, which an authenticator app scans to add
    the account."""
    label = quote(f"{ISSUER}:{account}", safe="@:")
    query = urlencode(
        {"secret": secret, "issuer": ISSUER, "digits": DIGITS, "period": STEP_SECONDS}
    )
    return f"otpauth://totp/{label}?{query}"


def new_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """New recovery codes, each shown as four groups of four characters."""
    codes: list[str] = []
    for _ in range(count):
        raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_CODE_LENGTH))
        codes.append("-".join(raw[index : index + 4] for index in range(0, len(raw), 4)))
    return codes


def recovery_code(text: str) -> str | None:
    """``text`` as a recovery code is stored, in lower case without spaces or dashes, or
    ``None`` if it cannot be one."""
    code = "".join(character for character in text.lower() if character not in " -")
    if len(code) != RECOVERY_CODE_LENGTH or any(c not in RECOVERY_ALPHABET for c in code):
        return None
    return code


def hash_recovery_code(code: str) -> str:
    """The SHA-256 digest a recovery code (as :func:`recovery_code` gives it) is kept as."""
    return hashlib.sha256(f"pyqxel-recovery:{code}".encode()).hexdigest()
