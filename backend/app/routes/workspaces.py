"""Workspace management API routes."""

import math

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from app.config import get_admin_api_token, settings
from app.schemas.workspace import (
    ImportTableSpec,
    WorkspaceImportResponse,
    OwnerAccessCreate,
    OwnerAccessStatusResponse,
    ScenarioResponse,
    WorkspaceAccessTokenResponse,
    WorkspaceCreate,
    WorkspaceCreateResponse,
    WorkspaceListResponse,
    WorkspaceResponse,
)
from app.security.auth import (
    ADMIN_TOKEN_HEADER,
    WORKSPACE_ID_HEADER,
    WORKSPACE_TOKEN_HEADER,
    require_admin_token,
    too_many_attempts,
)
from app.services import workspace_generator
from app.services.owner_access import (
    Outcome,
    check_setup_code,
    create_owner_passcode,
    owner_passcode_configured,
)
from app.services.data_import import TABLES as IMPORT_TABLES
from app.services.data_import import ImportRejected, import_spec, import_workspace
from app.services.scenarios import SCENARIOS
from app.services.workspace_generator import GenerationStartStatus
from app.services.workspace_manager import (
    DEMO_WORKSPACE_SOURCE,
    create_workspace,
    delete_workspace,
    demo_start_retry_after,
    get_workspace,
    list_workspaces,
    make_room_for_demo_workspace,
    mark_pruned_workspaces_failed,
    prune_workspace_data_for_free_space,
    record_demo_start,
    rotate_workspace_access_token,
    validate_workspace_access_token,
)
from app.utils.error_handling import handle_errors

router = APIRouter(prefix="/api/workspaces", tags=["workspaces"])

WORKSPACE_NOT_FOUND = "This workspace doesn't exist."

# HTTP status for each way a generation start can be refused.
_START_REFUSAL_STATUS = {
    GenerationStartStatus.NOT_FOUND: 404,
    GenerationStartStatus.INVALID_STATUS: 409,
    GenerationStartStatus.CAPACITY_REACHED: 429,
    GenerationStartStatus.INSUFFICIENT_STORAGE: 507,
}


def recover_data_volume_space() -> None:
    """Prune old workspace data if the persistent volume is below reserve."""
    pruned_workspace_ids = prune_workspace_data_for_free_space()
    mark_pruned_workspaces_failed(pruned_workspace_ids)


def get_owner_access_status_response() -> OwnerAccessStatusResponse:
    """Describe how owner workspace-management access is currently configured."""
    if get_admin_api_token():
        return OwnerAccessStatusResponse(
            mode="deployment_token",
            setup_required=False,
            owner_access_enabled=True,
        )
    if owner_passcode_configured():
        return OwnerAccessStatusResponse(
            mode="owner_passcode",
            setup_required=False,
            owner_access_enabled=True,
        )
    return OwnerAccessStatusResponse(
        mode="setup_required",
        setup_required=True,
        owner_access_enabled=False,
    )


def require_workspace_detail_access(workspace_id: str, request: Request) -> None:
    """Allow admins or the matching workspace token to read workspace metadata."""
    if request.headers.get(ADMIN_TOKEN_HEADER):
        require_admin_token(request)
        return

    supplied_workspace_id = request.headers.get(WORKSPACE_ID_HEADER)
    supplied_token = request.headers.get(WORKSPACE_TOKEN_HEADER)
    if not supplied_token:
        raise HTTPException(status_code=401, detail="Workspace token required")
    if supplied_workspace_id and supplied_workspace_id != workspace_id:
        raise HTTPException(status_code=403, detail="Invalid workspace token")
    if not validate_workspace_access_token(workspace_id, supplied_token):
        raise HTTPException(status_code=403, detail="Invalid workspace token")


@router.get("/scenarios", response_model=list[ScenarioResponse])
@handle_errors("get_scenarios")
def get_scenarios():
    """Return available company scenario archetypes."""
    return [ScenarioResponse(key=key, **scenario) for key, scenario in SCENARIOS.items()]


@router.get("", response_model=WorkspaceListResponse)
@handle_errors("list_all_workspaces")
def list_all_workspaces(_: None = Depends(require_admin_token)):
    """List owner-created workspaces ordered by creation date."""
    workspaces = list_workspaces()
    return WorkspaceListResponse(
        workspaces=[WorkspaceResponse.model_validate(w) for w in workspaces],
        total=len(workspaces),
    )


@router.post("", response_model=WorkspaceCreateResponse, status_code=201)
@handle_errors("create_new_workspace")
def create_new_workspace(
    body: WorkspaceCreate,
    _: None = Depends(require_admin_token),
):
    """Create a new workspace with the given scenario configuration."""
    recover_data_volume_space()
    if len(list_workspaces()) >= settings.max_workspaces:
        raise HTTPException(status_code=409, detail="Workspace limit reached.")

    ws = create_workspace(
        name=body.name,
        scenario=body.scenario,
        industry=body.industry,
        customer_count=body.customer_count,
        seed=body.seed,
        churn_rate=body.churn_rate,
        include_outage=body.include_outage,
        scenario_description=body.scenario_description,
    )
    return WorkspaceCreateResponse.model_validate(ws)


@router.post("/synthetic", response_model=WorkspaceCreateResponse, status_code=201)
@handle_errors("create_public_synthetic_workspace")
def create_public_synthetic_workspace():
    """Create and start a bounded demo workspace without owner access."""
    if not settings.public_synthetic_access:
        raise HTTPException(
            status_code=403,
            detail="Synthetic workspace access is disabled.",
        )

    with workspace_generator.generation_start_guard() as active_workspace_ids:
        # Reject busy requests before creating records or reclaiming demos.
        if len(active_workspace_ids) >= settings.max_concurrent_generations:
            raise HTTPException(
                status_code=429,
                detail="Generation capacity reached. Try again later.",
            )
        wait = demo_start_retry_after()
        if wait:
            minutes = max(1, math.ceil(wait / 60))
            raise HTTPException(
                status_code=429,
                detail=(
                    "Demo workspaces are in high demand. "
                    f"Try again in {minutes} minute{'' if minutes == 1 else 's'}."
                ),
                headers={"Retry-After": str(wait)},
            )
        recover_data_volume_space()
        if not make_room_for_demo_workspace(active_workspace_ids):
            raise HTTPException(
                status_code=429,
                detail="Demo workspace capacity is temporarily unavailable. Try again later.",
            )

        ws = create_workspace(
            name="Synthetic Workspace",
            scenario="random",
            source=DEMO_WORKSPACE_SOURCE,
        )

        result = workspace_generator.start_generation(ws.id)
        if result.status == GenerationStartStatus.STARTED:
            record_demo_start()
        else:
            delete_workspace(ws.id)
            if result.status == GenerationStartStatus.CAPACITY_REACHED:
                raise HTTPException(status_code=429, detail=result.detail)
            if result.status == GenerationStartStatus.INSUFFICIENT_STORAGE:
                raise HTTPException(
                    status_code=507,
                    detail="The demo server is short on storage right now. Try again later.",
                )
            raise HTTPException(
                status_code=500,
                detail="We couldn't start the demo workspace. Try again.",
            )

        started_ws = get_workspace(ws.id)
        if not started_ws:
            raise HTTPException(
                status_code=500,
                detail="We couldn't load the demo workspace. Try again.",
            )
        started_ws.access_token = ws.access_token
        return WorkspaceCreateResponse.model_validate(started_ws)


@router.get("/import/spec", response_model=list[ImportTableSpec])
@handle_errors("get_import_spec")
def get_import_spec():
    """The CSV files and columns a workspace import accepts."""
    return import_spec()


@router.post("/import", response_model=WorkspaceImportResponse, status_code=201)
@handle_errors("import_workspace")
async def import_workspace_from_csv(request: Request, _: None = Depends(require_admin_token)):
    """Create a workspace from uploaded CSV files and start the agents on it.

    Multipart fields: name, optional company_name, and one file per source
    table (customers is required). The size is checked before the body is
    parsed; validation reports every problem at once with a 422.
    """
    limit = int(settings.max_import_megabytes * 1024 * 1024)
    too_large = HTTPException(
        status_code=413,
        detail=f"Uploads are limited to {settings.max_import_megabytes:g} MB in total.",
    )
    try:
        declared = int(request.headers["content-length"])
    except (KeyError, ValueError):
        raise HTTPException(status_code=411, detail="Uploads must declare their size.")
    if declared > limit:
        raise too_large

    form = await request.form(max_files=len(IMPORT_TABLES) + 2, max_fields=10)
    name = str(form.get("name") or "").strip()
    if not 1 <= len(name) <= 80:
        raise HTTPException(status_code=422, detail="A workspace name of 1 to 80 characters is required.")
    company_name = str(form.get("company_name") or "").strip()[:80] or None
    files = {
        key: await value.read()
        for key, value in form.multi_items() if isinstance(value, UploadFile)
    }
    if sum(len(data) for data in files.values()) > limit:
        raise too_large

    await run_in_threadpool(recover_data_volume_space)
    if len(await run_in_threadpool(list_workspaces)) >= settings.max_workspaces:
        raise HTTPException(status_code=409, detail="Workspace limit reached.")
    try:
        ws, notes = await run_in_threadpool(import_workspace, name, company_name, files)
    except ImportRejected as rejected:
        raise HTTPException(
            status_code=422, detail=[problem.as_dict() for problem in rejected.problems],
        )

    result = await run_in_threadpool(workspace_generator.start_generation, ws.id)
    if result.status != GenerationStartStatus.STARTED:
        notes.append(f"Analysis has not started: {result.detail} Start it from the workspace list.")
    started = await run_in_threadpool(get_workspace, ws.id)
    started.access_token = ws.access_token
    response = WorkspaceImportResponse.model_validate(started)
    return response.model_copy(update={"notes": notes})


@router.get("/owner-access", response_model=OwnerAccessStatusResponse)
@handle_errors("get_owner_access_status")
def get_owner_access_status():
    """Return owner-access setup status for the Workspaces screen."""
    return get_owner_access_status_response()


@router.post("/owner-access", response_model=OwnerAccessStatusResponse, status_code=201)
@handle_errors("create_owner_access")
def create_owner_access(body: OwnerAccessCreate):
    """Create first-run owner access when no deployment token is configured.

    Requires the one-time setup code from the server log, so reaching a fresh
    deployment first is not enough to claim it.
    """
    if get_admin_api_token():
        raise HTTPException(
            status_code=409,
            detail="Owner access is already controlled by the deployment settings.",
        )
    if owner_passcode_configured():
        raise HTTPException(
            status_code=409,
            detail="Owner access is already set up.",
        )

    verdict = check_setup_code(body.setup_code)
    if verdict.outcome is Outcome.THROTTLED:
        raise too_many_attempts("setup code", verdict.retry_after)
    if verdict.outcome is not Outcome.MATCH:
        raise HTTPException(status_code=403, detail="Invalid setup code")

    create_owner_passcode(body.passcode)
    return get_owner_access_status_response()


@router.get("/{workspace_id}", response_model=WorkspaceResponse)
@handle_errors("get_workspace_detail")
def get_workspace_detail(
    workspace_id: str,
    request: Request,
):
    """Get workspace details including generation progress."""
    require_workspace_detail_access(workspace_id, request)
    ws = get_workspace(workspace_id)
    if not ws:
        raise HTTPException(status_code=404, detail=WORKSPACE_NOT_FOUND)

    ws = workspace_generator.fail_if_generation_timed_out(ws)
    return WorkspaceResponse.model_validate(ws)


@router.post("/{workspace_id}/generate", response_model=WorkspaceResponse, status_code=202)
@handle_errors("trigger_generation")
def trigger_generation(
    workspace_id: str,
    _: None = Depends(require_admin_token),
):
    """Start workspace data generation and agent pipeline.

    Accepts 'created', 'failed', or 'ready' status. For 'ready' and
    'failed' workspaces, the old database is deleted before regeneration.
    """
    ws = get_workspace(workspace_id)
    if not ws:
        raise HTTPException(status_code=404, detail=WORKSPACE_NOT_FOUND)
    if ws.status == "generating":
        # Refuse before pruning: reclaiming space is pointless for a no-op.
        raise HTTPException(
            status_code=409,
            detail="This workspace is already being set up.",
        )
    recover_data_volume_space()

    result = workspace_generator.start_generation(workspace_id)
    if result.status != GenerationStartStatus.STARTED:
        status_code = _START_REFUSAL_STATUS.get(result.status)
        if status_code is None:
            raise HTTPException(
                status_code=500,
                detail="We couldn't start the setup process. Try again.",
            )
        raise HTTPException(status_code=status_code, detail=result.detail)

    return WorkspaceResponse.model_validate(get_workspace(workspace_id))


@router.post("/{workspace_id}/cancel", response_model=WorkspaceResponse, status_code=202)
@handle_errors("cancel_generation")
def cancel_generation(workspace_id: str, request: Request):
    """Stop a running setup at its next checkpoint.

    The owner or a holder of the workspace token may cancel. The response is
    the workspace as it stands; it reads 'failed' once the worker stops.
    """
    require_workspace_detail_access(workspace_id, request)
    if not get_workspace(workspace_id):
        raise HTTPException(status_code=404, detail=WORKSPACE_NOT_FOUND)
    if not workspace_generator.request_cancel(workspace_id):
        raise HTTPException(status_code=409, detail="This workspace isn't being set up.")
    return WorkspaceResponse.model_validate(get_workspace(workspace_id))


@router.post("/{workspace_id}/access-token", response_model=WorkspaceAccessTokenResponse)
@handle_errors("rotate_workspace_token")
def rotate_workspace_token(
    workspace_id: str,
    _: None = Depends(require_admin_token),
):
    """Rotate and return a workspace access token for authorized admins."""
    token = rotate_workspace_access_token(workspace_id)
    if not token:
        raise HTTPException(status_code=404, detail=WORKSPACE_NOT_FOUND)
    return WorkspaceAccessTokenResponse(workspace_id=workspace_id, access_token=token)


@router.delete("/{workspace_id}", status_code=204)
@handle_errors("remove_workspace")
def remove_workspace(
    workspace_id: str,
    _: None = Depends(require_admin_token),
):
    """Delete a workspace and its database file."""
    # Holding the start guard keeps a generation from starting mid-delete. A
    # timed-out record can read 'failed' while its worker still writes, and
    # deleting under that worker would leave an orphaned database file.
    with workspace_generator.generation_start_guard() as active_workspace_ids:
        ws = get_workspace(workspace_id)
        if not ws:
            raise HTTPException(status_code=404, detail=WORKSPACE_NOT_FOUND)
        if ws.status == "generating" or workspace_id in active_workspace_ids:
            raise HTTPException(
                status_code=409,
                detail="This workspace can't be deleted while it's being set up.",
            )
        if not delete_workspace(workspace_id):
            raise HTTPException(status_code=404, detail=WORKSPACE_NOT_FOUND)
