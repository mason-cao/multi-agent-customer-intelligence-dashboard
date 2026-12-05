"""First-run owner passcode setup and owner passcode verification."""

import hashlib
import hmac
import secrets
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from enum import Enum
from typing import NamedTuple, Optional

import structlog
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.db import workspace_db
from app.models.workspace import OwnerAccess
from app.security.rate_limit import SlidingWindow

logger = structlog.get_logger(__name__)

OWNER_ACCESS_ID = "owner"
_HASH_ALGORITHM = "pbkdf2_sha256"
_HASH_ITERATIONS = 260_000
# Characters that survive being read from a log and typed by hand.
_SETUP_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_SETUP_CODE_GROUPS = 3

# Every admin request carries the passcode, and the frontend polls. Rerunning
# PBKDF2 each time cost ~100ms of CPU per request, so remember the passcode
# that last verified against the current stored hash. The memo holds an HMAC
# under a per-process random key, never the passcode itself.
_MEMO_KEY = secrets.token_bytes(32)
_verified: tuple[str, bytes] | None = None

_setup_lock = threading.Lock()
_setup_code: str | None = None

# Distinct wrong guesses per window, kept as HMACs. Repeating one wrong value,
# such as a stale passcode a browser keeps sending, is refused without being
# counted or hashed again; guessing needs new values, and those are capped.
_passcode_guesses = SlidingWindow(settings.owner_auth_max_guesses, settings.owner_auth_window_seconds)
_setup_code_guesses = SlidingWindow(settings.owner_auth_max_guesses, settings.owner_auth_window_seconds)


class Outcome(Enum):
    MATCH = "match"
    MISMATCH = "mismatch"
    THROTTLED = "throttled"


class Verdict(NamedTuple):
    outcome: Outcome
    retry_after: int | None = None


def _hash_passcode(
    passcode: str, salt: Optional[str] = None, iterations: int = _HASH_ITERATIONS,
) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        passcode.encode("utf-8"),
        bytes.fromhex(salt),
        iterations,
    ).hex()
    return f"{_HASH_ALGORITHM}${iterations}${salt}${digest}"


def _passcode_matches(passcode: str, stored_hash: str) -> bool:
    try:
        algorithm, iterations, salt, _ = stored_hash.split("$", 3)
        iteration_count = int(iterations)
    except ValueError:
        return False
    if algorithm != _HASH_ALGORITHM or iteration_count < 1:
        return False
    # Verify with the iteration count the hash was created with, so raising
    # _HASH_ITERATIONS later does not lock out an existing owner.
    return hmac.compare_digest(_hash_passcode(passcode, salt, iteration_count), stored_hash)


def _memo_digest(value: str) -> bytes:
    return hmac.new(_MEMO_KEY, value.encode("utf-8"), hashlib.sha256).digest()


def _guess(window: SlidingWindow, candidate: str, matches: Callable[[], bool]) -> Verdict:
    """Check one guess, refusing new ones once the window is full."""
    digest = _memo_digest(candidate)
    if window.contains(digest):
        return Verdict(Outcome.MISMATCH)
    wait = window.retry_after()
    if wait:
        return Verdict(Outcome.THROTTLED, wait)
    if matches():
        return Verdict(Outcome.MATCH)
    window.add(digest)
    return Verdict(Outcome.MISMATCH)


def _reset_setup_state() -> None:
    global _setup_code
    with _setup_lock:
        _setup_code = None
    _passcode_guesses.reset()
    _setup_code_guesses.reset()


def get_owner_access() -> Optional[OwnerAccess]:
    """Return the configured owner passcode row, if any."""
    with workspace_db.MetadataSession() as db:
        return db.query(OwnerAccess).filter(OwnerAccess.id == OWNER_ACCESS_ID).first()


def owner_passcode_configured() -> bool:
    """Return whether first-run owner access has already been set up."""
    return get_owner_access() is not None


def owner_setup_code() -> str:
    """The one-time code that authorizes first-run owner setup.

    It is generated on first use and written to the server log, so only
    someone who can read the deployment's logs can claim owner access.
    """
    global _setup_code
    with _setup_lock:
        if _setup_code is None:
            raw = "".join(
                secrets.choice(_SETUP_CODE_ALPHABET) for _ in range(4 * _SETUP_CODE_GROUPS)
            )
            _setup_code = "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))
            logger.warning(
                "owner_setup_code",
                setup_code=_setup_code,
                hint="Enter this code with a new owner passcode on the Workspaces screen.",
            )
        return _setup_code


def _normalize_setup_code(code: str) -> str:
    return "".join(character for character in code.upper() if character.isalnum())


def check_setup_code(code: str) -> Verdict:
    """Check a first-run setup code, capping distinct wrong guesses."""
    expected = _normalize_setup_code(owner_setup_code()).encode()
    candidate = _normalize_setup_code(code)
    return _guess(
        _setup_code_guesses, candidate,
        lambda: hmac.compare_digest(candidate.encode(), expected),
    )


def create_owner_passcode(passcode: str) -> OwnerAccess:
    """Create the first-run owner passcode row; the first caller wins."""
    with workspace_db.MetadataSession() as db:
        owner_access = OwnerAccess(
            id=OWNER_ACCESS_ID,
            passcode_hash=_hash_passcode(passcode),
            created_at=datetime.now(timezone.utc),
        )
        db.add(owner_access)
        try:
            db.commit()
        except IntegrityError:
            # Another request claimed owner access between the caller's check
            # and this insert. Keep the existing row.
            db.rollback()
            return db.query(OwnerAccess).filter(OwnerAccess.id == OWNER_ACCESS_ID).one()
        db.refresh(owner_access)
    _reset_setup_state()
    return owner_access


def check_owner_passcode(passcode: str) -> Verdict:
    """Check a supplied owner passcode against the stored hash.

    A passcode already verified against this hash passes without hashing,
    even while new guesses are being refused, so an owner who is signed in
    keeps access during a guessing attack.
    """
    global _verified
    owner_access = get_owner_access()
    if not owner_access:
        return Verdict(Outcome.MISMATCH)

    stored_hash = owner_access.passcode_hash
    candidate = _memo_digest(passcode)
    if _verified and _verified[0] == stored_hash and hmac.compare_digest(_verified[1], candidate):
        return Verdict(Outcome.MATCH)

    verdict = _guess(
        _passcode_guesses, passcode, lambda: _passcode_matches(passcode, stored_hash),
    )
    if verdict.outcome is Outcome.MATCH:
        _verified = (stored_hash, candidate)
    return verdict


def clear_owner_access():
    """Remove first-run owner access state. Used by tests."""
    global _verified
    _verified = None
    _reset_setup_state()
    with workspace_db.MetadataSession() as db:
        owner_access = db.query(OwnerAccess).filter(OwnerAccess.id == OWNER_ACCESS_ID).first()
        if owner_access:
            db.delete(owner_access)
            db.commit()
