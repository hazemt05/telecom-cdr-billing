"""
Automated Smoke Tests for CI/CD (GitHub Actions).

Verifies:
1. Health endpoint & Overview API respond cleanly.
2. End-to-end CDR pipeline (Generate -> Mediate -> Rate -> Invoice) deduplicates and quarantines bad rows.
3. Telecom Security RBAC:
   - BILLING_ANALYST receives masked phone numbers.
   - LAWFUL_INTERCEPT without X-Warrant-Id is rejected with 403.
   - LAWFUL_INTERCEPT with X-Warrant-Id receives unmasked numbers and logs an audit entry.
"""

import os
from pathlib import Path

from fastapi.testclient import TestClient

os.environ["DB_BACKEND"] = "sqlite"
os.environ["BILLING_ANALYST_API_KEY"] = "ci-test-analyst-key"
os.environ["LAWFUL_INTERCEPT_API_KEY"] = "ci-test-intercept-key"

from src.api.app import app
from src.db import init_db

init_db()
client = TestClient(app)


def test_health_and_overview() -> None:
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "healthy"

    ov = client.get("/api/overview")
    assert ov.status_code == 200
    assert "batches" in ov.json()


def test_pipeline_mediation_and_billing() -> None:
    res = client.post("/api/pipeline/run?records=200")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "OK"
    assert len(body["mediation"]) >= 1
    batch = body["mediation"][0]
    assert batch["duplicate_records"] > 0
    assert batch["malformed_records"] > 0
    assert batch["valid_records"] > 0
    assert body["billing"]["invoices_generated"] == 20


def test_telecom_security_rbac_and_audit() -> None:
    # 1. Billing Analyst gets masked MSISDNs
    res_analyst = client.get(
        "/api/cdr-history/+201000000001",
        headers={"X-API-Key": "ci-test-analyst-key"},
    )
    assert res_analyst.status_code == 200
    data = res_analyst.json()
    assert data["role"] == "BILLING_ANALYST"
    if data["records"]:
        assert "****" in data["records"][0]["caller_msisdn"]

    # 2. Lawful Intercept WITHOUT warrant is blocked (403)
    res_no_warrant = client.get(
        "/api/cdr-history/+201000000001",
        headers={"X-API-Key": "ci-test-intercept-key"},
    )
    assert res_no_warrant.status_code == 403

    # 3. Lawful Intercept WITH warrant succeeds & writes audit log
    res_warrant = client.get(
        "/api/cdr-history/+201000000001",
        headers={
            "X-API-Key": "ci-test-intercept-key",
            "X-Warrant-Id": "WRT-CI-2026-001",
        },
    )
    assert res_warrant.status_code == 200
    wdata = res_warrant.json()
    assert wdata["role"] == "LAWFUL_INTERCEPT"
    if wdata["records"]:
        assert wdata["records"][0]["caller_msisdn"] == "+201000000001"

    audit = client.get("/api/audit-logs").json()["logs"]
    assert any(log["warrant_id"] == "WRT-CI-2026-001" for log in audit)
