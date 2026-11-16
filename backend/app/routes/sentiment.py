from fastapi import APIRouter, Depends
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.sentiment_result import SentimentResult
from app.schemas.sentiment import SentimentSummaryResponse
from app.utils.error_handling import handle_errors

router = APIRouter(prefix="/api/sentiment", tags=["sentiment"])

TOP_TOPIC_LIMIT = 15

# Unpack each document's JSON topic list inside SQLite instead of shipping
# every row to Python. Rows whose topics are not a JSON array are skipped.
_TOPIC_SUMMARY = text(
    "SELECT topic.value AS topic, COUNT(*) AS count, "
    "       AVG(sr.sentiment_score) AS avg_sentiment "
    "FROM sentiment_results sr, json_each(sr.topics) topic "
    "WHERE json_valid(sr.topics) AND json_type(sr.topics) = 'array' "
    "  AND topic.type = 'text' "
    "GROUP BY topic.value "
    "ORDER BY count DESC, topic.value "
    "LIMIT :limit"
)


@router.get("/summary", response_model=SentimentSummaryResponse)
@handle_errors("get_sentiment_summary")
def get_sentiment_summary(db: Session = Depends(get_db)):
    """Sentiment distribution, average score, and top topics."""
    label_rows = (
        db.query(
            SentimentResult.sentiment_label,
            func.count(SentimentResult.document_id),
            func.sum(SentimentResult.sentiment_score),
        )
        .group_by(SentimentResult.sentiment_label)
        .all()
    )
    distribution = {label: count for label, count, _ in label_rows}
    total = sum(distribution.values())
    score_sum = sum(label_sum or 0.0 for _, _, label_sum in label_rows)

    topics = db.execute(_TOPIC_SUMMARY, {"limit": TOP_TOPIC_LIMIT}).mappings()

    return {
        "distribution": distribution,
        "avg_score": round(score_sum / total, 4) if total else 0.0,
        "total": total,
        "topics": [
            {
                "topic": row["topic"],
                "count": row["count"],
                "avg_sentiment": round(row["avg_sentiment"], 4),
            }
            for row in topics
        ],
    }
