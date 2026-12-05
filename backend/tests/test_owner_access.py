"""Owner access setup and passcode authentication tests."""

import pytest


@pytest.fixture
def no_deployment_admin_token(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "admin_api_token", "", raising=False)
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)


@pytest.fixture
def setup_code(no_deployment_admin_token):
    """The one-time code an operator reads from the server log."""
    from app.services.owner_access import owner_setup_code

    return owner_setup_code()


@pytest.mark.asyncio
async def test_owner_access_status_requires_setup_without_deployment_token(
    client,
    no_deployment_admin_token,
):
    resp = await client.get("/api/workspaces/owner-access")

    assert resp.status_code == 200
    assert resp.json() == {
        "mode": "setup_required",
        "setup_required": True,
        "owner_access_enabled": False,
    }


@pytest.mark.asyncio
async def test_first_run_owner_passcode_can_manage_workspaces(
    client,
    setup_code,
):
    setup = await client.post(
        "/api/workspaces/owner-access",
        json={"passcode": "correct horse battery staple", "setup_code": setup_code},
    )

    assert setup.status_code == 201
    assert setup.json() == {
        "mode": "owner_passcode",
        "setup_required": False,
        "owner_access_enabled": True,
    }

    missing = await client.get("/api/workspaces")
    assert missing.status_code == 401
    assert missing.json()["detail"] == "Owner passcode required"

    invalid = await client.get(
        "/api/workspaces",
        headers={"X-Admin-Token": "wrong passcode"},
    )
    assert invalid.status_code == 403
    assert invalid.json()["detail"] == "Invalid owner passcode"

    authorized = await client.get(
        "/api/workspaces",
        headers={"X-Admin-Token": "correct horse battery staple"},
    )
    assert authorized.status_code == 200
    assert authorized.json() == {"workspaces": [], "total": 0}


@pytest.mark.asyncio
async def test_owner_passcode_setup_rejects_blank_passcode(
    client,
    setup_code,
):
    resp = await client.post(
        "/api/workspaces/owner-access",
        json={"passcode": "   ", "setup_code": setup_code},
    )

    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_deployment_admin_token_overrides_first_run_owner_setup(
    client,
    monkeypatch,
):
    from app.config import settings

    monkeypatch.setattr(settings, "admin_api_token", "configured-admin", raising=False)

    status = await client.get("/api/workspaces/owner-access")
    assert status.status_code == 200
    assert status.json() == {
        "mode": "deployment_token",
        "setup_required": False,
        "owner_access_enabled": True,
    }

    setup = await client.post(
        "/api/workspaces/owner-access",
        json={"passcode": "correct horse battery staple", "setup_code": "anything"},
    )
    assert setup.status_code == 409
    assert setup.json()["detail"] == (
        "Owner access is already controlled by the deployment settings."
    )

    invalid = await client.get(
        "/api/workspaces",
        headers={"X-Admin-Token": "correct horse battery staple"},
    )
    assert invalid.status_code == 403
    assert invalid.json()["detail"] == "Invalid admin token"

    authorized = await client.get(
        "/api/workspaces",
        headers={"X-Admin-Token": "configured-admin"},
    )
    assert authorized.status_code == 200


PASSCODE = "correct horse battery staple"


def _owner(passcode: str = PASSCODE) -> dict:
    from app.services.owner_access import create_owner_passcode

    create_owner_passcode(passcode)
    return {"X-Admin-Token": passcode}


@pytest.fixture
def hash_calls(monkeypatch):
    """Count PBKDF2 verifications, the expensive part of a passcode check."""
    from app.services import owner_access

    calls = []
    original = owner_access._passcode_matches
    monkeypatch.setattr(
        owner_access, "_passcode_matches",
        lambda *args: calls.append(1) or original(*args),
    )
    return calls


@pytest.fixture
def three_guesses(monkeypatch):
    from app.security.rate_limit import SlidingWindow
    from app.services import owner_access

    monkeypatch.setattr(owner_access, "_passcode_guesses", SlidingWindow(3, 900))
    monkeypatch.setattr(owner_access, "_setup_code_guesses", SlidingWindow(3, 900))


@pytest.mark.asyncio
async def test_first_run_setup_requires_the_setup_code_from_the_server_log(
    client,
    setup_code,
):
    """Without it, whoever reached a fresh deployment first became its owner."""
    missing = await client.post("/api/workspaces/owner-access", json={"passcode": PASSCODE})
    wrong = await client.post(
        "/api/workspaces/owner-access",
        json={"passcode": PASSCODE, "setup_code": "WRONG-CODE-0000"},
    )
    status = await client.get("/api/workspaces/owner-access")

    assert missing.status_code == 422
    assert wrong.status_code == 403
    assert wrong.json()["detail"] == "Invalid setup code"
    assert status.json()["setup_required"] is True


def test_setup_code_is_written_to_the_server_log(no_deployment_admin_token):
    from structlog.testing import capture_logs

    from app.services.owner_access import owner_setup_code

    with capture_logs() as logs:
        code = owner_setup_code()

    assert any(entry.get("setup_code") == code for entry in logs)


@pytest.mark.asyncio
async def test_distinct_wrong_passcodes_are_throttled_before_hashing(
    client, no_deployment_admin_token, three_guesses, hash_calls,
):
    _owner()
    for guess in ("guess-one", "guess-two", "guess-three"):
        assert (await client.get("/api/workspaces", headers={"X-Admin-Token": guess})).status_code == 403

    blocked = await client.get("/api/workspaces", headers={"X-Admin-Token": "guess-four"})
    correct_but_unproven = await client.get("/api/workspaces", headers={"X-Admin-Token": PASSCODE})

    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0
    assert correct_but_unproven.status_code == 429
    assert len(hash_calls) == 3


@pytest.mark.asyncio
async def test_repeating_one_stale_passcode_does_not_lock_the_owner_out(
    client, no_deployment_admin_token, three_guesses, hash_calls,
):
    """A browser polling with an old saved passcode is not a brute-force attempt."""
    _owner()
    for _ in range(5):
        stale = await client.get("/api/workspaces", headers={"X-Admin-Token": "old passcode"})
        assert stale.status_code == 403

    current = await client.get("/api/workspaces", headers={"X-Admin-Token": PASSCODE})

    assert current.status_code == 200
    assert len(hash_calls) == 2


@pytest.mark.asyncio
async def test_owner_verified_before_a_lockout_keeps_access(
    client, no_deployment_admin_token, three_guesses,
):
    headers = _owner()
    assert (await client.get("/api/workspaces", headers=headers)).status_code == 200
    for guess in ("guess-one", "guess-two", "guess-three", "guess-four"):
        await client.get("/api/workspaces", headers={"X-Admin-Token": guess})

    assert (await client.get("/api/workspaces", headers=headers)).status_code == 200


@pytest.mark.asyncio
async def test_wrong_setup_codes_are_throttled(client, setup_code, three_guesses):
    for guess in ("AAAA-AAAA-AAAA", "BBBB-BBBB-BBBB", "CCCC-CCCC-CCCC"):
        response = await client.post(
            "/api/workspaces/owner-access", json={"passcode": PASSCODE, "setup_code": guess},
        )
        assert response.status_code == 403

    blocked = await client.post(
        "/api/workspaces/owner-access", json={"passcode": PASSCODE, "setup_code": setup_code},
    )

    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0


def test_sliding_window_frees_capacity_as_entries_age_out():
    from app.security.rate_limit import SlidingWindow

    now = [0.0]
    window = SlidingWindow(2, 60, clock=lambda: now[0])
    window.add("a")
    now[0] = 10.0
    window.add("b")

    assert window.retry_after() == 50
    assert window.contains("a")
    now[0] = 60.0
    assert window.retry_after() is None
    assert not window.contains("a")
