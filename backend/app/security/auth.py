"""Token authentication helpers."""

import hashlib
import hmac
import math
import secrets

from fastapi import HTTPException, Request

from app.config import get_admin_api_token

ADMIN_TOKEN_HEADER = "x-admin-token"
WORKSPACE_ID_HEADER = "x-workspace-id"
WORKSPACE_TOKEN_HEADER = "x-workspace-token"


def generate_workspace_token() -> str:
    """Return a high-entropy token safe to show once to the workspace owner."""
    return secrets.token_urlsafe(32)


def hash_workspace_token(token: str) -> str:
    """Hash a workspace token for storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def workspace_token_matches(token: str, stored_hash: str | None) -> bool:
    """Return whether a plaintext token matches the stored token hash."""
    if not stored_hash:
        return False
    candidate = hash_workspace_token(token)
    return hmac.compare_digest(candidate, stored_hash)


def require_admin_token(request: Request) -> None:
    """Require deployment admin token or first-run owner passcode."""
    configured_token = get_admin_api_token()
    supplied_token = request.headers.get(ADMIN_TOKEN_HEADER)

    if configured_token:
        if not supplied_token:
            raise HTTPException(status_code=401, detail="Admin token required")
        # Compare bytes: compare_digest raises on non-ASCII str, and header
        # values can carry any latin-1 character.
        if not hmac.compare_digest(
            supplied_token.encode("utf-8"), configured_token.encode("utf-8"),
        ):
            raise HTTPException(status_code=403, detail="Invalid admin token")
        return

    from app.services.owner_access import (
        Outcome,
        check_owner_passcode,
        owner_passcode_configured,
    )

    if not owner_passcode_configured():
        raise HTTPException(
            status_code=503,
            detail="Owner access has not been set up.",
        )
    if not supplied_token:
        raise HTTPException(status_code=401, detail="Owner passcode required")
    # The deployment token above is not throttled: it is a long random secret
    # and checking it is cheap. A chosen passcode is neither.
    verdict = check_owner_passcode(supplied_token)
    if verdict.outcome is Outcome.THROTTLED:
        raise too_many_attempts("owner passcode", verdict.retry_after)
    if verdict.outcome is not Outcome.MATCH:
        raise HTTPException(status_code=403, detail="Invalid owner passcode")


def too_many_attempts(credential: str, retry_after: int) -> HTTPException:
    """429 for a credential whose wrong guesses hit the limit."""
    minutes = max(1, math.ceil(retry_after / 60))
    return HTTPException(
        status_code=429,
        detail=(
            f"Too many incorrect {credential} attempts. "
            f"Try again in {minutes} minute{'' if minutes == 1 else 's'}."
        ),
        headers={"Retry-After": str(retry_after)},
    )
