"""
Rating & Billing Engine (Memory-Optimized / IaaS Compute Role).

Responsibilities:
1. Loads tariff plans & active subscribers into RAM (fast deterministic rating).
2. Reads clean mediated CSVs from data/mediated/.
3. Applies tariff plans, roaming multipliers, and monthly voice/SMS/5G bundle deductions.
4. Stores rated CDRs in PostgreSQL/SQLite and updates subscriber remaining bundles.
5. Generates month-end invoices per subscriber.
"""

import argparse
import csv
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.db import get_db, init_db


def rate_mediated_file(clean_file: Path) -> dict:
    init_db()
    batch_id = clean_file.stem.replace("_clean", "")

    with get_db() as db:
        # Load tariff plans & subscribers into memory (convert Postgres Decimal -> float)
        plans = {}
        for p in db.fetchall("SELECT * FROM tariff_plans"):
            p["monthly_fee"] = float(p["monthly_fee"])
            p["voice_rate_per_min"] = float(p["voice_rate_per_min"])
            p["sms_rate_per_msg"] = float(p["sms_rate_per_msg"])
            p["data_rate_per_mb"] = float(p["data_rate_per_mb"])
            p["roaming_multiplier"] = float(p["roaming_multiplier"])
            p["included_data_mb"] = float(p["included_data_mb"])
            plans[p["plan_id"]] = p

        subs = {}
        for s in db.fetchall("SELECT * FROM subscribers"):
            s["rem_voice_mins"] = int(s["rem_voice_mins"])
            s["rem_sms_count"] = int(s["rem_sms_count"])
            s["rem_data_mb"] = float(s["rem_data_mb"])
            subs[s["msisdn"]] = s

        rated_count = 0
        total_revenue = 0.0
        roaming_count = 0

        with clean_file.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                sub = subs.get(row["caller_msisdn"])
                if not sub:
                    continue

                plan = plans[sub["plan_id"]]
                service = row["service_type"]
                duration_sec = int(row["duration_sec"])
                data_mb = float(row["data_volume_mb"])
                origin = row["origin_country"]
                is_roaming = origin != sub["home_country"]
                if is_roaming:
                    roaming_count += 1

                bundle_deducted = 0.0
                charge = 0.0

                if service == "VOICE":
                    billable_mins = max(1, math.ceil(duration_sec / 60.0))
                    if is_roaming:
                        charge = billable_mins * plan["voice_rate_per_min"] * plan["roaming_multiplier"]
                    else:
                        covered = min(sub["rem_voice_mins"], billable_mins)
                        sub["rem_voice_mins"] -= covered
                        bundle_deducted = float(covered)
                        overage = billable_mins - covered
                        charge = overage * plan["voice_rate_per_min"]

                elif service == "SMS":
                    if is_roaming:
                        charge = plan["sms_rate_per_msg"] * plan["roaming_multiplier"]
                    else:
                        if sub["rem_sms_count"] > 0:
                            sub["rem_sms_count"] -= 1
                            bundle_deducted = 1.0
                            charge = 0.0
                        else:
                            charge = plan["sms_rate_per_msg"]

                elif service == "DATA_5G":
                    if is_roaming:
                        charge = data_mb * plan["data_rate_per_mb"] * plan["roaming_multiplier"]
                    else:
                        covered = min(sub["rem_data_mb"], data_mb)
                        sub["rem_data_mb"] = round(sub["rem_data_mb"] - covered, 3)
                        bundle_deducted = round(covered, 3)
                        overage = max(0.0, data_mb - covered)
                        charge = overage * plan["data_rate_per_mb"]

                charge = round(charge, 4)

                db.execute(
                    """
                    INSERT INTO rated_cdrs (
                        cdr_id, batch_id, subscriber_id, caller_msisdn, callee_msisdn,
                        service_type, event_timestamp, duration_sec, data_volume_mb,
                        origin_country, is_roaming, bundle_deducted, rated_amount
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (cdr_id) DO NOTHING
                    """,
                    (
                        row["cdr_id"],
                        batch_id,
                        sub["subscriber_id"],
                        row["caller_msisdn"],
                        row["callee_msisdn"] or None,
                        service,
                        row["event_timestamp"],
                        duration_sec,
                        data_mb,
                        origin,
                        bool(is_roaming),
                        bundle_deducted,
                        charge,
                    ),
                )
                rated_count += 1
                total_revenue += charge

        # Persist updated remaining bundles back to DB
        for sub in subs.values():
            db.execute(
                """
                UPDATE subscribers
                SET rem_voice_mins = %s, rem_sms_count = %s, rem_data_mb = %s
                WHERE subscriber_id = %s
                """,
                (sub["rem_voice_mins"], sub["rem_sms_count"], sub["rem_data_mb"], sub["subscriber_id"]),
            )

    # Mark clean file as processed
    processed_dir = BASE_DIR / "data" / "processed"
    processed_dir.mkdir(parents=True, exist_ok=True)
    clean_file.rename(processed_dir / clean_file.name)

    summary = {
        "batch_id": batch_id,
        "rated_records": rated_count,
        "roaming_records": roaming_count,
        "usage_revenue": round(total_revenue, 2),
    }
    print(f"[RATING OK] {batch_id} -> Rated {rated_count} CDRs (Roaming: {roaming_count}, Usage Revenue: ${total_revenue:.2f})")
    return summary


def generate_month_end_invoices(billing_month: str | None = None) -> list[dict]:
    init_db()
    if not billing_month:
        billing_month = datetime.now(timezone.utc).strftime("%Y-%m")

    with get_db() as db:
        rows = db.fetchall(
            """
            SELECT
                s.subscriber_id,
                s.msisdn,
                p.monthly_fee,
                COUNT(r.id) AS cdr_count,
                COALESCE(SUM(CASE WHEN r.service_type = 'VOICE' AND NOT r.is_roaming THEN r.rated_amount ELSE 0 END), 0) AS voice_charges,
                COALESCE(SUM(CASE WHEN r.service_type = 'SMS' AND NOT r.is_roaming THEN r.rated_amount ELSE 0 END), 0) AS sms_charges,
                COALESCE(SUM(CASE WHEN r.service_type = 'DATA_5G' AND NOT r.is_roaming THEN r.rated_amount ELSE 0 END), 0) AS data_charges,
                COALESCE(SUM(CASE WHEN r.is_roaming THEN r.rated_amount ELSE 0 END), 0) AS roaming_charges
            FROM subscribers s
            JOIN tariff_plans p ON s.plan_id = p.plan_id
            LEFT JOIN rated_cdrs r
                ON r.subscriber_id = s.subscriber_id
                AND substr(CAST(r.event_timestamp AS TEXT), 1, 7) = %s
            GROUP BY s.subscriber_id, s.msisdn, p.monthly_fee
            ORDER BY s.subscriber_id
            """,
            (billing_month,),
        )

        generated = []
        for r in rows:
            total = round(
                float(r["monthly_fee"])
                + float(r["voice_charges"])
                + float(r["sms_charges"])
                + float(r["data_charges"])
                + float(r["roaming_charges"]),
                2,
            )
            db.execute(
                """
                INSERT INTO invoices (
                    subscriber_id, billing_month, monthly_fee, voice_charges,
                    sms_charges, data_charges, roaming_charges, total_amount, cdr_count, status
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'GENERATED')
                ON CONFLICT (subscriber_id, billing_month) DO UPDATE SET
                    voice_charges = excluded.voice_charges,
                    sms_charges = excluded.sms_charges,
                    data_charges = excluded.data_charges,
                    roaming_charges = excluded.roaming_charges,
                    total_amount = excluded.total_amount,
                    cdr_count = excluded.cdr_count,
                    generated_at = CURRENT_TIMESTAMP
                """,
                (
                    r["subscriber_id"],
                    billing_month,
                    round(float(r["monthly_fee"]), 2),
                    round(float(r["voice_charges"]), 2),
                    round(float(r["sms_charges"]), 2),
                    round(float(r["data_charges"]), 2),
                    round(float(r["roaming_charges"]), 2),
                    total,
                    r["cdr_count"],
                ),
            )
            generated.append({"msisdn": r["msisdn"], "total_amount": total, "cdr_count": r["cdr_count"]})

    grand_total = sum(x["total_amount"] for x in generated)
    print(f"[BILLING OK] Generated {len(generated)} invoices for {billing_month} | Grand Total: ${grand_total:.2f}")
    return generated


def rate_all_pending(billing_month: str | None = None) -> dict:
    mediated_dir = BASE_DIR / "data" / "mediated"
    mediated_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(mediated_dir.glob("*_clean.csv"))
    batch_results = [rate_mediated_file(f) for f in files]
    invoices = generate_month_end_invoices(billing_month)
    return {"batches_rated": batch_results, "invoices_generated": len(invoices)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Rate mediated CDRs and generate month-end invoices.")
    parser.add_argument("--month", type=str, default=None, help="Billing month YYYY-MM (default: current month)")
    args = parser.parse_args()
    rate_all_pending(args.month)


if __name__ == "__main__":
    main()
