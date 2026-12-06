"""ChurnAgent: gradient-boosted churn scores with SHAP-based explanations.

The model predicts churn within the next PREDICTION_HORIZON_DAYS. It trains on
monthly snapshots: at each cutoff, every customer still active is measured as
of that date and labelled by whether they churned in the following horizon.
Nothing recorded after a cutoff reaches its features, so the model cannot
learn from the silence that follows a customer leaving.

Retained snapshots are sampled down to bound training time and the scores are
corrected for that sampling, so a probability reads as the chance of churning
in the next horizon. Only active customers are scored, as of the end of the
window. Out-of-fold ROC-AUC, with each customer's snapshots kept in one fold,
reports how well the model separates future churners from customers who
stayed; a model fitted on every training row supplies the SHAP values behind
each customer's risk factors.
"""

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedGroupKFold, cross_val_predict
from sqlalchemy import text

from app.agents.base import BaseAgent
from app.agents.churn.definitions import (
    CV_FOLDS,
    FEATURE_DEFAULTS,
    FEATURE_DISPLAY_NAMES,
    MIN_NEGATIVE_SAMPLES,
    MIN_ROC_AUC,
    MIN_SNAPSHOT_TENURE_DAYS,
    MODEL_FEATURES,
    MODEL_PARAMS,
    NEGATIVES_PER_POSITIVE,
    PREDICTION_HORIZON_DAYS,
    SCORING_VERSION,
    TIER_RISK_MULTIPLES,
)
from app.agents.churn.explanations import (
    _assign_tiers,
    _generate_explanation,
    _tier_thresholds,
    _top_shap_factors,
)
from app.db.outputs import replace_output
from app.services.feature_engine import (
    compute_event_features,
    compute_revenue_features,
    compute_sentiment_features,
    compute_support_features,
    compute_tenure_features,
    workspace_reference_date,
)

POINT_IN_TIME_FEATURES = (
    compute_event_features,
    compute_revenue_features,
    compute_support_features,
    compute_tenure_features,
    compute_sentiment_features,
)


class ChurnAgent(BaseAgent):

    @property
    def name(self) -> str:
        return "churn"

    def run(self, db) -> Dict[str, Any]:
        conn = db.connection()
        customers = pd.read_sql(
            text("SELECT customer_id, signup_date, is_churned, churned_date FROM customers"),
            conn,
        )
        reference = workspace_reference_date(conn)
        training, keep_fraction = _training_panel(customers, reference)
        scoring = _scoring_snapshots(customers, reference)
        self._logger.info(
            "snapshots_built",
            training=len(training),
            training_churned=int(training["label"].sum()),
            negative_sample_fraction=round(keep_fraction, 4),
            scoring=len(scoring),
        )

        if scoring.empty:
            return _failure("No active customers to score")

        labels = training["label"].to_numpy(dtype=int)
        # Stratified folds need at least one churned and one retained snapshot
        # each. Shrink the fold count for tiny workspaces, and say so plainly
        # when there is nothing to learn from.
        folds = min(CV_FOLDS, int(np.bincount(labels, minlength=2).min()))
        if folds < 2:
            return _failure(
                "Churn model needs at least 2 churned and 2 retained customers; "
                f"found {int(labels.sum())} churned of {len(labels)}"
            )
        usual_rate = _usual_churn_rate(labels, keep_fraction)

        subscriptions = _subscription_features(conn)
        # Features are computed per cutoff: each round lists a customer once.
        training = pd.concat(
            [
                _with_features(conn, rows, subscriptions)
                for _, rows in training.groupby("as_of", sort=False)
            ],
            ignore_index=True,
        )
        y = training["label"].to_numpy(dtype=int)
        X_train = training[MODEL_FEATURES].to_numpy(dtype=float)
        X_score = _with_features(conn, scoring, subscriptions)[MODEL_FEATURES].to_numpy(dtype=float)

        # One customer's monthly snapshots are near-duplicates; keeping them in
        # one fold stops the score from rewarding memorised customers.
        out_of_fold = cross_val_predict(
            GradientBoostingClassifier(**MODEL_PARAMS),
            X_train, y, groups=training["customer_id"],
            cv=StratifiedGroupKFold(
                n_splits=folds, shuffle=True, random_state=MODEL_PARAMS["random_state"],
            ),
            method="predict_proba",
        )[:, 1]
        roc_auc = round(float(roc_auc_score(y, out_of_fold)), 4)

        model = GradientBoostingClassifier(**MODEL_PARAMS).fit(X_train, y)
        probabilities = _undo_negative_sampling(
            model.predict_proba(X_score)[:, 1], keep_fraction,
        )
        shap_matrix, global_importance = self._compute_shap(model, X_score)

        predictions = self._build_predictions(
            scoring["customer_id"].to_numpy(), probabilities, shap_matrix, X_score, usual_rate,
        )
        replace_output(db, "churn_predictions", predictions)

        tier_dist = predictions["risk_tier"].value_counts().to_dict()
        avg_prob = round(float(probabilities.mean()), 4)
        self._logger.info(
            "churn_complete",
            rows=len(predictions),
            tier_distribution=tier_dist,
            avg_probability=avg_prob,
            roc_auc=roc_auc,
        )

        return {
            "status": "completed",
            "rows_affected": len(predictions),
            "input_count": len(scoring),
            "tokens_used": 0,
            "model_used": None,
            "churn_summary": {
                "scoring_version": SCORING_VERSION,
                "model_type": "GradientBoostingClassifier",
                "model_params": MODEL_PARAMS,
                "prediction_horizon_days": PREDICTION_HORIZON_DAYS,
                "reference_date": reference.date().isoformat(),
                "tier_distribution": tier_dist,
                "historical_churn_rate": round(usual_rate, 4),
                "tier_thresholds": {
                    tier: round(threshold, 4)
                    for tier, threshold in _tier_thresholds(usual_rate).items()
                },
                "avg_churn_probability": avg_prob,
                "roc_auc": roc_auc,
                "global_feature_importance": global_importance,
                "total_customers_scored": len(predictions),
                "training_snapshots": len(y),
                "training_churned": int(y.sum()),
                "negative_sample_fraction": round(keep_fraction, 4),
            },
        }

    def validate_output(
        self, output: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        errors = []

        rows = output.get("rows_affected", 0)
        input_count = output.get("input_count", 0)
        if rows == 0:
            errors.append("No rows written to churn_predictions")
        elif input_count > 0 and rows < input_count * 0.9:
            errors.append(f"Expected ~{input_count} rows, got {rows}")

        summary = output.get("churn_summary", {})

        # Tiers follow absolute risk, so a healthy base can be mostly Low and
        # leave a tier empty; only unknown tier names are an error.
        tier_dist = summary.get("tier_distribution", {})
        invalid = set(tier_dist) - {tier for _, tier in TIER_RISK_MULTIPLES}
        if invalid:
            errors.append(f"Invalid risk_tier values: {invalid}")

        usual_rate = summary.get("historical_churn_rate", 0)
        if not (0.0 < usual_rate < 1.0):
            errors.append(f"historical_churn_rate {usual_rate} outside range (0, 1)")

        avg = summary.get("avg_churn_probability", -1)
        if not (0.0 < avg < 0.50):
            errors.append(
                f"avg_churn_probability {avg} outside range (0, 0.50)"
            )

        auc = summary.get("roc_auc", 0)
        if auc < MIN_ROC_AUC:
            errors.append(f"roc_auc {auc} below {MIN_ROC_AUC}")

        return (len(errors) == 0, errors)

    def _compute_shap(self, model, X):
        """Compute per-customer SHAP values and global feature importance."""
        import shap

        explainer = shap.TreeExplainer(model)
        shap_values = explainer.shap_values(X)

        # Handle both list and ndarray returns (SHAP version differences)
        if isinstance(shap_values, list):
            shap_values = shap_values[1]  # positive class

        # Global importance: mean |SHAP| per feature, sorted descending
        global_importance = {}
        for i, name in enumerate(MODEL_FEATURES):
            display = FEATURE_DISPLAY_NAMES.get(name, name)
            importance = round(float(np.abs(shap_values[:, i]).mean()), 4)
            global_importance[display] = importance

        global_importance = dict(
            sorted(global_importance.items(), key=lambda x: -x[1])
        )

        self._logger.info(
            "shap_computed",
            top_features=list(global_importance.keys())[:5],
        )
        return shap_values, global_importance

    def _build_predictions(
        self, customer_ids, probabilities, shap_matrix, X, usual_rate
    ):
        """Build the output DataFrame with tiers, risk factors, and explanations."""
        now = datetime.now(timezone.utc).isoformat()

        tiers = _assign_tiers(probabilities, usual_rate)
        tier_counts = dict(zip(*np.unique(tiers, return_counts=True)))
        self._logger.info("tiers_assigned", distribution=tier_counts)

        rows = []

        for i, cid in enumerate(customer_ids):
            prob = round(float(probabilities[i]), 4)
            tier = tiers[i]
            factors = _top_shap_factors(shap_matrix[i], X[i])
            explanation = _generate_explanation(prob, tier, factors)

            rows.append(
                {
                    "customer_id": cid,
                    "churn_probability": prob,
                    "risk_tier": tier,
                    "top_risk_factors": json.dumps(factors),
                    "explanation": explanation,
                    "scoring_version": SCORING_VERSION,
                    "computed_at": now,
                }
            )

        return pd.DataFrame(rows)


def _failure(error: str) -> Dict[str, Any]:
    return {
        "status": "failed",
        "rows_affected": 0,
        "tokens_used": 0,
        "model_used": None,
        "error": error,
    }


def _training_panel(customers: pd.DataFrame, reference: datetime) -> Tuple[pd.DataFrame, float]:
    """Monthly at-risk snapshots, labelled by churn within the next horizon.

    Cutoffs step back one horizon at a time from the last fully observed one.
    At each, a customer is at risk with enough history behind them and no
    churn yet. Every churn snapshot is kept and retained snapshots are sampled;
    returns the rows and the fraction of retained snapshots kept.
    """
    horizon = pd.Timedelta(days=PREDICTION_HORIZON_DAYS)
    min_history = pd.Timedelta(days=MIN_SNAPSHOT_TENURE_DAYS)
    signup = pd.to_datetime(customers["signup_date"], errors="coerce")
    churn_date = pd.to_datetime(customers["churned_date"], errors="coerce")
    churned = customers["is_churned"].astype(bool)
    # A churned customer without a churn date cannot be placed in time.
    placeable = signup.notna() & ~(churned & churn_date.isna())

    rounds = []
    cutoff = pd.Timestamp(reference) - horizon
    while placeable.any() and cutoff - min_history >= signup[placeable].min():
        at_risk = (
            placeable
            & (signup <= cutoff - min_history)
            & (churn_date.isna() | (churn_date > cutoff))
        )
        rounds.append(pd.DataFrame({
            "customer_id": customers.loc[at_risk, "customer_id"],
            "as_of": cutoff,
            "label": (churn_date[at_risk] <= cutoff + horizon).astype(int),
        }))
        cutoff -= horizon

    columns = ["customer_id", "as_of", "label"]
    panel = pd.concat(rounds, ignore_index=True) if rounds else pd.DataFrame(columns=columns)
    positives = panel[panel["label"] == 1]
    negatives = panel[panel["label"] == 0]
    keep = min(len(negatives), max(MIN_NEGATIVE_SAMPLES, NEGATIVES_PER_POSITIVE * len(positives)))
    sampled = negatives.sample(n=keep, random_state=MODEL_PARAMS["random_state"])
    keep_fraction = keep / len(negatives) if len(negatives) else 1.0
    return pd.concat([positives, sampled], ignore_index=True)[columns], keep_fraction


def _usual_churn_rate(labels: np.ndarray, keep_fraction: float) -> float:
    """Share of monthly snapshots followed by churn within the horizon.

    Retained snapshots were sampled down to keep_fraction, so each one kept
    stands for 1 / keep_fraction of the full history.
    """
    churned = float(labels.sum())
    retained = (len(labels) - churned) / keep_fraction
    return churned / (churned + retained)


def _undo_negative_sampling(probabilities: np.ndarray, keep_fraction: float) -> np.ndarray:
    """Map scores from the sampled training set back to the full population.

    Keeping a fraction f of retained rows multiplies the odds of churn by 1/f,
    so the population odds are the model's odds times f.
    """
    scaled = probabilities * keep_fraction
    return scaled / (scaled + 1.0 - probabilities)


def _scoring_snapshots(customers: pd.DataFrame, reference: datetime) -> pd.DataFrame:
    """Active customers, measured at the end of the workspace's data."""
    active = customers[~customers["is_churned"].astype(bool)]
    return pd.DataFrame({
        "customer_id": active["customer_id"],
        "as_of": pd.Timestamp(reference),
    }).reset_index(drop=True)


def _subscription_features(conn) -> pd.DataFrame:
    """Per-customer MRR, payment failures, and auto-renewal (0 if any
    subscription has it off). The source data has no history for these."""
    subscriptions = pd.read_sql(
        text("SELECT customer_id, mrr, payment_failures_90d, auto_renew FROM subscriptions"),
        conn,
    )
    return (
        subscriptions.groupby("customer_id")
        .agg({"mrr": "sum", "payment_failures_90d": "sum", "auto_renew": "min"})
        .reset_index()
    )


def _with_features(conn, snapshots: pd.DataFrame, subscriptions: pd.DataFrame) -> pd.DataFrame:
    """The snapshots, in order, with MODEL_FEATURES measured at each cutoff.
    Each customer may appear only once."""
    frame = snapshots
    for compute in POINT_IN_TIME_FEATURES:
        frame = frame.merge(
            compute(conn, snapshots[["customer_id", "as_of"]]),
            on="customer_id", how="left",
        )
    frame = frame.merge(subscriptions, on="customer_id", how="left")
    return frame.fillna(FEATURE_DEFAULTS)
