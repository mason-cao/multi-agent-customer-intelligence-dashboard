"""
Workspace lifecycle management.

Handles workspace CRUD and scenario resolution. Data generation and
pipeline execution are handled separately by workspace_generator.py.
"""

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from shutil import disk_usage
from typing import Optional

import structlog
from sqlalchemy import inspect, text
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.db import workspace_db
from app.db.workspace_db import (
    WorkspaceBase,
    dispose_workspace_engine,
    ensure_workspace_dirs,
    get_workspace_db_path,
    is_valid_workspace_id,
)
from app.models.workspace import Workspace
from app.security.auth import (
    generate_workspace_token,
    hash_workspace_token,
    workspace_token_matches,
)
from app.security.rate_limit import SlidingWindow
from app.services.pipeline import TOTAL_STAGES
from app.services.scenarios import SCENARIOS, generate_random_scenario
from app.utils.error_handling import is_storage_full_error

logger = structlog.get_logger(__name__)

OWNER_WORKSPACE_SOURCE = "owner"
DEMO_WORKSPACE_SOURCE = "demo"
# Built from uploaded CSVs rather than generated; there is no seed to rebuild it.
IMPORTED_SCENARIO = "imported"
# Beside an imported workspace database: storage pruning must never delete it.
_IMPORT_MARKER_SUFFIX = ".imported"

INITIAL_STAGE = "Initializing workspace"

# Public demo starts across every visitor in the last hour. Each start is a
# full generation, so an uncapped loop of requests would keep the CPU busy.
_demo_starts = SlidingWindow(settings.max_demo_starts_per_hour, 3600)

# Fallbacks for a custom scenario that leaves a field unset.
CUSTOM_SCENARIO_DEFAULTS = {
    "industry": "Technology",
    "customer_count": 2000,
    "churn_rate": 0.14,
    "profile": "custom",
}

# Columns added after the first release, applied to existing metadata DBs.
_WORKSPACE_COLUMN_MIGRATIONS = {
    "source": "VARCHAR",
    "current_stage": "VARCHAR",
    "stage_index": "INTEGER",
    "total_stages": "INTEGER",
    "completed_at": "DATETIME",
    "generation_started_at": "DATETIME",
    "seed": "INTEGER",
    "config_json": "TEXT",
    "access_token_hash": "VARCHAR",
    "error_message": "TEXT",
    "pipeline_warnings": "TEXT",
}


@contextmanager
def _metadata_session():
    """A metadata-DB session that is always closed."""
    db = workspace_db.MetadataSession()
    try:
        yield db
    finally:
        db.close()


def init_metadata_db():
    """Create the workspace metadata tables and add any missing columns."""
    engine = workspace_db.metadata_engine
    WorkspaceBase.metadata.create_all(bind=engine)
    existing = {column["name"] for column in inspect(engine).get_columns("workspaces")}
    for column, column_type in _WORKSPACE_COLUMN_MIGRATIONS.items():
        if column not in existing:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE workspaces ADD COLUMN {column} {column_type}"))


# Disk a setup needs, measured on generated data: about 75 KB per customer at
# its peak, while the data is written in one transaction and the write-ahead
# log holds a second copy, and 40 KB once the log is truncated. Imported data is
# already on disk, so only the agents' output is added.
SETUP_PEAK_BYTES_PER_CUSTOMER = 80 * 1024
FINISHED_BYTES_PER_CUSTOMER = 42 * 1024
IMPORTED_SETUP_BYTES_PER_CUSTOMER = 10 * 1024
# Room for metadata writes while the volume is at its fullest.
SETUP_HEADROOM_BYTES = 16 * 1024 * 1024


def setup_storage_shortfall(ws: Workspace) -> Optional[str]:
    """Why setting up `ws` would not fit on the data volume, or None if it fits.

    Checked before a setup starts. One that runs out of space midway fails
    anyway, and the cleanup that follows a full volume deletes other
    workspaces' data.
    """
    customers = ws.customer_count or 0
    if ws.scenario == IMPORTED_SCENARIO:
        peak = finished = customers * IMPORTED_SETUP_BYTES_PER_CUSTOMER
    else:
        peak = customers * SETUP_PEAK_BYTES_PER_CUSTOMER
        finished = customers * FINISHED_BYTES_PER_CUSTOMER
    # Afterwards the volume should still hold its reserve, or the next setup
    # would begin by pruning.
    needed = max(peak + SETUP_HEADROOM_BYTES, finished + settings.min_data_volume_free_bytes)

    ensure_workspace_dirs()
    available = disk_usage(workspace_db.WORKSPACES_DIR).free
    if ws.scenario != IMPORTED_SCENARIO:
        # Regenerating deletes the old database before writing the new one.
        available += sum(
            path.stat().st_size
            for path in _workspace_database_bundle_paths(get_workspace_db_path(ws.id))
            if path.exists()
        )
    if available >= needed:
        return None
    advice = (
        "Delete a workspace to make room."
        if ws.scenario == IMPORTED_SCENARIO
        else "Delete a workspace or set this one up with fewer customers."
    )
    return (
        f"This workspace needs about {needed // 2**20:,} MB of free storage to set up, "
        f"and {available // 2**20:,} MB is available. {advice}"
    )


def _workspace_database_bundle_paths(db_path: Path) -> list[Path]:
    """Return the SQLite database file, its sidecars, and the import marker."""
    return [
        db_path,
        db_path.with_name(f"{db_path.name}-wal"),
        db_path.with_name(f"{db_path.name}-shm"),
        db_path.with_name(f"{db_path.name}-journal"),
        db_path.with_name(f"{db_path.name}{_IMPORT_MARKER_SUFFIX}"),
    ]


def mark_imported_data(workspace_id: str) -> None:
    """Flag a workspace database as uploaded data that cannot be regenerated.

    A file beside the database rather than a metadata column, because pruning
    runs when the disk is full and may not be able to open SQLite at all.
    """
    db_path = get_workspace_db_path(workspace_id)
    db_path.with_name(f"{db_path.name}{_IMPORT_MARKER_SUFFIX}").touch()


def _remove_workspace_database(workspace_id: str) -> None:
    """Close pooled connections, then delete the database and its sidecars,
    so nothing keeps the old file alive or inherits a hot journal."""
    dispose_workspace_engine(workspace_id)
    for path in _workspace_database_bundle_paths(get_workspace_db_path(workspace_id)):
        path.unlink(missing_ok=True)


def discard_generated_data(workspace_id: str) -> None:
    """Delete a generated workspace's database after a setup that did not
    finish. The data is incomplete, and regenerating rebuilds it anyway."""
    _remove_workspace_database(workspace_id)


def prune_workspace_data_for_free_space(
    min_free_bytes: Optional[int] = None,
) -> list[str]:
    """Delete oldest workspace DB files until the data volume has free space.

    Startup can run before SQLite is writable. This routine only removes
    per-workspace data files, so it can recover space before metadata cleanup
    attempts its first write.
    """
    target_free_bytes = (
        settings.min_data_volume_free_bytes
        if min_free_bytes is None
        else min_free_bytes
    )
    if target_free_bytes <= 0:
        return []

    ensure_workspace_dirs()
    workspaces_dir = workspace_db.WORKSPACES_DIR
    if disk_usage(workspaces_dir).free >= target_free_bytes:
        return []

    db_files = sorted(
        workspaces_dir.glob("*.db"),
        key=lambda path: (path.stat().st_mtime, path.name),
    )
    deleted_workspace_ids: list[str] = []

    for db_path in db_files:
        # Uploaded data has no seed to rebuild it from; never trade it for space.
        if db_path.with_name(f"{db_path.name}{_IMPORT_MARKER_SUFFIX}").exists():
            continue
        if is_valid_workspace_id(db_path.stem):
            dispose_workspace_engine(db_path.stem)
        removed_any = False
        for path in _workspace_database_bundle_paths(db_path):
            try:
                path.unlink()
                removed_any = True
            except FileNotFoundError:
                continue
        free_bytes = disk_usage(workspaces_dir).free
        if removed_any:
            deleted_workspace_ids.append(db_path.stem)
            logger.warning(
                "workspace_data_pruned",
                workspace_id=db_path.stem,
                free_bytes=free_bytes,
                target_free_bytes=target_free_bytes,
            )

        if free_bytes >= target_free_bytes:
            break

    return deleted_workspace_ids


def _fail_workspaces(condition, error_message: str, log_event: str) -> int:
    """Mark every workspace matching `condition` as a retryable failure.

    Runs at startup, when the volume may still be full: a write that fails for
    lack of space is logged and skipped rather than aborting boot. Returns the
    number of workspaces marked.
    """
    with _metadata_session() as db:
        workspaces = db.query(Workspace).filter(condition).all()
        for ws in workspaces:
            ws.status = "failed"
            ws.error_message = error_message
            ws.completed_at = datetime.now(timezone.utc)
        if workspaces:
            try:
                db.commit()
            except OperationalError as exc:
                if not is_storage_full_error(exc):
                    raise
                db.rollback()
                logger.error(log_event, count=len(workspaces), error=str(exc))
                return 0
        return len(workspaces)


def mark_pruned_workspaces_failed(workspace_ids: list[str]) -> int:
    """Mark workspaces whose database files were pruned as retryable failures."""
    if not workspace_ids:
        return 0
    return _fail_workspaces(
        Workspace.id.in_(workspace_ids),
        "Workspace data was pruned to recover storage. You can try again.",
        "mark_pruned_workspaces_failed_skipped_disk_full",
    )


def reconcile_orphaned_workspaces() -> int:
    """Fail workspaces stuck in 'generating' with no live worker.

    Generation runs in a daemon thread that does not survive a process
    restart (dev `--reload`, Railway redeploy). Any workspace still
    'generating' at startup has no worker producing progress, so mark it
    failed cleanly instead of leaving it stuck forever.
    """
    return _fail_workspaces(
        Workspace.status == "generating",
        "Setup was interrupted by a server restart. You can try again.",
        "reconcile_orphaned_workspaces_skipped_disk_full",
    )


def list_workspaces() -> list[Workspace]:
    """Return owner-created workspaces ordered by creation date (newest first)."""
    with _metadata_session() as db:
        return (
            db.query(Workspace)
            .filter(Workspace.source == OWNER_WORKSPACE_SOURCE)
            .order_by(Workspace.created_at.desc())
            .all()
        )


def list_all_workspace_records() -> list[Workspace]:
    """Return all workspace records, including demo and legacy records."""
    with _metadata_session() as db:
        return db.query(Workspace).order_by(Workspace.created_at.desc()).all()


def demo_start_retry_after() -> int | None:
    """Seconds until another public demo may start, or None if one may now."""
    return _demo_starts.retry_after()


def record_demo_start() -> None:
    _demo_starts.add()


def reset_demo_starts() -> None:
    """Forget recorded demo starts. Used by tests."""
    _demo_starts.reset()


def _as_utc(moment: datetime) -> datetime:
    """SQLite returns naive datetimes; they are stored as UTC."""
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


def make_room_for_demo_workspace(protected_workspace_ids: frozenset[str]) -> bool:
    """Reclaim finished demos when their independent pool is full.

    Call while holding the generation start guard so another request cannot
    fill the slot or regenerate a candidate before its database is removed.
    Owner and unclassified legacy records never count against this pool.
    Demos younger than demo_min_age_minutes are kept, so a burst of new
    requests cannot evict a visitor who is still exploring theirs.
    """
    if settings.max_demo_workspaces <= 0:
        return False

    with _metadata_session() as db:
        demos = (
            db.query(Workspace)
            .filter(Workspace.source == DEMO_WORKSPACE_SOURCE)
            .order_by(Workspace.created_at.asc(), Workspace.id.asc())
            .all()
        )

    slots_needed = max(0, len(demos) - settings.max_demo_workspaces + 1)
    old_enough = datetime.now(timezone.utc) - timedelta(minutes=settings.demo_min_age_minutes)
    candidates = [
        ws for ws in demos
        if ws.status in ("failed", "ready")
        and ws.id not in protected_workspace_ids
        and _as_utc(ws.created_at) <= old_enough
    ]
    # The query supplies age order; stable sorting prefers failed demos.
    candidates.sort(key=lambda ws: ws.status != "failed")
    if len(candidates) < slots_needed:
        return False

    for ws in candidates[:slots_needed]:
        delete_workspace(ws.id)
        logger.info("reclaimed_demo_workspace", workspace_id=ws.id, status=ws.status)
    return True


def get_workspace(workspace_id: str) -> Optional[Workspace]:
    """Return a single workspace by ID, or None."""
    with _metadata_session() as db:
        return db.query(Workspace).filter(Workspace.id == workspace_id).first()


def _resolve_scenario_config(
    name: str,
    scenario: str,
    industry: Optional[str],
    customer_count: Optional[int],
    seed: Optional[int],
    churn_rate: Optional[float],
    include_outage: Optional[bool],
    scenario_description: Optional[str],
) -> dict:
    """Merge the caller's overrides onto the chosen scenario's defaults."""
    if scenario == "random":
        # A random scenario rolls its own values; overrides do not apply.
        config = generate_random_scenario()
        config["seed"] = seed if seed is not None else config["seed"]
    else:
        defaults = SCENARIOS.get(scenario) or {**CUSTOM_SCENARIO_DEFAULTS, "company_name": name}
        config = {
            "company_name": defaults["company_name"],
            "industry": industry or defaults["industry"],
            "customer_count": customer_count or defaults["customer_count"],
            "churn_rate": churn_rate if churn_rate is not None else defaults["churn_rate"],
            "profile": defaults["profile"],
            "seed": seed,
            "include_outage": include_outage if include_outage is not None else True,
        }
    return {
        "scenario": scenario,
        **config,
        "scenario_description": scenario_description or "",
    }


def create_workspace(
    name: str,
    scenario: str,
    industry: Optional[str] = None,
    customer_count: Optional[int] = None,
    seed: Optional[int] = None,
    churn_rate: Optional[float] = None,
    include_outage: Optional[bool] = None,
    scenario_description: Optional[str] = None,
    source: str = OWNER_WORKSPACE_SOURCE,
    company_name: Optional[str] = None,
) -> Workspace:
    """Create a new workspace record in the metadata database.

    The returned object carries a one-time plaintext `access_token`; only its
    hash is stored.
    """
    ensure_workspace_dirs()
    access_token = generate_workspace_token()
    config = _resolve_scenario_config(
        name, scenario, industry, customer_count, seed,
        churn_rate, include_outage, scenario_description,
    )
    if company_name:
        config["company_name"] = company_name

    workspace = Workspace(
        id=uuid.uuid4().hex[:12],
        name=name,
        company_name=config["company_name"],
        scenario=scenario,
        source=source,
        industry=config["industry"],
        customer_count=config["customer_count"],
        status="created",
        created_at=datetime.now(timezone.utc),
        seed=config["seed"],
        config_json=json.dumps(config),
        access_token_hash=hash_workspace_token(access_token),
    )

    with _metadata_session() as db:
        db.add(workspace)
        db.commit()
        db.refresh(workspace)
        workspace.access_token = access_token
        return workspace


def rotate_workspace_access_token(workspace_id: str) -> Optional[str]:
    """Replace a workspace access token and return the new plaintext token."""
    access_token = generate_workspace_token()
    with _metadata_session() as db:
        ws = db.query(Workspace).filter(Workspace.id == workspace_id).first()
        if not ws:
            return None
        ws.access_token_hash = hash_workspace_token(access_token)
        db.commit()
        return access_token


def validate_workspace_access_token(workspace_id: str, access_token: str) -> bool:
    """Return whether a workspace access token authorizes that workspace."""
    ws = get_workspace(workspace_id)
    return bool(ws) and workspace_token_matches(access_token, ws.access_token_hash)


def prepare_for_regeneration(workspace_id: str) -> bool:
    """Reset a workspace for regeneration by deleting its stale database.

    An imported workspace keeps its database: the uploaded data is the
    workspace, and regenerating reruns the agents on it. Returns False if the
    workspace doesn't exist. The status flips first so dashboard requests get
    "still being set up" instead of a missing database.
    """
    ws = update_workspace_status(
        workspace_id,
        status="generating",
        current_stage=INITIAL_STAGE,
        stage_index=0,
        total_stages=TOTAL_STAGES,
    )
    if not ws:
        return False

    if ws.scenario != IMPORTED_SCENARIO:
        _remove_workspace_database(workspace_id)
    return True


def update_workspace_status(
    workspace_id: str,
    status: str,
    current_stage: Optional[str] = None,
    stage_index: Optional[int] = None,
    total_stages: Optional[int] = None,
    error_message: Optional[str] = None,
    pipeline_warnings: Optional[str] = None,
) -> Optional[Workspace]:
    """Update workspace status and progress fields.

    Entering 'generating' starts a fresh run: the start time is stamped and
    the previous run's completion time, error, and warnings are cleared.
    """
    with _metadata_session() as db:
        ws = db.query(Workspace).filter(Workspace.id == workspace_id).first()
        if not ws:
            return None
        old_status = ws.status
        ws.status = status
        if status == "generating" and old_status != "generating":
            ws.generation_started_at = datetime.now(timezone.utc)
            ws.completed_at = None
            ws.error_message = None
            ws.pipeline_warnings = None
        if current_stage is not None:
            ws.current_stage = current_stage
        if stage_index is not None:
            ws.stage_index = stage_index
        if total_stages is not None:
            ws.total_stages = total_stages
        if error_message is not None:
            ws.error_message = error_message
        if pipeline_warnings is not None:
            ws.pipeline_warnings = pipeline_warnings
        if status == "ready":
            ws.completed_at = datetime.now(timezone.utc)
            ws.error_message = None
        db.commit()
        db.refresh(ws)
        return ws


def delete_workspace(workspace_id: str) -> bool:
    """Delete a workspace record and its database file."""
    with _metadata_session() as db:
        ws = db.query(Workspace).filter(Workspace.id == workspace_id).first()
        if not ws:
            return False
        db.delete(ws)
        db.commit()

    _remove_workspace_database(workspace_id)
    return True
