"""CSV workspace import: validation, storage, and the pipeline on uploaded data."""

import asyncio
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import create_engine, text

from app.config import settings
from app.db.database import Base
from tests.conftest import ADMIN_HEADERS

SOURCE_TABLES = (
    "customers", "subscriptions", "orders", "behavior_events", "support_tickets", "feedback",
)
DATE_COLUMNS = {
    "customers": ["signup_date", "churned_date"],
    "subscriptions": ["start_date", "renewal_date"],
    "orders": ["order_date"],
}
TIMESTAMP_COLUMNS = {
    "behavior_events": ["timestamp"],
    "support_tickets": ["created_at", "resolved_at"],
    "feedback": ["submitted_at"],
}
SHIFT_DAYS = 400


@pytest.fixture(scope="module")
def generated_tables(tmp_path_factory):
    """Source tables of a generated workspace, moved 400 days earlier so the
    data ends well before the synthetic window does."""
    from app.services.data_generation.dataset import generate_dataset

    engine = create_engine(f"sqlite:///{tmp_path_factory.mktemp('source') / 'source.db'}")
    Base.metadata.create_all(engine)
    generate_dataset(engine, customer_count=250, churn_rate=0.2, seed=3)
    with engine.connect() as connection:
        tables = {name: pd.read_sql(text(f"SELECT * FROM {name}"), connection) for name in SOURCE_TABLES}
    engine.dispose()

    for name, frame in tables.items():
        for column in DATE_COLUMNS.get(name, []):
            frame[column] = (
                pd.to_datetime(frame[column]) - pd.Timedelta(days=SHIFT_DAYS)
            ).dt.strftime("%Y-%m-%d")
        for column in TIMESTAMP_COLUMNS.get(name, []):
            frame[column] = (
                pd.to_datetime(frame[column]) - pd.Timedelta(days=SHIFT_DAYS)
            ).dt.strftime("%Y-%m-%dT%H:%M:%S")
    return tables


def _files(tables: dict[str, pd.DataFrame]) -> dict:
    return {
        name: (f"{name}.csv", frame.to_csv(index=False).encode(), "text/csv")
        for name, frame in tables.items()
    }


async def _settle(client, workspace_id: str, headers: dict, seconds: float = 120) -> dict:
    deadline = asyncio.get_running_loop().time() + seconds
    while True:
        detail = (await client.get(f"/api/workspaces/{workspace_id}", headers=headers)).json()
        if detail["status"] != "generating" or asyncio.get_running_loop().time() > deadline:
            return detail
        await asyncio.sleep(0.2)


def _workspace_scalar(workspace_id: str, sql: str):
    from app.db.workspace_db import get_workspace_engine

    with get_workspace_engine(workspace_id).connect() as connection:
        return connection.execute(text(sql)).scalar()


@pytest.mark.asyncio
async def test_import_builds_a_workspace_from_uploaded_csvs(client, generated_tables):
    response = await client.post(
        "/api/workspaces/import", headers=ADMIN_HEADERS,
        data={"name": "Imported Co", "company_name": "Imported Company"},
        files=_files(generated_tables),
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["scenario"] == "imported"
    assert body["customer_count"] == 250
    assert body["company_name"] == "Imported Company"

    detail = await _settle(client, body["id"], ADMIN_HEADERS)
    assert detail["status"] == "ready", detail

    headers = {"X-Workspace-ID": body["id"], "X-Workspace-Token": body["access_token"]}
    assert (await client.get("/api/overview/kpis", headers=headers)).status_code == 200
    assert _workspace_scalar(body["id"], "SELECT COUNT(*) FROM customers") == 250
    latest = max(
        pd.to_datetime(generated_tables[name][column]).max()
        for name, columns in {**DATE_COLUMNS, **TIMESTAMP_COLUMNS}.items()
        for column in columns
    )
    expected_end = (latest.normalize() + pd.Timedelta(days=1)).date().isoformat()
    assert _workspace_scalar(
        body["id"], "SELECT value FROM workspace_context WHERE key = 'reference_date'",
    ) == expected_end
    # Measured at the data's own end; at the synthetic window's end, every
    # 30-day login count would be zero.
    assert _workspace_scalar(body["id"], "SELECT SUM(login_frequency_30d) FROM customer_features") > 0
    assert _workspace_scalar(body["id"], "SELECT COUNT(*) FROM churn_predictions") == _workspace_scalar(
        body["id"], "SELECT COUNT(*) FROM customers WHERE is_churned = 0",
    )

    # Regenerating reruns the agents on the imported data instead of deleting it.
    assert (await client.post(f"/api/workspaces/{body['id']}/generate", headers=ADMIN_HEADERS)).status_code == 202
    assert (await _settle(client, body["id"], ADMIN_HEADERS))["status"] == "ready"
    assert _workspace_scalar(body["id"], "SELECT COUNT(*) FROM customers") == 250


@pytest.mark.asyncio
async def test_import_with_only_customers_and_orders_still_completes(client, generated_tables):
    response = await client.post(
        "/api/workspaces/import", headers=ADMIN_HEADERS, data={"name": "Sparse Co"},
        files=_files({name: generated_tables[name] for name in ("customers", "orders")}),
    )
    assert response.status_code == 201, response.text
    assert "behavior_events" in " ".join(response.json()["notes"])

    detail = await _settle(client, response.json()["id"], ADMIN_HEADERS)

    assert detail["status"] == "ready", detail


@pytest.mark.asyncio
async def test_import_reports_every_problem_and_creates_nothing(client, generated_tables):
    customers = generated_tables["customers"].drop(columns=["signup_date"])
    orders = generated_tables["orders"].astype(object)
    orders.loc[0, "customer_id"] = "nobody"
    orders.loc[1, "amount"] = "lots"

    response = await client.post(
        "/api/workspaces/import", headers=ADMIN_HEADERS, data={"name": "Broken Co"},
        files=_files({"customers": customers, "orders": orders}),
    )

    assert response.status_code == 422
    problems = response.json()["detail"]
    messages = " | ".join(f"{p['table']}: {p['message']}" for p in problems)
    assert "customers: missing required column signup_date" in messages
    assert "orders" in messages and "unknown customer_id" in messages
    assert "amount" in messages
    assert (await client.get("/api/workspaces", headers=ADMIN_HEADERS)).json()["total"] == 0


@pytest.mark.asyncio
async def test_import_needs_churned_and_active_customers_to_learn_from(client, generated_tables):
    customers = generated_tables["customers"].copy()
    customers["is_churned"] = 0
    customers["churned_date"] = ""

    response = await client.post(
        "/api/workspaces/import", headers=ADMIN_HEADERS, data={"name": "No Churn Co"},
        files=_files({"customers": customers}),
    )

    assert response.status_code == 422
    assert "at least 2 churned" in response.text


@pytest.mark.asyncio
async def test_import_requires_owner_access(client, generated_tables):
    response = await client.post(
        "/api/workspaces/import", data={"name": "Sneaky"},
        files=_files({"customers": generated_tables["customers"]}),
    )

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_import_refuses_an_oversized_upload(client, generated_tables, monkeypatch):
    monkeypatch.setattr(settings, "max_import_megabytes", 0.001)

    response = await client.post(
        "/api/workspaces/import", headers=ADMIN_HEADERS, data={"name": "Huge Co"},
        files=_files({"customers": generated_tables["customers"]}),
    )

    assert response.status_code == 413


def test_storage_pruning_never_deletes_imported_data(test_data_dir, monkeypatch):
    """A generated workspace can be rebuilt from its seed; uploaded data cannot."""
    import app.services.workspace_manager as workspace_manager
    from app.services.workspace_manager import create_workspace, mark_imported_data

    imported = create_workspace("Uploaded", "imported", customer_count=10)
    generated = create_workspace("Generated", "velocity_saas")
    for workspace in (imported, generated):
        (test_data_dir / "workspaces" / f"{workspace.id}.db").write_bytes(b"x")
    mark_imported_data(imported.id)
    monkeypatch.setattr(workspace_manager, "disk_usage", lambda _path: SimpleNamespace(free=0))

    deleted = workspace_manager.prune_workspace_data_for_free_space(min_free_bytes=1)

    assert generated.id in deleted
    assert imported.id not in deleted
    assert (test_data_dir / "workspaces" / f"{imported.id}.db").exists()
