"""
Workspace generation orchestration.

Generates synthetic data and runs the full 8-agent pipeline for a workspace.
Runs in a background thread, updating workspace status at each stage.

Stage map (14 total):
    1-7:  Data generation (customers, subscriptions, orders, events, tickets, feedback, campaigns)
    8-13: Agent pipeline (Behavior, Segmentation, Sentiment, Churn, Recommendation, Narrative)
    14:   Finalizing (AuditAgent + QueryAgent)
"""

import json
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

import structlog
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.db.workspace_db import (
    ensure_workspace_dirs,
    get_workspace_engine,
    get_workspace_sessionmaker,
    truncate_workspace_wal,
)
from app.models.workspace import Workspace
from app.services.pipeline import TOTAL_STAGES, AgentSpec, execute_pipeline
from app.services.workspace_manager import (
    IMPORTED_SCENARIO,
    INITIAL_STAGE,
    discard_generated_data,
    get_workspace,
    prepare_for_regeneration,
    setup_storage_shortfall,
    update_workspace_status,
)
from app.utils.error_handling import is_storage_full_error

logger = structlog.get_logger(__name__)

_GENERATION_LOCK = threading.RLock()
_ACTIVE_GENERATIONS: set[str] = set()
# Set to ask a running worker to stop at its next checkpoint.
_CANCEL_REQUESTS: dict[str, threading.Event] = {}

# Progress labels for data stages 1-7. The frontend shows these by stage index
# (components/generation/stages.ts); keep the two lists in the same order.
DATA_STAGE_NAMES = (
    "Customers", "Subscriptions", "Orders", "Events",
    "Tickets", "Feedback", "Campaigns",
)


class GenerationStartStatus(str, Enum):
    """Outcome of attempting to start a workspace generation job."""

    STARTED = "started"
    NOT_FOUND = "not_found"
    INVALID_STATUS = "invalid_status"
    CAPACITY_REACHED = "capacity_reached"
    INSUFFICIENT_STORAGE = "insufficient_storage"
    START_FAILED = "start_failed"


class PipelineAbort(RuntimeError):
    """A critical agent failed. The message comes from the pipeline policy."""


class GenerationCancelled(Exception):
    """Someone with access to the workspace asked its setup to stop."""


@dataclass(frozen=True)
class GenerationStartResult:
    status: GenerationStartStatus
    detail: str


def generation_timeout_seconds(customer_count: int) -> int:
    """Generous timeout budget that scales with workspace size.

    Data generation and the ML/SHAP agents take longer as customer count
    grows, so the budget does too: at least 15 minutes, plus about 0.25s per
    customer, which gives a 5,000-customer workspace about 30 minutes.
    """
    return max(900, 600 + int((customer_count or 0) * 0.25))


def fail_if_generation_timed_out(ws: Workspace) -> Workspace:
    """Fail a workspace whose generation has outlived its budget.

    Called when a client polls progress. The worker checks its own deadline
    only between stages, so a stage that hangs would otherwise leave the
    workspace 'generating' forever.
    """
    if ws.status != "generating":
        return ws

    if not ws.generation_started_at:
        reason = "Timeout: generation state is stale (missing start time)"
    else:
        # SQLite returns naive datetimes; they are stored as UTC.
        started = ws.generation_started_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - started).total_seconds()
        limit = generation_timeout_seconds(ws.customer_count)
        if elapsed <= limit:
            return ws
        reason = f"Timeout: generation exceeded {limit}s limit after {int(elapsed)}s"

    logger.warning("generation_timed_out", workspace_id=ws.id, reason=reason)
    failed = update_workspace_status(ws.id, "failed", error_message=reason) or ws
    # The worker checks its own clock only at checkpoints; stop it now so it
    # does not keep the generation slot and the CPU after being failed.
    request_cancel(ws.id)
    return failed


def active_generation_count() -> int:
    """Return the number of generation workers reserved in this process."""
    with _GENERATION_LOCK:
        return len(_ACTIVE_GENERATIONS)


@contextmanager
def generation_start_guard():
    """Serialize demo admission/cleanup with all generation starts.

    The lock is reentrant because demo admission calls start_generation().
    Keep live workers protected even if a poll has marked their record failed.
    """
    with _GENERATION_LOCK:
        yield frozenset(_ACTIVE_GENERATIONS)


def reset_generation_registry():
    """Clear in-process generation reservations.

    Used by tests and startup reconciliation. It does not cancel running
    threads; production recovery of interrupted jobs is handled by workspace
    status reconciliation.
    """
    with _GENERATION_LOCK:
        _ACTIVE_GENERATIONS.clear()
        _CANCEL_REQUESTS.clear()


def request_cancel(workspace_id: str) -> bool:
    """Ask a running generation to stop; False if none is running."""
    with _GENERATION_LOCK:
        cancel = _CANCEL_REQUESTS.get(workspace_id)
    if cancel is None:
        return False
    cancel.set()
    return True


def _release_generation_slot(workspace_id: str):
    with _GENERATION_LOCK:
        _ACTIVE_GENERATIONS.discard(workspace_id)
        _CANCEL_REQUESTS.pop(workspace_id, None)


def _run_generation_with_release(workspace_id: str):
    try:
        _run_generation(workspace_id)
    finally:
        _release_generation_slot(workspace_id)


def start_generation(workspace_id: str) -> GenerationStartResult:
    """Start workspace generation in a background thread.

    Marks the workspace as 'generating' immediately and spawns the
    generation thread. Returns a status describing whether the job was accepted.
    """
    with _GENERATION_LOCK:
        ws = get_workspace(workspace_id)
        if not ws:
            return GenerationStartResult(
                GenerationStartStatus.NOT_FOUND, "This workspace doesn't exist.",
            )
        if ws.status not in ("created", "failed", "ready"):
            return GenerationStartResult(
                GenerationStartStatus.INVALID_STATUS, "This workspace is already being set up.",
            )
        if workspace_id in _ACTIVE_GENERATIONS:
            return GenerationStartResult(
                GenerationStartStatus.INVALID_STATUS,
                "This workspace is already being set up.",
            )
        if len(_ACTIVE_GENERATIONS) >= settings.max_concurrent_generations:
            return GenerationStartResult(
                GenerationStartStatus.CAPACITY_REACHED,
                "Generation capacity reached. Try again later.",
            )
        shortfall = setup_storage_shortfall(ws)
        if shortfall:
            return GenerationStartResult(GenerationStartStatus.INSUFFICIENT_STORAGE, shortfall)
        _ACTIVE_GENERATIONS.add(workspace_id)
        _CANCEL_REQUESTS[workspace_id] = threading.Event()

    try:
        if ws.status in ("failed", "ready"):
            if not prepare_for_regeneration(workspace_id):
                _release_generation_slot(workspace_id)
                return GenerationStartResult(
                    GenerationStartStatus.NOT_FOUND,
                    "This workspace doesn't exist.",
                )
        else:
            update_workspace_status(
                workspace_id, "generating",
                current_stage=INITIAL_STAGE,
                stage_index=0,
                total_stages=TOTAL_STAGES,
            )

        thread = threading.Thread(
            target=_run_generation_with_release,
            args=(workspace_id,),
            daemon=True,
        )
        thread.start()
    except Exception as exc:
        logger.exception("generation_start_failed", workspace_id=workspace_id)
        _release_generation_slot(workspace_id)
        update_workspace_status(workspace_id, "failed", error_message=str(exc))
        return GenerationStartResult(
            GenerationStartStatus.START_FAILED, "Could not start workspace generation.",
        )

    return GenerationStartResult(
        GenerationStartStatus.STARTED,
        "Generation started.",
    )


def _run_generation(workspace_id: str):
    """Full workspace generation: data gen + agent pipeline.

    Called in a background thread. Updates workspace status at each
    stage so the frontend can poll for progress.
    """
    try:
        gen_start = time.monotonic()

        ws = get_workspace(workspace_id)
        if not ws:
            return

        config = json.loads(ws.config_json) if ws.config_json else {}
        timeout_limit = generation_timeout_seconds(config.get("customer_count", 5000))
        with _GENERATION_LOCK:
            cancel = _CANCEL_REQUESTS.get(workspace_id) or threading.Event()

        def _check_timeout():
            """Checkpoint between stages and data batches: stop if asked to
            or out of time."""
            if cancel.is_set():
                raise GenerationCancelled("Setup was cancelled.")
            if time.monotonic() - gen_start > timeout_limit:
                raise TimeoutError(
                    f"Generation exceeded {timeout_limit}s limit"
                )

        _check_timeout()
        ensure_workspace_dirs()
        ws_engine = get_workspace_engine(workspace_id)
        logger.info(
            "generation_started",
            workspace_id=workspace_id,
            customer_count=config.get("customer_count"),
        )

        def on_data_stage(index, name):
            _check_timeout()
            update_workspace_status(
                workspace_id, "generating",
                current_stage=DATA_STAGE_NAMES[index - 1] if index <= len(DATA_STAGE_NAMES) else name,
                stage_index=index,
                total_stages=TOTAL_STAGES,
            )

        # An imported workspace already holds its source data; only the
        # agents run.
        if config.get("scenario") != IMPORTED_SCENARIO:
            # Imported on first use: this pulls in pandas, numpy, and Faker,
            # which the API process does not need just to boot and serve requests.
            from app.services.data_generation.dataset import generate_dataset

            seed = config.get("seed")
            if seed is None:
                seed = 42

            generate_dataset(
                target_engine=ws_engine,
                customer_count=config.get("customer_count", 5000),
                churn_rate=config.get("churn_rate", 0.15),
                primary_industry=config.get("industry"),
                seed=seed,
                on_stage=on_data_stage,
                include_outage=config.get("include_outage", True),
                checkpoint=_check_timeout,
            )

            _write_workspace_context(ws_engine, config)

        warnings: list[str] = []

        def before_agent(spec: AgentSpec):
            _check_timeout()
            update_workspace_status(
                workspace_id, "generating",
                current_stage=spec.stage_name,
                stage_index=spec.stage_index,
                total_stages=TOTAL_STAGES,
            )

        pipeline = execute_pipeline(
            get_workspace_sessionmaker(workspace_id), before_agent=before_agent,
        )
        for outcome in pipeline:
            if outcome.action == "fatal":
                raise PipelineAbort(outcome.message)
            if outcome.message:
                warnings.append(outcome.message)
        _check_timeout()
        try:
            truncate_workspace_wal(workspace_id)
        except OperationalError:
            # The data is complete; an oversized log only costs disk space.
            logger.warning("workspace_wal_not_truncated", workspace_id=workspace_id, exc_info=True)

        # Guard: if poll-side timeout already marked this failed, don't override
        ws_final = get_workspace(workspace_id)
        if ws_final and ws_final.status == "failed":
            return
        update_workspace_status(
            workspace_id, "ready",
            pipeline_warnings="\n".join(warnings) if warnings else None,
        )
        logger.info(
            "generation_completed",
            workspace_id=workspace_id,
            duration_seconds=round(time.monotonic() - gen_start, 1),
            warnings=len(warnings),
        )

    except Exception as exc:
        # The worker thread has no caller to report to, so without this the
        # only trace of a failed generation was a one-line message in the DB.
        if isinstance(exc, GenerationCancelled):
            logger.info("generation_cancelled", workspace_id=workspace_id)
        else:
            logger.exception("generation_failed", workspace_id=workspace_id)
        failed_ws = get_workspace(workspace_id)
        if failed_ws and failed_ws.scenario != IMPORTED_SCENARIO:
            # A half-written database only takes space. When the volume filled
            # up, deleting it is also what makes room to record the failure.
            discard_generated_data(workspace_id)
        try:
            update_workspace_status(
                workspace_id, "failed",
                error_message=_stored_failure_message(exc),
            )
        except OperationalError as store_exc:
            if not is_storage_full_error(store_exc):
                raise
            # Restart reconciliation marks it failed once there is room.
            logger.error("generation_failure_not_recorded", workspace_id=workspace_id)


def _stored_failure_message(exc: Exception) -> str:
    """Failure text for the workspace record, which any token holder can read.

    Only messages this module writes are kept verbatim. Other exception text
    can carry file paths or SQL, so it stays in the server log.
    """
    if isinstance(exc, (TimeoutError, PipelineAbort, GenerationCancelled)):
        return f"{type(exc).__name__}: {exc}"
    return f"{type(exc).__name__} (details in server logs)"


def _write_workspace_context(engine, config: dict):
    """Write scenario metadata to the workspace_context table."""
    context_rows = {
        "company_name": config.get("company_name", ""),
        "scenario": config.get("scenario", ""),
        "scenario_description": config.get("scenario_description", ""),
        "industry": config.get("industry", ""),
        "profile": config.get("profile", ""),
    }

    with engine.begin() as conn:
        conn.execute(text("DELETE FROM workspace_context"))
        conn.execute(
            text("INSERT INTO workspace_context (key, value) VALUES (:k, :v)"),
            [{"k": key, "v": value} for key, value in context_rows.items()],
        )
