import os

from fastapi import HTTPException, Request
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.db.sqlite import create_sqlite_engine
from app.security.auth import (
    ADMIN_TOKEN_HEADER,
    WORKSPACE_ID_HEADER,
    WORKSPACE_TOKEN_HEADER,
    require_admin_token,
    workspace_token_matches,
)

# Legacy global database, used only by the dev CLI scripts in scripts/.
# The API never reads it: dashboard routes go through get_db() below.
DATABASE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__)))),
    "data",
    "nexus.db",
)
DATABASE_URL = f"sqlite:///{DATABASE_PATH}"

engine = create_sqlite_engine(DATABASE_PATH)
SessionLocal = sessionmaker(bind=engine)


class Base(DeclarativeBase):
    pass


def get_db(request: Request):
    """Yield a session on the caller's workspace database.

    Dashboard routes need X-Workspace-ID plus either that workspace's
    X-Workspace-Token or the owner's X-Admin-Token: the owner can read every
    workspace, so opening one needs no token of its own. There is no fallback
    to the global database: a missing, unauthorized, or half-built workspace
    fails with a specific status instead.
    """
    # Imported here because these modules import the ORM models, which in
    # turn import Base from this module.
    from app.db.workspace_db import (
        get_workspace_db_path,
        get_workspace_sessionmaker,
        is_valid_workspace_id,
    )
    from app.services.workspace_manager import get_workspace

    workspace_id = request.headers.get(WORKSPACE_ID_HEADER)
    if not workspace_id:
        raise HTTPException(status_code=401, detail="Workspace ID required")
    if not is_valid_workspace_id(workspace_id):
        raise HTTPException(status_code=400, detail="Invalid workspace ID")

    workspace_token = request.headers.get(WORKSPACE_TOKEN_HEADER)
    if workspace_token:
        workspace = get_workspace(workspace_id)
        if not workspace:
            raise HTTPException(status_code=404, detail="This workspace doesn't exist.")
        if not workspace_token_matches(workspace_token, workspace.access_token_hash):
            raise HTTPException(status_code=403, detail="Invalid workspace token")
    elif request.headers.get(ADMIN_TOKEN_HEADER):
        require_admin_token(request)
        workspace = get_workspace(workspace_id)
        if not workspace:
            raise HTTPException(status_code=404, detail="This workspace doesn't exist.")
    else:
        raise HTTPException(status_code=401, detail="Workspace token required")
    if workspace.status == "generating":
        # The database is being rebuilt: tables may be missing or locked.
        raise HTTPException(status_code=409, detail="This workspace is still being set up.")

    if not get_workspace_db_path(workspace_id).exists():
        raise HTTPException(
            status_code=404,
            detail=f"Workspace database not found: {workspace_id}",
        )

    db = get_workspace_sessionmaker(workspace_id)()
    try:
        yield db
    finally:
        db.close()
