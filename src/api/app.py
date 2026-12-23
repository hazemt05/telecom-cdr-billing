"""
Telecom Security, Billing & Lawful-Intercept API (FastAPI).

Demonstrates:
- Role-Based Access Control (RBAC):
    * BILLING_ANALYST: sees masked phone numbers (+2010****0001) to comply with telecom secrecy laws.
    * LAWFUL_INTERCEPT: requires a valid X-Warrant-Id header; returns unmasked call/SMS/5G history
      and records an immutable entry in lawful_intercept_audit_logs.
- One-click pipeline trigger (Generate 5-min CDR batch -> Mediate -> Rate -> Invoice).
"""

import os
import sys
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.billing.rate_and_bill import rate_all_pending
from src.db import get_db, init_db
from src.generator.generate_cdrs import generate_batch
from src.mediation.mediate import mediate_all_pending

def get_analyst_key() -> str:
    return os.getenv("BILLING_ANALYST_API_KEY", "")


def get_intercept_key() -> str:
    return os.getenv("LAWFUL_INTERCEPT_API_KEY", "")

app = FastAPI(title="National Telecom Operator - CDR Mediation & Billing Engine")

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.on_event("startup")
def on_startup() -> None:
    init_db()


def mask_msisdn(msisdn: str | None) -> str | None:
    if not msisdn or len(msisdn) < 8:
        return msisdn
    return f"{msisdn[:5]}****{msisdn[-4:]}"


def resolve_role(api_key: str | None) -> str:
    intercept_key = get_intercept_key()
    analyst_key = get_analyst_key()
    if intercept_key and api_key == intercept_key:
        return "LAWFUL_INTERCEPT"
    if api_key is None or (analyst_key and api_key == analyst_key):
        return "BILLING_ANALYST"
    raise HTTPException(status_code=401, detail="Invalid API key")


@app.get("/health")
def health_check() -> dict:
    return {"status": "healthy", "service": "telecom-cdr-billing"}


@app.get("/")
def serve_dashboard() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/overview")
def get_overview() -> dict:
    with get_db() as db:
        batches = db.fetchone(
            """
            SELECT
                COUNT(*) AS batch_count,
                COALESCE(SUM(total_records), 0) AS total_raw,
                COALESCE(SUM(valid_records), 0) AS total_valid,
                COALESCE(SUM(duplicate_records), 0) AS total_dupes,
                COALESCE(SUM(malformed_records), 0) AS total_malformed
            FROM cdr_batches
            """
        )
        revenue = db.fetchone(
            "SELECT COALESCE(SUM(total_amount), 0) AS grand_total, COUNT(*) AS invoice_count FROM invoices"
        )
        rated = db.fetchone(
            """
            SELECT
                COUNT(*) AS rated_count,
                COALESCE(SUM(CASE WHEN is_roaming = 1 THEN 1 ELSE 0 END), 0) AS roaming_count
            FROM rated_cdrs
            """
        )
        recent_batches = db.fetchall(
            "SELECT * FROM cdr_batches ORDER BY ingested_at DESC LIMIT 8"
        )
    return {
        "batches": batches,
        "revenue": revenue,
        "rated": rated,
        "recent_batches": recent_batches,
    }


@app.post("/api/pipeline/run")
def run_full_pipeline(records: int = 1000) -> dict:
    raw_dir = BASE_DIR / "data" / "raw_cdrs"
    generate_batch(records, raw_dir)
    mediation_results = mediate_all_pending()
    billing_results = rate_all_pending()
    return {
        "status": "OK",
        "mediation": mediation_results,
        "billing": billing_results,
    }


@app.get("/api/invoices")
def list_invoices(x_api_key: str | None = Header(default=None)) -> dict:
    role = resolve_role(x_api_key)
    with get_db() as db:
        rows = db.fetchall(
            """
            SELECT
                i.invoice_id, i.billing_month, s.msisdn, s.full_name, p.plan_name,
                i.monthly_fee, i.voice_charges, i.sms_charges, i.data_charges,
                i.roaming_charges, i.total_amount, i.cdr_count, i.status
            FROM invoices i
            JOIN subscribers s ON i.subscriber_id = s.subscriber_id
            JOIN tariff_plans p ON s.plan_id = p.plan_id
            ORDER BY i.total_amount DESC
            """
        )
    if role != "LAWFUL_INTERCEPT":
        for r in rows:
            r["msisdn"] = mask_msisdn(r["msisdn"])
    return {"role": role, "invoices": rows}


@app.get("/api/cdr-history/{msisdn}")
def get_cdr_history(
    msisdn: str,
    request: Request,
    x_api_key: str | None = Header(default=None),
    x_warrant_id: str | None = Header(default=None),
) -> dict:
    role = resolve_role(x_api_key)

    if role == "LAWFUL_INTERCEPT" and not x_warrant_id:
        raise HTTPException(
            status_code=403,
            detail="Telecom Security Policy: LAWFUL_INTERCEPT role requires an X-Warrant-Id header.",
        )

    with get_db() as db:
        rows = db.fetchall(
            """
            SELECT cdr_id, service_type, caller_msisdn, callee_msisdn, event_timestamp,
                   duration_sec, data_volume_mb, origin_country, is_roaming,
                   bundle_deducted, rated_amount
            FROM rated_cdrs
            WHERE caller_msisdn = %s
            ORDER BY event_timestamp DESC
            LIMIT 25
            """,
            (msisdn,),
        )

        # Always write an audit entry for subscriber CDR history access
        db.execute(
            """
            INSERT INTO lawful_intercept_audit_logs (
                actor_role, target_msisdn, warrant_id, action, client_ip, records_returned
            ) VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                role,
                msisdn if role == "LAWFUL_INTERCEPT" else mask_msisdn(msisdn),
                x_warrant_id,
                "VIEW_UNMASKED_CDR_HISTORY" if role == "LAWFUL_INTERCEPT" else "VIEW_MASKED_CDR_HISTORY",
                request.client.host if request.client else "unknown",
                len(rows),
            ),
        )

    if role != "LAWFUL_INTERCEPT":
        for r in rows:
            r["caller_msisdn"] = mask_msisdn(r["caller_msisdn"])
            r["callee_msisdn"] = mask_msisdn(r["callee_msisdn"])

    return {
        "role": role,
        "warrant_id": x_warrant_id,
        "records": rows,
    }


@app.get("/api/audit-logs")
def get_audit_logs() -> dict:
    with get_db() as db:
        logs = db.fetchall(
            "SELECT * FROM lawful_intercept_audit_logs ORDER BY accessed_at DESC LIMIT 20"
        )
    return {"logs": logs}
