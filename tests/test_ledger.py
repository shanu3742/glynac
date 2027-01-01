import os

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://ledger:ledger@localhost:5432/ledger",
)

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import engine
from app.main import app
from app.models import Base


@pytest.fixture(scope="module", autouse=True)
def postgres_schema():
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"PostgreSQL is not available: {exc}")
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield
    Base.metadata.drop_all(engine)


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def create_firm(client, name):
    return client.post("/firms", json={"name": name}).json()


def test_per_row_validation_and_duplicate_detection(client):
    firm = create_firm(client, "Validation Firm")
    headers = {"X-Firm-ID": firm["id"]}
    response = client.post(
        "/transactions",
        headers=headers,
        json={
            "rows": [
                {
                    "external_id": "dup-1",
                    "kind": "deposit",
                    "amount_cents": 1000,
                    "occurred_at": "2027-01-01T10:00:00Z",
                    "client_ref": "client-a",
                },
                {
                    "external_id": "bad-1",
                    "kind": "withdrawal",
                    "amount_cents": -5,
                    "occurred_at": "2027-01-01T10:00:00Z",
                    "client_ref": "client-a",
                },
                {
                    "external_id": "dup-1",
                    "kind": "fee",
                    "amount_cents": 100,
                    "occurred_at": "2027-01-01T10:00:00Z",
                    "client_ref": "client-a",
                },
            ]
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["accepted"]) == 1
    assert len(body["rejected"]) == 2
    assert body["rejected"][1]["error"] == "duplicate external_id"


def test_balance_and_tenant_isolation(client):
    firm_a = create_firm(client, "Firm A")
    firm_b = create_firm(client, "Firm B")
    headers_a = {"X-Firm-ID": firm_a["id"]}
    headers_b = {"X-Firm-ID": firm_b["id"]}

    client.post(
        "/transactions",
        headers=headers_a,
        json={
            "rows": [
                {
                    "external_id": "a-deposit",
                    "kind": "deposit",
                    "amount_cents": 1000,
                    "occurred_at": "2027-01-01T10:00:00Z",
                    "client_ref": "opaque-a",
                },
                {
                    "external_id": "a-withdrawal",
                    "kind": "withdrawal",
                    "amount_cents": 200,
                    "occurred_at": "2027-01-02T10:00:00Z",
                    "client_ref": "opaque-a",
                },
            ]
        },
    )

    balance = client.get(
        "/balances/opaque-a",
        headers=headers_a,
        params={"as_of": "2027-01-31"},
    )
    assert balance.status_code == 200
    assert balance.json()["balance_cents"] == 800

    isolated = client.get(
        "/balances/opaque-a",
        headers=headers_b,
        params={"as_of": "2027-01-31"},
    )
    assert isolated.status_code == 404
