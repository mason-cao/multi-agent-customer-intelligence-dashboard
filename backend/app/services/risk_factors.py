"""Read the ChurnAgent's stored risk factors defensively."""

import json


def parse_risk_factors(raw_value) -> list[dict]:
    """Return the factor dicts from a churn prediction's JSON, skipping junk."""
    try:
        factors = json.loads(raw_value) if isinstance(raw_value, str) else raw_value
    except (json.JSONDecodeError, TypeError):
        return []

    if not isinstance(factors, list):
        return []
    return [factor for factor in factors if isinstance(factor, dict)]
