"""The churn model card: metrics recorded by the latest ChurnAgent run."""

import json

from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.models.agent_run import AgentRun
from app.schemas.churn import ChurnModelCard, FeatureImportance

TOP_FEATURES = 6


def build_churn_model_card(db: Session) -> ChurnModelCard:
    """Describe the model behind the current churn scores.

    Runs recorded before agents kept their summaries have no metrics, and the
    card says so rather than guessing.
    """
    run = (
        db.query(AgentRun)
        .filter(AgentRun.agent_name == "churn", AgentRun.status.in_(("completed", "partial")))
        .order_by(desc(AgentRun.started_at), desc(AgentRun.id))
        .first()
    )
    try:
        summary = json.loads(run.output_data)["churn_summary"] if run and run.output_data else None
    except (json.JSONDecodeError, KeyError, TypeError):
        summary = None
    if not isinstance(summary, dict):
        return ChurnModelCard(available=False)

    importance = summary.get("global_feature_importance") or {}
    return ChurnModelCard(
        available=True,
        scoring_version=summary.get("scoring_version"),
        model_type=summary.get("model_type"),
        prediction_horizon_days=summary.get("prediction_horizon_days"),
        roc_auc=summary.get("roc_auc"),
        avg_churn_probability=summary.get("avg_churn_probability"),
        historical_churn_rate=summary.get("historical_churn_rate"),
        tier_thresholds=summary.get("tier_thresholds") or {},
        training_snapshots=summary.get("training_snapshots"),
        training_churned=summary.get("training_churned"),
        customers_scored=summary.get("total_customers_scored"),
        top_features=[
            FeatureImportance(feature=name, importance=value)
            for name, value in sorted(importance.items(), key=lambda item: -item[1])[:TOP_FEATURES]
        ],
        trained_at=run.completed_at,
    )
