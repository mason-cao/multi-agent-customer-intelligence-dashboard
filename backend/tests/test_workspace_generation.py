"""Generation reliability: agent-outcome classification, degraded completion,
timeout scaling, and startup reconciliation of orphaned generations."""

import os
import sqlite3
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from app.config import settings
from tests.conftest import ADMIN_HEADERS

from app.services.pipeline import classify_agent_outcome
from app.services.workspace_generator import generation_timeout_seconds


def test_completed_agent_is_ok():
    action, msg = classify_agent_outcome("BehaviorAgent", critical=True, status="completed")
    assert action == "ok"
    assert msg is None


def test_critical_failure_is_fatal():
    action, msg = classify_agent_outcome("ChurnAgent", critical=True, status="failed")
    assert action == "fatal"
    assert "ChurnAgent" in msg


def test_noncritical_failure_only_warns():
    action, msg = classify_agent_outcome("NarrativeAgent", critical=False, status="failed")
    assert action == "warn"
    assert "NarrativeAgent" in msg


def test_partial_warns_even_when_critical():
    action, msg = classify_agent_outcome("SegmentationAgent", critical=True, status="partial")
    assert action == "warn"
    assert "SegmentationAgent" in msg


def test_timeout_scales_with_customer_count_and_has_floor():
    # Larger workspaces (ML + SHAP) get a larger budget; small ones keep a floor.
    assert generation_timeout_seconds(500) >= 900
    assert generation_timeout_seconds(10000) > generation_timeout_seconds(1000)


def test_startup_prune_deletes_oldest_workspace_database_bundle(test_data_dir, monkeypatch):
    import app.services.workspace_manager as workspace_manager

    old_db = test_data_dir / "workspaces" / "111111111111.db"
    old_wal = test_data_dir / "workspaces" / "111111111111.db-wal"
    old_shm = test_data_dir / "workspaces" / "111111111111.db-shm"
    new_db = test_data_dir / "workspaces" / "222222222222.db"
    for path in [old_db, old_wal, old_shm, new_db]:
        path.write_bytes(b"x")

    old_time = 1_700_000_000
    new_time = old_time + 60
    for path in [old_db, old_wal, old_shm]:
        path.touch()
        path.chmod(0o600)
        os.utime(path, (old_time, old_time))
    os.utime(new_db, (new_time, new_time))

    free_space = iter([0, 128 * 1024 * 1024])
    monkeypatch.setattr(
        workspace_manager,
        "disk_usage",
        lambda _path: SimpleNamespace(free=next(free_space)),
    )

    deleted = workspace_manager.prune_workspace_data_for_free_space(
        min_free_bytes=64 * 1024 * 1024,
    )

    assert deleted == ["111111111111"]
    assert not old_db.exists()
    assert not old_wal.exists()
    assert not old_shm.exists()
    assert new_db.exists()


def test_pruned_workspace_records_are_marked_failed(client):
    from app.services.workspace_manager import (
        create_workspace,
        get_workspace,
        mark_pruned_workspaces_failed,
        update_workspace_status,
    )

    pruned = create_workspace("Pruned", "velocity_saas")
    retained = create_workspace("Retained", "velocity_saas")
    update_workspace_status(pruned.id, "ready")
    update_workspace_status(retained.id, "ready")

    count = mark_pruned_workspaces_failed([pruned.id, "missing000000"])

    pruned_after = get_workspace(pruned.id)
    retained_after = get_workspace(retained.id)
    assert count == 1
    assert pruned_after.status == "failed"
    assert "pruned" in pruned_after.error_message
    assert retained_after.status == "ready"


def test_reconcile_orphaned_workspaces_does_not_raise_when_disk_is_full(monkeypatch):
    import app.services.workspace_manager as workspace_manager

    workspace = SimpleNamespace(status="generating", error_message=None, completed_at=None)
    fake_session = SimpleNamespace(rolled_back=False, closed=False)

    class FakeQuery:
        def filter(self, *_args):
            return self

        def all(self):
            return [workspace]

    def fake_commit():
        raise OperationalError(
            "UPDATE workspaces",
            {},
            sqlite3.OperationalError("database or disk is full"),
        )

    fake_session.query = lambda _model: FakeQuery()
    fake_session.commit = fake_commit
    fake_session.rollback = lambda: setattr(fake_session, "rolled_back", True)
    fake_session.close = lambda: setattr(fake_session, "closed", True)

    monkeypatch.setattr(workspace_manager.workspace_db, "MetadataSession", lambda: fake_session)

    assert workspace_manager.reconcile_orphaned_workspaces() == 0
    assert fake_session.rolled_back is True
    assert fake_session.closed is True


@pytest.mark.asyncio
async def test_generate_endpoint_enforces_concurrency_limit(client, monkeypatch):
    monkeypatch.setattr(settings, "max_concurrent_generations", 1, raising=False)

    started = threading.Event()
    release = threading.Event()

    def blocking_generation(_workspace_id: str):
        started.set()
        release.wait(timeout=5)

    import app.services.workspace_generator as generator

    monkeypatch.setattr(generator, "_run_generation", blocking_generation)

    first = await client.post("/api/workspaces", headers=ADMIN_HEADERS, json={
        "name": "Concurrent One",
        "scenario": "velocity_saas",
    })
    second = await client.post("/api/workspaces", headers=ADMIN_HEADERS, json={
        "name": "Concurrent Two",
        "scenario": "velocity_saas",
    })

    first_generate = await client.post(
        f"/api/workspaces/{first.json()['id']}/generate",
        headers=ADMIN_HEADERS,
    )
    assert first_generate.status_code == 202
    assert started.wait(timeout=2)

    second_generate = await client.post(
        f"/api/workspaces/{second.json()['id']}/generate",
        headers=ADMIN_HEADERS,
    )
    assert second_generate.status_code == 429
    assert second_generate.json()["detail"] == "Generation capacity reached. Try again later."

    release.set()


@pytest.mark.asyncio
async def test_generation_slot_is_released_after_worker_finishes(client, monkeypatch):
    monkeypatch.setattr(settings, "max_concurrent_generations", 1, raising=False)

    import app.services.workspace_generator as generator
    from app.services.workspace_manager import update_workspace_status

    def finishing_generation(workspace_id: str):
        update_workspace_status(workspace_id, "failed", error_message="stopped by test")

    monkeypatch.setattr(generator, "_run_generation", finishing_generation)

    first = await client.post("/api/workspaces", headers=ADMIN_HEADERS, json={
        "name": "Release One",
        "scenario": "velocity_saas",
    })
    second = await client.post("/api/workspaces", headers=ADMIN_HEADERS, json={
        "name": "Release Two",
        "scenario": "velocity_saas",
    })

    first_generate = await client.post(
        f"/api/workspaces/{first.json()['id']}/generate",
        headers=ADMIN_HEADERS,
    )
    assert first_generate.status_code == 202

    second_generate = await client.post(
        f"/api/workspaces/{second.json()['id']}/generate",
        headers=ADMIN_HEADERS,
    )
    assert second_generate.status_code == 202


@pytest.mark.asyncio
async def test_reconcile_orphaned_workspaces_fails_stuck_generations(client):
    create = await client.post("/api/workspaces", headers=ADMIN_HEADERS, json={
        "name": "Orphan Test",
        "scenario": "velocity_saas",
    })
    ws_id = create.json()["id"]

    from app.services.workspace_manager import (
        delete_workspace,
        get_workspace,
        reconcile_orphaned_workspaces,
        update_workspace_status,
    )

    update_workspace_status(ws_id, "generating")
    assert get_workspace(ws_id).status == "generating"

    count = reconcile_orphaned_workspaces()
    assert count >= 1

    ws = get_workspace(ws_id)
    assert ws.status == "failed"
    assert ws.error_message

    # Clean up so the shared session-scoped metadata DB stays empty for other tests.
    delete_workspace(ws_id)


def test_thread_start_failure_releases_slot_and_marks_workspace_failed(monkeypatch):
    from app.services import workspace_generator as generator
    from app.services.workspace_manager import create_workspace, get_workspace

    workspace = create_workspace("Cannot start", "velocity_saas")

    def fail_start(self):
        raise RuntimeError("thread unavailable")

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    result = generator.start_generation(workspace.id)
    assert result.status == generator.GenerationStartStatus.START_FAILED
    assert generator.active_generation_count() == 0
    assert get_workspace(workspace.id).status == "failed"


def _fail_during_data_stage(error: Exception):
    def fake_generate_dataset(target_engine, on_stage, **_kwargs):
        on_stage(1, "customers")
        raise error

    return fake_generate_dataset


def test_unexpected_generation_error_text_stays_out_of_workspace_record(monkeypatch):
    import app.services.data_generation.dataset as dataset
    from app.schemas.workspace import WorkspaceResponse
    from app.services import workspace_generator as generator
    from app.services.workspace_manager import create_workspace, get_workspace

    workspace = create_workspace("Leaky Failure", "velocity_saas")
    monkeypatch.setattr(dataset, "generate_dataset", _fail_during_data_stage(
        sqlite3.OperationalError("unable to open database file /app/data/workspaces/secret.db"),
    ))

    generator._run_generation(workspace.id)

    failed = get_workspace(workspace.id)
    assert failed.status == "failed"
    assert "OperationalError" in failed.error_message
    assert "/app/data" not in failed.error_message
    assert WorkspaceResponse.model_validate(failed).user_message == (
        "Something went wrong while generating company data. You can try again."
    )


def test_critical_agent_failure_message_is_kept_for_the_owner(monkeypatch):
    import app.services.data_generation.dataset as dataset
    from app.db.database import Base
    from app.services import workspace_generator as generator
    from app.services.pipeline import PIPELINE, AgentOutcome
    from app.services.workspace_manager import create_workspace, get_workspace

    workspace = create_workspace("Fatal Agent", "velocity_saas")
    monkeypatch.setattr(
        dataset, "generate_dataset",
        lambda target_engine, **_kwargs: Base.metadata.create_all(target_engine),
    )
    churn = next(spec for spec in PIPELINE if spec.label == "ChurnAgent")
    monkeypatch.setattr(generator, "execute_pipeline", lambda *_args, **_kwargs: iter([
        AgentOutcome(churn, {}, 0.0, "fatal", "ChurnAgent failed and is required for the dashboard"),
    ]))

    generator._run_generation(workspace.id)

    assert "ChurnAgent failed and is required for the dashboard" in (
        get_workspace(workspace.id).error_message
    )


def _slow_dataset(started: threading.Event):
    """A data stage that keeps reaching checkpoints until something stops it."""
    import time

    def generate(target_engine, on_stage=None, checkpoint=None, **_kwargs):
        on_stage(1, "customers")
        started.set()
        for _ in range(1000):
            checkpoint()
            time.sleep(0.01)

    return generate


def _wait_for_idle(timeout: float = 5.0) -> bool:
    import time

    from app.services.workspace_generator import active_generation_count

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if active_generation_count() == 0:
            return True
        time.sleep(0.02)
    return False


@pytest.mark.asyncio
async def test_cancel_stops_a_running_generation_and_frees_its_slot(client, monkeypatch):
    import app.services.data_generation.dataset as dataset
    from app.services.workspace_manager import get_workspace

    started = threading.Event()
    monkeypatch.setattr(dataset, "generate_dataset", _slow_dataset(started))
    create = await client.post("/api/workspaces", headers=ADMIN_HEADERS, json={
        "name": "Cancel Me", "scenario": "velocity_saas",
    })
    ws = create.json()
    assert (await client.post(f"/api/workspaces/{ws['id']}/generate", headers=ADMIN_HEADERS)).status_code == 202
    assert started.wait(timeout=5)

    cancel = await client.post(
        f"/api/workspaces/{ws['id']}/cancel",
        headers={"X-Workspace-ID": ws["id"], "X-Workspace-Token": ws["access_token"]},
    )

    assert cancel.status_code == 202
    assert _wait_for_idle()
    detail = await client.get(f"/api/workspaces/{ws['id']}", headers=ADMIN_HEADERS)
    assert detail.json()["status"] == "failed"
    assert detail.json()["cancelled"] is True
    assert detail.json()["user_message"] == "Setup was cancelled. You can start it again."
    assert get_workspace(ws["id"]).error_message.startswith("GenerationCancelled")


@pytest.mark.asyncio
async def test_a_poll_side_timeout_also_stops_the_worker(client, monkeypatch):
    """The poll used to mark the workspace failed while its worker kept running."""
    from datetime import datetime, timedelta, timezone

    import app.services.data_generation.dataset as dataset
    from app.models.workspace import Workspace
    from app.db import workspace_db

    started = threading.Event()
    monkeypatch.setattr(dataset, "generate_dataset", _slow_dataset(started))
    ws = (await client.post("/api/workspaces", headers=ADMIN_HEADERS, json={
        "name": "Too Slow", "scenario": "velocity_saas",
    })).json()
    await client.post(f"/api/workspaces/{ws['id']}/generate", headers=ADMIN_HEADERS)
    assert started.wait(timeout=5)
    import time
    from app.services.workspace_generator import active_generation_count

    time.sleep(0.1)
    assert active_generation_count() == 1, "the worker should still be running"
    with workspace_db.MetadataSession() as db:
        record = db.query(Workspace).filter(Workspace.id == ws["id"]).one()
        record.generation_started_at = datetime.now(timezone.utc) - timedelta(days=1)
        db.commit()

    polled = await client.get(f"/api/workspaces/{ws['id']}", headers=ADMIN_HEADERS)

    assert polled.json()["status"] == "failed"
    assert _wait_for_idle()


@pytest.mark.asyncio
async def test_cancel_refuses_a_workspace_that_is_not_being_set_up(client):
    ws = (await client.post("/api/workspaces", headers=ADMIN_HEADERS, json={
        "name": "Idle", "scenario": "velocity_saas",
    })).json()

    response = await client.post(f"/api/workspaces/{ws['id']}/cancel", headers=ADMIN_HEADERS)

    assert response.status_code == 409


@pytest.mark.asyncio
async def test_cancel_requires_access_to_the_workspace(client):
    ws = (await client.post("/api/workspaces", headers=ADMIN_HEADERS, json={
        "name": "Protected", "scenario": "velocity_saas",
    })).json()

    response = await client.post(f"/api/workspaces/{ws['id']}/cancel")

    assert response.status_code == 401


def test_finished_setup_leaves_no_write_ahead_log_behind():
    """SQLite keeps the WAL at its largest size, which after a setup is as large
    as the data itself; a finished workspace should take its real size only."""
    from app.db.workspace_db import get_workspace_db_path
    from app.services import workspace_generator as generator
    from app.services.workspace_manager import create_workspace, get_workspace

    workspace = create_workspace("Compact", "velocity_saas", customer_count=100, seed=3)

    generator._run_generation(workspace.id)

    assert get_workspace(workspace.id).status == "ready"
    wal = get_workspace_db_path(workspace.id).with_name(f"{workspace.id}.db-wal")
    assert not wal.exists() or wal.stat().st_size == 0


def test_failed_setup_deletes_its_partial_data(monkeypatch):
    """A half-written database only takes space; removing it first also frees
    room to record the failure when the disk filled up."""
    import app.services.data_generation.dataset as dataset
    from app.db.workspace_db import get_workspace_db_path
    from app.services import workspace_generator as generator
    from app.services.workspace_manager import create_workspace, get_workspace

    def partial_then_full(target_engine, on_stage, **_kwargs):
        from sqlalchemy import text as sql
        on_stage(1, "customers")
        with target_engine.begin() as connection:
            connection.execute(sql("CREATE TABLE partial (value TEXT)"))
        raise sqlite3.OperationalError("database or disk is full")

    workspace = create_workspace("Partial", "velocity_saas")
    monkeypatch.setattr(dataset, "generate_dataset", partial_then_full)

    generator._run_generation(workspace.id)

    assert get_workspace(workspace.id).status == "failed"
    assert not get_workspace_db_path(workspace.id).exists()


@pytest.mark.asyncio
async def test_setup_that_cannot_fit_is_refused_before_it_starts(client, monkeypatch):
    import app.services.workspace_generator as generator
    import app.services.workspace_manager as workspace_manager

    monkeypatch.setattr(generator, "_run_generation", lambda _workspace_id: None)
    created = await client.post("/api/workspaces", headers=ADMIN_HEADERS, json={
        "name": "Too Big", "scenario": "velocity_saas", "customer_count": 10000,
    })
    workspace_id = created.json()["id"]
    monkeypatch.setattr(
        workspace_manager, "disk_usage", lambda _path: SimpleNamespace(free=300 * 2**20),
    )

    refused = await client.post(f"/api/workspaces/{workspace_id}/generate", headers=ADMIN_HEADERS)

    assert refused.status_code == 507
    assert "MB" in refused.json()["detail"]
    status = await client.get(f"/api/workspaces/{workspace_id}", headers=ADMIN_HEADERS)
    assert status.json()["status"] == "created"

    # The refusal holds no generation slot.
    monkeypatch.setattr(
        workspace_manager, "disk_usage", lambda _path: SimpleNamespace(free=4 * 2**30),
    )
    started = await client.post(f"/api/workspaces/{workspace_id}/generate", headers=ADMIN_HEADERS)
    assert started.status_code == 202


def test_regeneration_counts_the_space_its_old_data_frees(monkeypatch):
    import app.services.workspace_manager as workspace_manager
    from app.db.workspace_db import ensure_workspace_dirs, get_workspace_db_path
    from app.services.workspace_manager import (
        create_workspace,
        setup_storage_shortfall,
        update_workspace_status,
    )

    workspace = create_workspace("Room", "velocity_saas", customer_count=100)
    update_workspace_status(workspace.id, "ready")
    ensure_workspace_dirs()
    get_workspace_db_path(workspace.id).write_bytes(b"x" * 2**20)
    monkeypatch.setattr(workspace_manager, "SETUP_PEAK_BYTES_PER_CUSTOMER", 2**14)
    monkeypatch.setattr(workspace_manager, "SETUP_HEADROOM_BYTES", 0)
    monkeypatch.setattr(workspace_manager, "FINISHED_BYTES_PER_CUSTOMER", 0)
    monkeypatch.setattr(settings, "min_data_volume_free_bytes", 0, raising=False)
    # Needs 1.6 MB; 1 MB is free and the old database frees another 1 MB.
    monkeypatch.setattr(workspace_manager, "disk_usage", lambda _path: SimpleNamespace(free=2**20))

    assert setup_storage_shortfall(workspace_manager.get_workspace(workspace.id)) is None

    get_workspace_db_path(workspace.id).unlink()
    assert setup_storage_shortfall(workspace_manager.get_workspace(workspace.id)) is not None


def test_cleared_workspace_says_its_data_was_removed_for_space():
    from app.schemas.workspace import WorkspaceResponse
    from app.services.workspace_manager import (
        create_workspace,
        get_workspace,
        mark_pruned_workspaces_failed,
        update_workspace_status,
    )

    workspace = create_workspace("Cleared", "velocity_saas")
    update_workspace_status(workspace.id, "ready", stage_index=16, total_stages=16)
    mark_pruned_workspaces_failed([workspace.id])

    message = WorkspaceResponse.model_validate(get_workspace(workspace.id)).user_message
    assert message == "This workspace's data was cleared to free storage space. You can set it up again."
