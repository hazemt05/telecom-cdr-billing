# National Telecom Operator — CDR Mediation & Billing Engine (AWS)

A cloud-native Call Detail Record (CDR) mediation, rating, billing, and lawful-intercept backend designed for AWS.

## Project Progress
- [x] **Day 1 (20%)**: Project foundation, AWS architecture doc, PostgreSQL schema & seed data, CDR batch generator.
- [x] **Day 1 Bonus Push (60%)**: Database layer (SQLite local + PostgreSQL RDS), Mediation Ingestion Engine (dedup + quarantine + S3 archive), Rating & Billing Engine (tariffs, roaming, 5G bundles, month-end invoices), Telecom Security API (RBAC masking + Lawful-Intercept warrant enforcement + Audit Logs) & Live Web Dashboard.
- [ ] **Thursday (85%)**: AWS deployment (VPC private/public subnets, S3 + Glacier lifecycle, RDS PostgreSQL, EC2).
- [ ] **Friday (100%)**: Live AWS verification, screenshots, and engineer Q&A prep.

## Folder Structure
```text
telecom-cdr-billing/
├── docs/
│   └── ARCHITECTURE.md          # AWS architecture diagram, service map & scaling plan
├── db/
│   ├── schema.sql               # PostgreSQL tables, indexes & constraints
│   └── seed.sql                 # Sample tariff plans & subscribers
├── src/
│   ├── generator/
│   │   └── generate_cdrs.py     # Simulates MSC 5-minute CDR batches (voice/SMS/5G + dupes/roaming)
│   ├── mediation/               # (Day 2) Validation, deduplication & S3 archival
│   ├── billing/                 # (Day 3) Tariff rating, bundle deduction & invoice generation
│   └── api/                     # (Day 3) FastAPI + RBAC masking & lawful-intercept audit logs
├── data/
│   └── raw_cdrs/                # Locally generated raw CDR batch CSVs
├── requirements.txt
└── .env.example
```

## Quickstart (Day 1)
Generate a sample 5-minute CDR batch (1,000 records with ~5% duplicates, ~2% malformed, ~15% roaming):
```powershell
python src/generator/generate_cdrs.py --records 1000
```
