# AWS Architecture — Telecom CDR Mediation & Billing Engine

## 1. High-Level Architecture (Aligned with ECE4307 Rubric)

```mermaid
flowchart LR
    USER["Billing Analyst / Admin\n(Browser Client)"] -->|HTTPS| CF["Cloudflare Zero-Trust\n(WAF + DDoS + Bot Protection)"]
    CF -->|Filtered Traffic| API["Telecom Billing API & UI\n(EC2 - Public/App Subnet)"]
    DEV["GitHub Actions CI/CD\n(Push / PR -> Pytest -> Deploy)"] -->|SSH Deploy| API

    ADMIN["Telecom DBA / Security Admin"] -->|SSH Only| JUMP["Jump Server (Bastion Host)\n(EC2 - Public Subnet)"]
    JUMP -->|Private SSH / SQL| RATE["Rating & Billing Engine\n(EC2 - Private Subnet)"]
    JUMP -->|Controlled DB Access| RDS[("Amazon RDS PostgreSQL\nPrivate Subnet + KMS")]

    MSC["Mobile Switching Centers\n(5-Min CDR Batches)"] -->|Ingest| ING["Mediation Collector VM\n(EC2)"]
    ING -->|Raw CDRs| S3RAW[("Amazon S3\nraw-cdrs/")]
    S3RAW -->|Lifecycle Rule (30d)| GLACIER[("S3 Glacier\nLegal Archive")]
    ING -->|Clean Deduplicated CDRs| RATE
    RATE -->|High-IOPS Writes & Invoices| RDS
    API -->|Least-Privilege IAM / RBAC| RDS
    API -->|Metrics & Audit Logs| CW["Amazon CloudWatch\n(Logs, Metrics & Alarms)"]
```

## 2. AWS Service Mapping (Free-Tier Demo vs. Production Scale)

| Project Role | Free-Tier AWS Deployment (Our Demo) | Production Design (4B CDRs/day, 22M Subscribers) |
| :--- | :--- | :--- |
| **Edge Zero-Trust** | **Cloudflare Free** (WAF, DDoS, Bot/Agent Protection) | Cloudflare Enterprise / AWS Shield Advanced + WAF |
| **Controlled Access** | **Jump Server (Bastion EC2 `t3.micro`)** in Public Subnet | Bastion / AWS SSM Session Manager + Hardware MFA |
| **Mediation Ingestion** | EC2 (`t3.micro`) running 5-min collector + S3 | Auto-scaled `c6i` EC2 fleet behind NLB + S3 / Kinesis |
| **Rating & Billing Engine (IaaS)** | EC2 (`t3.micro`) in Private Subnet | Memory-optimized (`r6i`) & Bare-Metal (`r6i.metal`) + **EC2 Capacity Reservations** for month-end |
| **High-IOPS Datastore** | Amazon RDS PostgreSQL (`db.t3.micro`, `gp3` SSD) | RDS / Aurora PostgreSQL with **Provisioned IOPS NVMe (`io2`)** + monthly partitioning |
| **Long-Term Archive** | S3 Standard → **S3 Lifecycle Rule** → S3 Glacier | S3 Glacier Deep Archive (5–7 year telecom retention) |
| **CI/CD & Monitoring** | **GitHub Actions** (`pytest` + deploy) + **CloudWatch** | GitHub Actions + CloudWatch Alarms + AWS CloudTrail |

## 3. IAM Least-Privilege Team Roles (Part B — Step 1)
1. **Mediation Ingestion Group:** Can upload raw CDRs to `s3://<bucket>/raw-cdrs/*` only; **denied** RDS admin & IAM actions.
2. **Rating & Billing Group:** Can manage Billing EC2 instances & read mediated files; **denied** deleting S3 archive or modifying IAM.
3. **High-IOPS DBA Group:** Can access RDS & Jump Server; **denied** S3 archive deletion & Billing/Budget changes.
4. **Telecom Security Group:** Read-only CloudWatch/CloudTrail/IAM audit + WAF/Security Group review; **denied** modifying subscriber billing data.
