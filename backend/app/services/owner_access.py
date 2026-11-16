"""First-run owner passcode setup for workspace management."""

import hashlib
import hmac
import secrets
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.exc import IntegrityError

from app.db import workspace_db
from app.models.workspace import OwnerAccess

OWNER_ACCESS_ID = "owner"
_HASH_ALGORITHM = "pbkdf2_sha256"
_HASH_ITERATIONS = 260_000

# Every admin request carries the passcode, and the frontend polls. Rerunning
# PBKDF2 each time cost ~100ms of CPU per request, so remember the passcode
# that last verified against the current stored hash. The memo holds an HMAC
# under a per-process random key, never the passcode itself.
_MEMO_KEY = secrets.token_bytes(32)
_verified: tuple[str, bytes] | None = None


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


def _memo_digest(passcode: str) -> bytes:
    return hmac.new(_MEMO_KEY, passcode.encode("utf-8"), hashlib.sha256).digest()


def get_owner_access() -> Optional[OwnerAccess]:
    """Return the configured owner passcode row, if any."""
    with workspace_db.MetadataSession() as db:
        return db.query(OwnerAccess).filter(OwnerAccess.id == OWNER_ACCESS_ID).first()


def owner_passcode_configured() -> bool:
    """Return whether first-run owner access has already been set up."""
    return get_owner_access() is not None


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
        return owner_access


def owner_passcode_matches(passcode: str) -> bool:
    """Return whether a supplied owner passcode matches the stored hash."""
    global _verified
    owner_access = get_owner_access()
    if not owner_access:
        return False

    stored_hash = owner_access.passcode_hash
    candidate = _memo_digest(passcode)
    if _verified and _verified[0] == stored_hash and hmac.compare_digest(_verified[1], candidate):
        return True
    if _passcode_matches(passcode, stored_hash):
        _verified = (stored_hash, candidate)
        return True
    return False


def clear_owner_access():
    """Remove first-run owner access state. Used by tests."""
    global _verified
    _verified = None
    with workspace_db.MetadataSession() as db:
        owner_access = db.query(OwnerAccess).filter(OwnerAccess.id == OWNER_ACCESS_ID).first()
        if owner_access:
            db.delete(owner_access)
            db.commit()
