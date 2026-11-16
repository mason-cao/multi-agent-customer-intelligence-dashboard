from typing import List

import structlog
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.schemas.query import QueryRequest, QueryResultItem, QuerySuggestion
from app.utils.error_handling import handle_errors
from app.utils.privacy import text_log_metadata

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/query", tags=["query"])


@router.post("", response_model=QueryResultItem)
@handle_errors("submit_query")
def submit_query(body: QueryRequest, db: Session = Depends(get_db)):
    """Submit a natural language question to the QueryAgent."""
    logger.info("submit_query", **text_log_metadata(body.question))
    # Imported on first use: the agent pulls in pandas, which the API process
    # does not need just to boot.
    from app.agents.query_agent import QueryAgent
    from app.services.llm_client import get_llm_client

    # Mock-first: with no API key the client is inert and the deterministic
    # engine answers alone. A real key only adds whitelisted intent routing
    # for questions the keyword matcher could not place.
    return QueryAgent().answer_question(
        body.question, db.get_bind(), llm_client=get_llm_client(),
    )


@router.get("/suggestions", response_model=List[QuerySuggestion])
@handle_errors("query_suggestions")
def query_suggestions():
    """Guided prompt suggestions, derived from the intent registry. No workspace
    data is needed, so this works before any query has been run."""
    from app.agents.query.intents import build_suggestions

    return build_suggestions()
