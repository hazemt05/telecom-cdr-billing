"""
CDR Batch Generator (Simulates Mobile Switching Centers sending raw CDRs every 5 minutes).

Generates realistic Voice, SMS, and 5G Data records with intentional:
- ~5% duplicate records (to test Mediation deduplication)
- ~2% malformed records (to test Mediation validation/quarantine)
- ~15% roaming records (to test Rating Engine roaming multipliers)
"""

import argparse
import csv
import random
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

MSC_NODES = ["MSC-CAIRO-01", "MSC-ALEX-02", "MSC-GIZA-03", "MSC-5G-CORE-04"]
ROAMING_COUNTRIES = ["ARE", "SAU", "GBR", "DEU", "USA", "FRA"]
SUBSCRIBER_MSISDNS = [f"+20100000{i:04d}" for i in range(1, 21)]
EXTERNAL_MSISDNS = [f"+20129999{i:04d}" for i in range(1, 51)]


def create_valid_cdr(base_time: datetime) -> dict:
    service_type = random.choices(["VOICE", "SMS", "DATA_5G"], weights=[0.35, 0.20, 0.45])[0]
    caller = random.choice(SUBSCRIBER_MSISDNS)
    is_roaming = random.random() < 0.15
    origin_country = random.choice(ROAMING_COUNTRIES) if is_roaming else "EGY"
    event_time = base_time - timedelta(seconds=random.randint(0, 300))

    if service_type == "VOICE":
        callee = random.choice(EXTERNAL_MSISDNS)
        duration_sec = random.randint(10, 900)
        data_mb = 0.0
    elif service_type == "SMS":
        callee = random.choice(EXTERNAL_MSISDNS)
        duration_sec = 0
        data_mb = 0.0
    else:  # DATA_5G
        callee = ""
        duration_sec = random.randint(30, 3600)
        data_mb = round(random.uniform(5.0, 450.0), 3)

    return {
        "cdr_id": f"CDR-{uuid.uuid4().hex[:16].upper()}",
        "msc_node": random.choice(MSC_NODES),
        "caller_msisdn": caller,
        "callee_msisdn": callee,
        "service_type": service_type,
        "event_timestamp": event_time.isoformat(),
        "duration_sec": duration_sec,
        "data_volume_mb": data_mb,
        "origin_country": origin_country,
    }


def create_malformed_cdr(base_time: datetime) -> dict:
    bad = create_valid_cdr(base_time)
    corruption = random.choice(["missing_caller", "negative_duration", "invalid_service"])
    if corruption == "missing_caller":
        bad["caller_msisdn"] = ""
    elif corruption == "negative_duration":
        bad["duration_sec"] = -42
    else:
        bad["service_type"] = "UNKNOWN_2G"
    return bad


def generate_batch(num_records: int, output_dir: Path, dupe_rate: float = 0.05, bad_rate: float = 0.02) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    batch_id = f"BATCH-{now.strftime('%Y%m%d-%H%M%S')}"
    out_file = output_dir / f"{batch_id}.csv"

    num_dupes = int(num_records * dupe_rate)
    num_bad = int(num_records * bad_rate)
    num_unique = max(1, num_records - num_dupes - num_bad)

    unique_records = [create_valid_cdr(now) for _ in range(num_unique)]
    duplicate_records = [dict(random.choice(unique_records)) for _ in range(num_dupes)]
    malformed_records = [create_malformed_cdr(now) for _ in range(num_bad)]

    all_records = unique_records + duplicate_records + malformed_records
    random.shuffle(all_records)

    fieldnames = [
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

    with out_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(all_records)

    roaming_count = sum(1 for r in unique_records if r["origin_country"] != "EGY")
    print(f"[OK] Generated CDR batch: {out_file}")
    print(f"     Total rows     : {len(all_records)}")
    print(f"     Unique valid   : {num_unique} (Roaming: {roaming_count})")
    print(f"     Injected dupes : {num_dupes}")
    print(f"     Malformed rows : {num_bad}")
    return out_file


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a 5-minute telecom CDR batch CSV.")
    parser.add_argument("--records", type=int, default=1000, help="Total CDR rows to generate (default: 1000)")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "data" / "raw_cdrs",
        help="Output directory for raw CDR CSV files",
    )
    args = parser.parse_args()
    generate_batch(args.records, args.out_dir)


if __name__ == "__main__":
    main()
