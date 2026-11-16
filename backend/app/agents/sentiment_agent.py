"""SentimentAgent: score feedback and support tickets, then roll up per customer.

Deterministic keyword-and-metadata scoring (no LLM), so every score can be
traced back to a rating, a ticket category, or a matched word.
"""

import json
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

import pandas as pd
from sqlalchemy import text

from app.agents.base import BaseAgent
from app.agents.sentiment.definitions import (
    CATEGORY_SCORES,
    EMOTION_KEYWORDS,
    NEGATIVE_THRESHOLD,
    NEGATIVE_WORDS,
    POSITIVE_THRESHOLD,
    POSITIVE_WORDS,
    PRIORITY_MODIFIERS,
    RESOLUTION_MODIFIERS,
    TOPIC_KEYWORDS,
)
from app.db.outputs import replace_output


def _keyword_patterns(taxonomy: Dict[str, List[str]]) -> Dict[str, re.Pattern]:
    """Compile each label's keywords into one pattern anchored at a word start.

    Keywords are stems ("onboard" should match "onboarding"), so only the
    leading edge is anchored. Plain substring matching tagged any text
    containing "guide" or "build" as usability because of the keyword "ui".
    """
    return {
        label: re.compile(r"\b(?:" + "|".join(map(re.escape, keywords)) + ")")
        for label, keywords in taxonomy.items()
    }


TOPIC_PATTERNS = _keyword_patterns(TOPIC_KEYWORDS)
EMOTION_PATTERNS = _keyword_patterns(EMOTION_KEYWORDS)


class SentimentAgent(BaseAgent):

    @property
    def name(self) -> str:
        return "sentiment"

    def run(self, db) -> Dict[str, Any]:
        # Everything goes through the session's own connection: the bulk write
        # below can spill SQLite's page cache and hold an exclusive lock until
        # commit, which would block a read on any second connection.
        conn = db.connection()

        feedback = pd.read_sql(
            text(
                "SELECT feedback_id, customer_id, submitted_at, "
                "channel, rating, text FROM feedback"
            ),
            conn,
        )
        tickets = pd.read_sql(
            text(
                "SELECT ticket_id, customer_id, category, priority, "
                "text, resolution_status FROM support_tickets"
            ),
            conn,
        )
        self._logger.info(
            "loaded_sources", feedback=len(feedback), tickets=len(tickets),
        )

        fb_results = self._score_feedback(feedback)
        tk_results = self._score_tickets(tickets)

        scored = [frame for frame in (fb_results, tk_results) if not frame.empty]
        all_results = (
            pd.concat(scored, ignore_index=True) if scored
            else pd.DataFrame(columns=RESULT_COLUMNS)
        )
        all_results["computed_at"] = datetime.now(timezone.utc).isoformat()

        # Count topics before the lists are serialized for storage.
        topic_counts = Counter(
            topic for topics in all_results["topics"] for topic in topics
        )
        for column in ("emotions", "topics"):
            all_results[column] = all_results[column].map(json.dumps)

        replace_output(db, "sentiment_results", all_results)

        customers_updated = self._update_customer_aggregates(all_results, feedback, db)

        label_dist = all_results["sentiment_label"].value_counts().to_dict()
        avg_score = round(float(all_results["sentiment_score"].mean()), 4)
        top_topics = dict(topic_counts.most_common(10))

        self._logger.info(
            "sentiment_complete",
            total_docs=len(all_results),
            label_distribution=label_dist,
            avg_score=avg_score,
        )

        total_customers = db.execute(
            text("SELECT COUNT(*) FROM customers")
        ).scalar_one()

        return {
            "status": "completed",
            "rows_affected": len(all_results),
            "input_doc_count": len(feedback) + len(tickets),
            "total_customers": int(total_customers),
            "tokens_used": 0,
            "model_used": None,
            "sentiment_summary": {
                "total_documents": len(all_results),
                "by_source": {
                    "feedback": len(fb_results),
                    "ticket": len(tk_results),
                },
                "label_distribution": label_dist,
                "avg_score": avg_score,
                "top_topics": top_topics,
                "customers_with_sentiment": customers_updated["with_sentiment"],
                "customers_with_nps": customers_updated["with_nps"],
            },
        }

    def _score_feedback(self, df: pd.DataFrame) -> pd.DataFrame:
        """Score feedback from its 1-10 rating, nudged by keywords in the text."""
        rows = []
        for r in df.itertuples(index=False):
            txt = r.text or ""
            # Keywords are scaled to +/-0.075 so the rating dominates.
            score = _clamp(_rating_score(r.rating) + _keyword_adjustment(txt) * 0.5)
            rows.append(_result_row(
                r.feedback_id, "feedback", r.customer_id, score, _extract_topics(txt), txt,
            ))
        return pd.DataFrame(rows, columns=RESULT_COLUMNS)

    def _score_tickets(self, df: pd.DataFrame) -> pd.DataFrame:
        """Score tickets from category, priority, and resolution, plus keywords."""
        rows = []
        for r in df.itertuples(index=False):
            txt = r.text or ""
            category = r.category or ""
            score = _clamp(
                CATEGORY_SCORES.get(category, -0.20)
                + PRIORITY_MODIFIERS.get(r.priority or "medium", 0.0)
                + RESOLUTION_MODIFIERS.get(r.resolution_status or "open", 0.0)
                + _keyword_adjustment(txt)
            )
            # The ticket's own category leads, followed by keyword matches.
            candidates = [category, *_extract_topics(txt)] if category else _extract_topics(txt)
            topics = list(dict.fromkeys(candidates))[:5]
            rows.append(_result_row(r.ticket_id, "ticket", r.customer_id, score, topics, txt))
        return pd.DataFrame(rows, columns=RESULT_COLUMNS)

    def _update_customer_aggregates(
        self, results: pd.DataFrame, feedback: pd.DataFrame, db,
    ) -> Dict[str, int]:
        """Write each customer's average sentiment and latest NPS rating to
        customer_features."""
        avg_sentiment = results.groupby("customer_id")["sentiment_score"].mean().round(4)

        nps = feedback[(feedback["channel"] == "nps_survey") & feedback["rating"].notna()]
        latest_nps = nps.sort_values("submitted_at").groupby("customer_id")["rating"].last()

        # executemany: one statement per column, not one round-trip per customer.
        updates = (
            ("avg_sentiment", [
                {"value": float(score), "cid": cid} for cid, score in avg_sentiment.items()
            ]),
            ("nps_score", [
                {"value": int(rating), "cid": cid} for cid, rating in latest_nps.items()
            ]),
        )
        for column, params in updates:
            if params:
                db.execute(
                    text(
                        f"UPDATE customer_features SET {column} = :value "
                        "WHERE customer_id = :cid"
                    ),
                    params,
                )

        counts = {"with_sentiment": len(avg_sentiment), "with_nps": len(latest_nps)}
        self._logger.info("customer_aggregates_updated", **counts)
        return counts

    def validate_output(
        self, output: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        errors = []

        rows = output.get("rows_affected", 0)
        input_doc_count = output.get("input_doc_count", 0)
        if rows == 0:
            errors.append("No rows written to sentiment_results")
        elif input_doc_count > 0 and rows < input_doc_count * 0.9:
            errors.append(f"Expected ~{input_doc_count} rows, got {rows}")

        summary = output.get("sentiment_summary", {})
        dist = summary.get("label_distribution", {})

        # All three labels must be present
        expected_labels = {"positive", "neutral", "negative"}
        missing = expected_labels - set(dist.keys())
        if missing:
            errors.append(f"Missing sentiment labels: {missing}")

        # No single label should dominate (>80%)
        total = sum(dist.values()) if dist else 0
        if total > 0:
            for label, count in dist.items():
                frac = count / total
                if frac > 0.80:
                    errors.append(
                        f"Label '{label}' dominates at {frac:.1%} (>80%)"
                    )

        # Average score should be reasonable
        avg = summary.get("avg_score", 0)
        if not (-0.5 <= avg <= 0.5):
            errors.append(
                f"avg_score {avg} outside expected range [-0.5, 0.5]"
            )

        # Should have updated a meaningful fraction of customers
        with_sent = summary.get("customers_with_sentiment", 0)
        total_customers = output.get("total_customers", 0)
        if total_customers > 0 and with_sent < total_customers * 0.5:
            errors.append(
                f"Only {with_sent} of {total_customers} customers got avg_sentiment (expected 50%+)"
            )

        return (len(errors) == 0, errors)



RESULT_COLUMNS = [
    "document_id", "document_type", "customer_id", "sentiment_score",
    "sentiment_label", "emotions", "topics", "summary",
]


def _result_row(
    document_id: str, document_type: str, customer_id: str,
    score: float, topics: List[str], text_value: str,
) -> Dict[str, Any]:
    return {
        "document_id": document_id,
        "document_type": document_type,
        "customer_id": customer_id,
        "sentiment_score": score,
        "sentiment_label": _score_to_label(score),
        "emotions": _extract_emotions(text_value, score),
        "topics": topics,
        "summary": text_value[:200],
    }


def _clamp(score: float) -> float:
    return round(max(-1.0, min(1.0, score)), 4)


def _rating_score(rating) -> float:
    """Map a 1-10 rating linearly onto [-1, 1] (5.5 is neutral).

    A missing rating contributes nothing, leaving the text to decide. Without
    this guard NaN slipped through the clamp and came out as a perfect +1.0.
    """
    if pd.isna(rating):
        return 0.0
    return (float(rating) - 5.5) / 4.5


def _keyword_adjustment(text_value: str) -> float:
    """Net positive-minus-negative keyword count, scaled into [-0.15, 0.15]."""
    words = set(re.findall(r"\b\w+\b", text_value.lower()))
    net = len(words & POSITIVE_WORDS) - len(words & NEGATIVE_WORDS)
    return max(-0.15, min(0.15, net * 0.05))


def _matching_labels(text_value: str, patterns: Dict[str, re.Pattern]) -> List[str]:
    lowered = text_value.lower()
    return [label for label, pattern in patterns.items() if pattern.search(lowered)]


def _extract_topics(text_value: str) -> List[str]:
    """Up to three taxonomy topics mentioned in the text."""
    return _matching_labels(text_value, TOPIC_PATTERNS)[:3]


def _extract_emotions(text_value: str, score: float) -> List[str]:
    """Up to three emotions from keywords, or one inferred from the score."""
    emotions = _matching_labels(text_value, EMOTION_PATTERNS)
    if emotions:
        return emotions[:3]
    if score > 0.3:
        return ["satisfaction"]
    if score < -0.3:
        return ["frustration"]
    return ["indifference"]


def _score_to_label(score: float) -> str:
    if score < NEGATIVE_THRESHOLD:
        return "negative"
    if score > POSITIVE_THRESHOLD:
        return "positive"
    return "neutral"
