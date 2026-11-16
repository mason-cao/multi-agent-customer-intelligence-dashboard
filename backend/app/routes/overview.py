from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.schemas.overview import NarrativeResponse, OverviewKpis, OverviewTrends
from app.services import overview
from app.utils.error_handling import handle_errors

router = APIRouter(prefix="/api/overview", tags=["overview"])


@router.get("/kpis", response_model=OverviewKpis)
@handle_errors("get_overview_kpis")
def get_overview_kpis(db: Session = Depends(get_db)):
    """Headline KPI cards."""
    return overview.build_kpis(db)


@router.get("/narrative", response_model=NarrativeResponse)
@handle_errors("get_narrative")
def get_narrative(db: Session = Depends(get_db)):
    """Executive summary with supporting metrics, highlights, and concerns."""
    return overview.build_narrative(db)


@router.get("/trends", response_model=OverviewTrends)
@handle_errors("get_overview_trends")
def get_overview_trends(db: Session = Depends(get_db)):
    """Weekly revenue and cumulative customer counts for the KPI sparklines."""
    return overview.build_trends(db)
