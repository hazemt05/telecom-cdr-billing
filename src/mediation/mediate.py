"""
Mediation Ingestion Engine (5-minute MSC collector role).

Responsibilities:
1. Reads raw CDR CSV files from data/raw_cdrs/.
2. Validates every CDR row (schema, service type, non-negative metrics, timestamp).
3. Quarantines malformed records into data/quarantine/.
4. Deduplicates CDRs both within the file and against already-rated CDRs in DB.
5. Writes clean mediated CSVs to data/mediated/ for the Rating & Billing Engine.
6. Archives raw files to AWS S3 (if S3_BUCKET_NAME is enabled) or local data/archive/.
"""

import argparse
import csv
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.db import get_db, init_db

VALID_SERVICES = {"VOICE", "SMS", "DATA_5G"}
FIELDNAMES = [
    "cdr_id",
    "msc_node",
    "caller_msisdn",
    "callee_msisdn",
    "service_type",
    "event_timestamp",
    "duration_sec",
    "data_volume_mb",
    "origin_country",
]


def validate_row(row: dict) -> tuple[bool, str]:
    if not row.get("cdr_id"):
        return False, "missing_cdr_id"
    if not row.get("caller_msisdn") or not row["caller_msisdn"].startswith("+"):
        return False, "invalid_caller_msisdn"
    if row.get("service_type") not in VALID_SERVICES:
        return False, f"invalid_service_type:{row.get('service_type')}"
    try:
        duration = int(row.get("duration_sec", 0))
        data_mb = float(row.get("data_volume_mb", 0.0))
        if duration < 0 or data_mb < 0:
            return False, "negative_usage_metric"
    except ValueError:
        return False, "non_numeric_metric"
    try:
        datetime.fromisoformat(row["event_timestamp"])
    except Exception:
        return False, "invalid_timestamp"
    return True, ""


def archive_raw_file(raw_file: Path, batch_id: str) -> str:
    """Upload raw CDR CSV to S3 if configured, else move to local archive folder."""
    bucket = os.getenv("S3_BUCKET_NAME", "").strip()
    use_s3 = os.getenv("ENABLE_S3_UPLOAD", "false").lower() == "true"

    if use_s3 and bucket:
        import boto3

        s3 = boto3.client("s3", region_name=os.getenv("AWS_REGION", "eu-central-1"))
        key = f"raw-cdrs/{raw_file.name}"
        s3.upload_file(str(raw_file), bucket, key)
        raw_file.unlink(missing_ok=True)
        return f"s3://{bucket}/{key}"

    archive_dir = BASE_DIR / "data" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    dest = archive_dir / raw_file.name
    shutil.move(str(raw_file), str(dest))
    return f"local://{dest.as_posix()}"


def mediate_file(raw_file: Path) -> dict:
    init_db()
    batch_id = raw_file.stem
    mediated_dir = BASE_DIR / "data" / "mediated"
    quarantine_dir = BASE_DIR / "data" / "quarantine"
    mediated_dir.mkdir(parents=True, exist_ok=True)
    quarantine_dir.mkdir(parents=True, exist_ok=True)

    with get_db() as db:
        existing_rows = db.fetchall("SELECT cdr_id FROM rated_cdrs")
        known_cdr_ids = {r["cdr_id"] for r in existing_rows}

    seen_in_batch: set[str] = set()
    clean_rows: list[dict] = []
    malformed_rows: list[dict] = []
    duplicate_count = 0
    total_count = 0
    msc_node = "MSC-MIXED"

    with raw_file.open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            total_count += 1
            if total_count == 1 and row.get("msc_node"):
                msc_node = row["msc_node"]

            ok, reason = validate_row(row)
            if not ok:
                bad = dict(row)
                bad["error_reason"] = reason
                malformed_rows.append(bad)
                continue

            cid = row["cdr_id"]
            if cid in seen_in_batch or cid in known_cdr_ids:
                duplicate_count += 1
                continue

            seen_in_batch.add(cid)
            clean_rows.append(row)

    clean_file = mediated_dir / f"{batch_id}_clean.csv"
    with clean_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(clean_rows)

    quarantine_file = None
    if malformed_rows:
        quarantine_file = quarantine_dir / f"{batch_id}_malformed.csv"
        with quarantine_file.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDNAMES + ["error_reason"])
            writer.writeheader()
            writer.writerows(malformed_rows)

    archive_uri = archive_raw_file(raw_file, batch_id)

    with get_db() as db:
        db.execute(
            """
            INSERT INTO cdr_batches (
                batch_id, msc_node, source_file, s3_archive_uri,
                total_records, valid_records, duplicate_records, malformed_records
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (batch_id) DO NOTHING
            """,
            (
                batch_id,
                msc_node,
                raw_file.name,
                archive_uri,
                total_count,
                len(clean_rows),
                duplicate_count,
                len(malformed_rows),
            ),
        )

    summary = {
        "batch_id": batch_id,
        "total_records": total_count,
        "valid_records": len(clean_rows),
        "duplicate_records": duplicate_count,
        "malformed_records": len(malformed_rows),
        "clean_file": str(clean_file),
        "quarantine_file": str(quarantine_file) if quarantine_file else None,
        "archive_uri": archive_uri,
    }
    print(f"[MEDIATION OK] {batch_id}")
    print(f"  Total={total_count} | Valid={len(clean_rows)} | Dupes={duplicate_count} | Malformed={len(malformed_rows)}")
    print(f"  Archived to: {archive_uri}")
    return summary


def mediate_all_pending() -> list[dict]:
    raw_dir = BASE_DIR / "data" / "raw_cdrs"
    raw_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(raw_dir.glob("*.csv"))
    if not files:
        print("[MEDIATION] No pending raw CDR files found.")
        return []
    return [mediate_file(f) for f in files]


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Mediation Engine on raw CDR batches.")
    parser.add_argument("--file", type=Path, help="Optional specific raw CDR CSV file to mediate")
    args = parser.parse_args()
    if args.file:
        mediate_file(args.file)
    else:
        mediate_all_pending()


if __name__ == "__main__":
    main()
