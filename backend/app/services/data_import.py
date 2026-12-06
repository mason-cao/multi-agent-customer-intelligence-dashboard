"""Build a workspace from uploaded CSV files instead of generated data.

Each upload maps to one source table. Values are checked and rewritten into
the same formats the generator produces (ISO dates, ISO timestamps without a
zone), because the feature queries compare dates as text. Every problem in
every file is collected, so one round trip shows everything to fix. Nothing is
written unless the whole upload is valid.
"""

import io
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

import pandas as pd

from app.db.database import Base
from app.db.workspace_db import get_workspace_engine
from app.models.workspace import Workspace
from app.services.workspace_manager import (
    IMPORTED_SCENARIO,
    create_workspace,
    delete_workspace,
    mark_imported_data,
)

MAX_CUSTOMERS = 10_000
MIN_CHURNED = MIN_ACTIVE = 2
_ROWS_SHOWN = 5

Kind = Literal["text", "date", "timestamp", "number", "integer", "flag"]


@dataclass(frozen=True)
class Column:
    name: str
    kind: Kind = "text"
    required: bool = False
    default: Any = None
    description: str = ""


@dataclass(frozen=True)
class TableSpec:
    name: str
    description: str
    columns: tuple[Column, ...]
    # Generated as "<table>-<line>" when the file has no such column.
    id_column: Optional[str] = None
    required: bool = False
    missing_note: str = ""


def _customer_id(description="Matches customer_id in customers.csv"):
    return Column("customer_id", required=True, description=description)


TABLES: dict[str, TableSpec] = {spec.name: spec for spec in (
    TableSpec(
        "customers", "One row per customer.", required=True, id_column="customer_id",
        columns=(
            Column("customer_id", required=True, description="Unique customer ID"),
            Column("name", required=True),
            Column("signup_date", "date", required=True),
            Column("is_churned", "flag", required=True, description="1/0, true/false, or yes/no"),
            Column("churned_date", "date", description="Required when is_churned is true"),
            Column("email", default=""),
            Column("company", default=""),
            Column("industry", default="Unknown"),
            Column("company_size", default="unknown"),
            Column("plan_tier", default="unknown"),
            Column("region", default="unknown"),
            Column("acquisition_channel", default="unknown"),
        ),
    ),
    TableSpec(
        "subscriptions", "Recurring plans. Without them, MRR shows as zero.",
        id_column="subscription_id",
        missing_note="No subscriptions.csv: MRR and payment signals will be zero.",
        columns=(
            Column("subscription_id"),
            _customer_id(),
            Column("mrr", "number", required=True, description="Monthly recurring revenue"),
            Column("plan_tier", default="unknown"),
            Column("start_date", "date", default=""),
            Column("renewal_date", "date", default=""),
            Column("payment_method", default="unknown"),
            Column("payment_failures_90d", "integer", default=0),
            Column("auto_renew", "flag", default=1),
        ),
    ),
    TableSpec(
        "orders", "Purchases and invoices.", id_column="order_id",
        missing_note="No orders.csv: revenue and purchase recency will be empty.",
        columns=(
            Column("order_id"),
            _customer_id(),
            Column("order_date", "date", required=True),
            Column("amount", "number", required=True),
            Column("product_category", default="other"),
            Column("status", default="completed", description="Only 'completed' orders count as revenue"),
        ),
    ),
    TableSpec(
        "behavior_events", "Product usage events.", id_column="event_id",
        missing_note="No behavior_events.csv: engagement and login signals will be empty.",
        columns=(
            Column("event_id"),
            _customer_id(),
            Column("timestamp", "timestamp", required=True),
            Column("event_type", required=True, description="e.g. login, feature_use, page_view"),
            Column("feature_name", description="For feature_use events"),
            Column("session_duration_sec", "integer", description="For login events"),
        ),
    ),
    TableSpec(
        "support_tickets", "Support requests.", id_column="ticket_id",
        missing_note="No support_tickets.csv: support load and ticket sentiment will be empty.",
        columns=(
            Column("ticket_id"),
            _customer_id(),
            Column("created_at", "timestamp", required=True),
            Column("text", required=True, description="The ticket body, scored for sentiment"),
            Column("resolved_at", "timestamp"),
            Column("category", default="other"),
            Column("priority", default="medium"),
            Column("subject", description="Defaults to the start of text"),
            Column("resolution_status", default="open"),
        ),
    ),
    TableSpec(
        "feedback", "Surveys, reviews, and other written feedback.", id_column="feedback_id",
        missing_note="No feedback.csv: survey sentiment and NPS will be empty.",
        columns=(
            Column("feedback_id"),
            _customer_id(),
            Column("submitted_at", "timestamp", required=True),
            Column("text", required=True),
            Column("channel", default="other", description="Use nps_survey for NPS responses"),
            Column("rating", "integer", description="0 to 10"),
        ),
    ),
)}

_FLAGS = {"1": 1, "0": 0, "true": 1, "false": 0, "yes": 1, "no": 0, "y": 1, "n": 0, "t": 1, "f": 0}


@dataclass
class Problem:
    table: str
    message: str
    rows: list[int] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"table": self.table, "message": self.message, "rows": self.rows}


class ImportRejected(Exception):
    def __init__(self, problems: list[Problem]):
        super().__init__(f"{len(problems)} problem(s) in the upload")
        self.problems = problems


def import_spec() -> list[dict]:
    """The accepted files and columns, for the upload form."""
    return [
        {
            "table": spec.name,
            "file": f"{spec.name}.csv",
            "required": spec.required,
            "description": spec.description,
            "columns": [
                {"name": c.name, "type": c.kind, "required": c.required, "description": c.description}
                for c in spec.columns
            ],
        }
        for spec in TABLES.values()
    ]


def _lines(mask: pd.Series) -> list[int]:
    """CSV line numbers (header is line 1) of the first offending rows."""
    return [int(index) + 2 for index in mask[mask].index[:_ROWS_SHOWN]]


def _read(table: str, data: bytes, problems: list[Problem]) -> Optional[pd.DataFrame]:
    try:
        frame = pd.read_csv(
            io.BytesIO(data), dtype=str, keep_default_na=False, encoding="utf-8-sig",
        )
    except (UnicodeDecodeError, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
        problems.append(Problem(table, f"could not be read as UTF-8 CSV ({type(exc).__name__})"))
        return None
    frame.columns = [str(column).strip() for column in frame.columns]
    return frame.apply(lambda column: column.str.strip())


def _convert(table: str, column: Column, values: pd.Series, problems: list[Problem]) -> pd.Series:
    """Rewrite one column into stored form, noting values that do not parse."""
    blank = values == ""
    if column.kind == "text":
        return values.where(~blank, column.default)

    if column.kind in ("date", "timestamp"):
        raw = values.where(~blank)
        # ISO 8601 parses in bulk; only the leftovers go through the slow
        # per-value parser (events files can run to millions of rows).
        parsed = pd.to_datetime(raw, errors="coerce", format="ISO8601", utc=True)
        retry = raw.notna() & parsed.isna()
        if retry.any():
            parsed[retry] = pd.to_datetime(raw[retry], errors="coerce", format="mixed", utc=True)
        bad = ~blank & parsed.isna()
        if bad.any():
            problems.append(Problem(table, f"{column.name} has values that are not dates", _lines(bad)))
        naive = parsed.dt.tz_convert(None)
        text = naive.dt.strftime("%Y-%m-%d" if column.kind == "date" else "%Y-%m-%dT%H:%M:%S")
        return text.where(~blank, column.default)

    if column.kind == "flag":
        mapped = values.str.lower().map(_FLAGS)
        bad = ~blank & mapped.isna()
        if bad.any():
            problems.append(Problem(table, f"{column.name} must be 1/0, true/false, or yes/no", _lines(bad)))
        return mapped.where(~blank, column.default).astype("Int64")

    numbers = pd.to_numeric(values.where(~blank), errors="coerce")
    bad = ~blank & numbers.isna()
    if column.kind == "integer":
        bad |= numbers.notna() & (numbers % 1 != 0)
    if bad.any():
        kind = "whole numbers" if column.kind == "integer" else "numbers"
        problems.append(Problem(table, f"{column.name} has values that are not {kind}", _lines(bad)))
    numbers = numbers.where(~bad).where(~blank, column.default)
    return numbers.astype("Int64") if column.kind == "integer" else numbers


def _normalize(spec: TableSpec, frame: pd.DataFrame, problems: list[Problem]) -> pd.DataFrame:
    out = pd.DataFrame(index=frame.index)
    for column in spec.columns:
        if column.name not in frame.columns:
            if column.required:
                problems.append(Problem(spec.name, f"missing required column {column.name}"))
            elif column.name == spec.id_column:
                out[column.name] = [f"{spec.name}-{index + 2}" for index in frame.index]
            else:
                out[column.name] = column.default
            continue
        values = frame[column.name]
        if column.required:
            empty = values == ""
            if empty.any():
                problems.append(Problem(spec.name, f"{column.name} is empty", _lines(empty)))
        out[column.name] = _convert(spec.name, column, values, problems)

    if spec.id_column in out.columns:
        duplicated = out[spec.id_column].duplicated(keep=False)
        if duplicated.any():
            problems.append(Problem(spec.name, f"{spec.id_column} values repeat", _lines(duplicated)))
    return out


def _check_customers(customers: pd.DataFrame, problems: list[Problem]) -> None:
    if len(customers) > MAX_CUSTOMERS:
        problems.append(Problem("customers", f"has {len(customers):,} rows; the limit is {MAX_CUSTOMERS:,}"))
    if not {"is_churned", "churned_date", "signup_date"} <= set(customers.columns):
        return
    churned = (customers["is_churned"] == 1).fillna(False).astype(bool)
    no_date = churned & customers["churned_date"].isna()
    if no_date.any():
        problems.append(Problem("customers", "churned customers need a churned_date", _lines(no_date)))
    dated = customers["churned_date"].notna() & customers["signup_date"].notna()
    early = churned & dated & (
        customers["churned_date"].fillna("") < customers["signup_date"].fillna("")
    )
    if early.any():
        problems.append(Problem("customers", "churned_date is before signup_date", _lines(early)))
    # The churn model learns from both outcomes.
    if churned.sum() < MIN_CHURNED or (~churned).sum() < MIN_ACTIVE:
        problems.append(Problem(
            "customers",
            f"needs at least {MIN_CHURNED} churned and {MIN_ACTIVE} active customers "
            f"for the churn model; found {int(churned.sum())} churned of {len(customers)}",
        ))
    # Only churned customers carry a churn date.
    customers.loc[~churned, "churned_date"] = None


def parse_upload(files: dict[str, bytes]) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Validate and normalize uploaded files; returns tables and notes.

    Raises ImportRejected with every problem found.
    """
    problems: list[Problem] = []
    for name in files:
        if name not in TABLES:
            problems.append(Problem(name, f"is not an accepted file; use one of {', '.join(TABLES)}"))
    if "customers" not in files:
        problems.append(Problem("customers", "customers.csv is required"))

    tables: dict[str, pd.DataFrame] = {}
    for name, spec in TABLES.items():
        if name in files:
            frame = _read(name, files[name], problems)
            if frame is not None:
                tables[name] = _normalize(spec, frame, problems)

    customers = tables.get("customers")
    if customers is not None:
        _check_customers(customers, problems)
        if "customer_id" in customers.columns:
            known = set(customers["customer_id"])
            for name, frame in tables.items():
                if name != "customers" and "customer_id" in frame.columns:
                    unknown = ~frame["customer_id"].isin(known)
                    if unknown.any():
                        problems.append(Problem(
                            name, f"{int(unknown.sum()):,} rows have an unknown customer_id", _lines(unknown),
                        ))

    if "support_tickets" in tables and {"subject", "text"} <= set(tables["support_tickets"].columns):
        tickets = tables["support_tickets"]
        tickets["subject"] = tickets["subject"].fillna(tickets["text"].str.slice(0, 60))

    if problems:
        raise ImportRejected(problems)
    notes = [spec.missing_note for name, spec in TABLES.items() if name not in tables and spec.missing_note]
    return tables, notes


def reference_date(tables: dict[str, pd.DataFrame]) -> str:
    """The day after the latest date anywhere in the upload: the data's end."""
    ends = [
        pd.to_datetime(tables[name][column.name], errors="coerce").max()
        for name, spec in TABLES.items() if name in tables
        for column in spec.columns if column.kind in ("date", "timestamp")
        if column.name in tables[name].columns
    ]
    latest = max(end for end in ends if pd.notna(end))
    return (latest.normalize() + pd.Timedelta(days=1)).date().isoformat()


def import_workspace(
    name: str, company_name: Optional[str], files: dict[str, bytes],
) -> tuple[Workspace, list[str]]:
    """Create an imported workspace holding the uploaded source tables.

    The caller starts the agent pipeline. The returned workspace carries its
    one-time access token.
    """
    tables, notes = parse_upload(files)
    customers = tables["customers"]
    industries = customers["industry"][customers["industry"] != "Unknown"]
    workspace = create_workspace(
        name=name,
        scenario=IMPORTED_SCENARIO,
        industry=industries.mode().iloc[0] if not industries.empty else "Unknown",
        customer_count=len(customers),
        company_name=company_name or name,
    )
    try:
        engine = get_workspace_engine(workspace.id)
        Base.metadata.create_all(engine)
        context = {
            "company_name": company_name or name,
            "scenario": IMPORTED_SCENARIO,
            "scenario_description": "",
            "industry": workspace.industry,
            "profile": IMPORTED_SCENARIO,
            "reference_date": reference_date(tables),
        }
        with engine.begin() as connection:
            for table, frame in tables.items():
                frame.to_sql(table, connection, if_exists="append", index=False)
            pd.DataFrame({"key": list(context), "value": list(context.values())}).to_sql(
                "workspace_context", connection, if_exists="append", index=False,
            )
        mark_imported_data(workspace.id)
    except Exception:
        delete_workspace(workspace.id)
        raise
    return workspace, notes
