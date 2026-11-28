<div align="center">

# LedgerGuard

<p><strong>A multi-database financial ledger and operator console demonstrating immutable double-entry bookkeeping, TCC-style reserve/confirm/cancel transfer coordination, and on-demand cross-ledger reconciliation.</strong></p>

<p><em>Built with Python 3.12, FastAPI, PostgreSQL 17, and Next.js 15.</em></p>

<p>
  <a href="https://github.com/simply-mihir/LedgerGuard/actions/workflows/ci.yml"><img src="https://github.com/simply-mihir/LedgerGuard/actions/workflows/ci.yml/badge.svg?branch=main" alt="LedgerGuard CI"></a>
</p>
<p>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green.svg" alt="License: MIT"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white" alt="Python 3.12+"></a>
  <a href="https://fastapi.tiangolo.com/"><img src="https://img.shields.io/badge/FastAPI-0.134+-009688?logo=fastapi&logoColor=white" alt="FastAPI"></a>
  <a href="https://www.postgresql.org/"><img src="https://img.shields.io/badge/PostgreSQL-17-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL 17"></a>
  <a href="https://nextjs.org/"><img src="https://img.shields.io/badge/Next.js-15.5-000000?logo=next.js&logoColor=white" alt="Next.js 15.5"></a>
  <a href="https://docs.docker.com/compose/"><img src="https://img.shields.io/badge/Docker-Compose_v2-2496ED?logo=docker&logoColor=white" alt="Docker Compose"></a>
</p>

</div>

---

## Table of Contents

- [Project Overview](#project-overview)
- [Key Features](#key-features)
- [System Architecture](#system-architecture)
- [Transfer Protocol](#transfer-protocol)
- [Accounting & Recovery Invariants](#accounting--recovery-invariants)
- [Failure Recovery Scenario](#failure-recovery-scenario)
- [Operator Console](#operator-console)
- [Technology Stack](#technology-stack)
- [Quick Start](#quick-start)
- [Verification & Test Suite](#verification--test-suite)
- [Benchmark Baseline](#benchmark-baseline)
- [Project Structure](#project-structure)
- [Security & Scope Disclosures](#security--scope-disclosures)
- [Environment Configuration](#environment-configuration)
- [Documentation & Decision Records](#documentation--decision-records)
- [License](#license)

---

## Project Overview

**LedgerGuard** is an educational and portfolio reference implementation of a multi-database financial ledger and operator console. It demonstrates how distributed systems principles and database constraints combine to enforce accounting integrity across autonomous storage boundaries.

The core architecture coordinates balance movements across three isolated PostgreSQL 17 database instances: a **Coordinator** managing account routing and durable decision logs, and two independent **Participant Ledgers** maintaining localized double-entry accounting kernels. Distributed transfers use an application-level **Try-Confirm-Cancel (TCC)** workflow with durable forward recovery rather than classical distributed transaction managers (XA 2PC). Each participant operation executes and commits as an independent, locally atomic PostgreSQL transaction, preventing distributed lock stalls across network calls while ensuring that once a transfer decision is logged, the system recovers forward to settlement with zero duplicate financial effect.

<p align="center">
  <img src="docs/assets/ledgerguard-landing.png" alt="LedgerGuard editorial landing page showcasing 3-database TCC architecture narrative" width="900">
  <br>
  <em><a href="docs/assets/ledgerguard-landing-full.png">View full high-resolution scroll narrative capture (1440×10337)</a></em>
</p>

<p align="center">
  <img src="docs/assets/ledgerguard-overview.png" alt="LedgerGuard authenticated operator console overview showing three independently reachable PostgreSQL instances and clearing conservation invariant" width="900">
</p>

---

## Key Features

### Core Capabilities

| Capability | Implementation & Mechanism | Verified Guarantee |
| :--- | :--- | :--- |
| **Immutable Double-Entry** | Mutation and truncate triggers on `journal_headers` and `journal_lines` reject `UPDATE`, `DELETE`, and `TRUNCATE`. | Posted records cannot be mutated or purged; corrections require explicit compensating entries. |
| **Balanced Postings** | Trigger `trg_verify_journal_balanced` checks that each journal has $\ge 2$ lines and total debits equal total credits per currency. | Total debits equal total credits enforced at transaction commit time. |
| **Integer Minor Units** | Domain model `AmountPaise` represents currency in integer paise within $[1, 100\,000\,000\,000]$. | Eliminates floating-point rounding errors; float/boolean inputs are strictly rejected. |
| **Concurrency Control** | Row-level locking ordered by `account_id ASC` (`SELECT ... FOR UPDATE`) in PL/pgSQL procedures. | Deterministic account ordering avoids lock-order deadlocks for multi-account postings and prevents concurrent overspending in the tested scenarios. |
| **Idempotent APIs** | Request hashing with canonical SHA-256 fingerprints stored in `idempotency_keys` table. | Identical requests return cached responses; modified payloads return `409 Conflict`. |
| **TCC Transfer Coordination** | Reserve/confirm/cancel workflow: Phase 1 reserves funds (hold) and registers intent; Phase 2 settles. | Decentralized coordination without distributed database locks; zero premature refunds after commit. |
| **On-Demand Reconciliation** | Multi-database audit engine checking inter-ledger clearing conservation ($\sum \text{Clearing} = 0$). | Identifies ledger discrepancies and orphaned holds; detects partial cluster reachability. |

### Engineering Depth

| Mechanism | Description | System Location |
| :--- | :--- | :--- |
| **Transactional Outbox** | Events written in the same transaction as state changes; polled via `SELECT ... FOR UPDATE SKIP LOCKED`. | [`src/ledgerguard/worker/outbox.py`](src/ledgerguard/worker/outbox.py) |
| **Command Inbox** | Participants deduplicate incoming commands by unique command ID before execution. | [`migrations/ledger/005_intents_holds_inbox_outbox.sql`](migrations/ledger/005_intents_holds_inbox_outbox.sql) |
| **Cancellation Tombstones** | Out-of-order `CANCEL` writes a durable tombstone, causing late `PREPARE` messages to safely reject. | [`docs/adr/0003-tombstone-semantics-and-unresolved-obligations.md`](docs/adr/0003-tombstone-semantics-and-unresolved-obligations.md) |
| **Unresolved Obligation Guards** | Account closure (`CLOSED`) is blocked by triggers if active holds or prepared intents exist. | [`migrations/ledger/006_closure_unresolved_obligations.sql`](migrations/ledger/006_closure_unresolved_obligations.sql) |
| **PostgreSQL Role Separation** | Migration owner (`ledgerguard_admin`) vs application runtime (`ledgerguard_app`). | Migration ownership is separated from runtime access. Direct journal and balance mutations are restricted, while posting occurs through controlled stored functions and workflow tables permit the scoped DML required by participant handlers. |
| **Property-Based Testing** | Hypothesis stateful testing verifying that parallel transfers match an in-memory reference model. | [`tests/test_reference_model.py`](tests/test_reference_model.py) |

---

## System Architecture

The following diagram illustrates the request and transfer path across runtime services and database boundaries:

```mermaid
flowchart LR
    UI["Operator Console"] --> API["FastAPI Operator API"]
    API --> TC["TCC Coordinator"]

    TC --> CDB[("Coordinator DB")]
    TC --> L1[("Ledger 1")]
    TC --> L2[("Ledger 2")]
```

- **Coordinator DB** stores routing, idempotency, workflow state, and durable decisions.
- **Ledger 1** and **Ledger 2** independently enforce their accounting journals, holds, and transfer obligations.

### Recovery and Reconciliation

```mermaid
flowchart LR
    Worker["Recovery Worker"]
    Audit["Reconciliation Engine"]

    CDB[("Coordinator DB")]
    L1[("Ledger 1")]
    L2[("Ledger 2")]

    Worker --> CDB
    Worker --> L1
    Worker --> L2

    Audit -.-> CDB
    Audit -.-> L1
    Audit -.-> L2
```

- Solid connections represent durable recovery work.
- Dotted connections represent read-only reconciliation probes.
- All three databases remain isolated PostgreSQL 17 instances bound to loopback:
  - **Coordinator DB:** `127.0.0.1:5442`
  - **Ledger 1:** `127.0.0.1:5443`
  - **Ledger 2:** `127.0.0.1:5444`

### Why Independent Databases and Durable Messaging Matter

In distributed financial architectures, individual ledgers often represent distinct legal entities, clearinghouses, or microservice failure domains. Holding distributed locks or prepared-transaction resources across independent networks introduces severe operational coupling: coordinator downtime or network latency while prepared transactions remain open retains database locks and blocks concurrent operations across the cluster.

LedgerGuard avoids database-native distributed transaction locks. Participant operations still use short local PostgreSQL row locks for concurrency control. Balance reservations and journal postings commit in local database transactions. Inter-ledger consistency is maintained via durable decision logging at the coordinator and transactional outbox/inbox worker recovery.

---

## Transfer Protocol

Cross-ledger transfers execute using an application-level **Try-Confirm-Cancel (TCC)** protocol with source-first settlement and forward recovery:

```mermaid
sequenceDiagram
    autonumber
    actor Client as API Client
    participant Coord as Coordinator
    participant L1 as Source Ledger
    participant L2 as Destination Ledger

    Client->>Coord: Submit transfer with idempotency key
    Note over Coord,L2: Phase 1 — Try / Reserve
    Coord->>L1: Reserve source funds (source_prepare)
    L1-->>Coord: Hold reserved
    Coord->>L2: Register destination obligation (destination_prepare)
    L2-->>Coord: Obligation prepared

    Note over Coord: Persist durable COMMIT decision

    Note over Coord,L2: Phase 2 — Confirm / Settle
    Coord->>L1: Confirm source settlement (source_confirm)
    L1-->>Coord: Source settled
    Coord->>L2: Confirm destination settlement (destination_confirm)
    L2-->>Coord: Destination settled
    Coord-->>Client: Transfer settled
```

### Protocol Guarantees & Distinction from Database XA 2PC

- **Application-Level TCC vs. XA 2PC:** Classical database XA 2PC keeps database transactions open between Phase 1 (`PREPARE TRANSACTION`) and Phase 2 (`COMMIT PREPARED`), retaining database locks and engine-level transaction resources across network round-trips until resolved. In LedgerGuard, all participant operations (`source_prepare`, `destination_prepare`, `source_confirm`, `destination_confirm`) execute as separate, short, locally committed PostgreSQL transactions.
- **Durable Decision Invariant:** The coordinator serializes decision creation by locking the transfer row, returns the existing decision on idempotent re-entry, rejects conflicting decisions, and treats a durable COMMIT decision as irreversible during forward recovery. Even if the coordinator crashes immediately afterward, the transfer is never rolled back or refunded to the source.
- **Autonomous Forward Recovery:** Background workers inspect unconfirmed transfers in `COMMITTING` state and re-deliver Phase 2 confirmations until both ledgers reach settlement.
- **Tombstone Semantics:** If a cancellation arrives at a participant before the corresponding prepare (due to network reordering), a durable `CANCELLED` tombstone is written. Any subsequent delayed prepare is rejected immediately with zero funds reserved.

---

## Accounting & Recovery Invariants

Every financial operation in LedgerGuard is constrained by invariants enforced at the database and application levels:

| Invariant | Enforcement | Verified By |
| :--- | :--- | :--- |
| **Balanced Journal**<br>$\text{Debits} = \text{Credits}$ | Commit-time PostgreSQL trigger validates balanced lines (total debits equal total credits per currency). | [`tests/test_accounting_kernel.py`](tests/test_accounting_kernel.py) |
| **Journal Immutability**<br>$\Delta \text{posted records} = \varnothing$ | Mutation and truncate triggers reject `UPDATE`, `DELETE`, and `TRUNCATE` operations. | [`tests/test_accounting_kernel.py`](tests/test_accounting_kernel.py) |
| **Integer Minor Units**<br>$\text{amount} \in [1, 10^{11}] \subset \mathbb{Z}^+$ | Domain validation in `AmountPaise`; database checks enforce `BIGINT > 0`. | [`tests/test_accounting_kernel.py`](tests/test_accounting_kernel.py) |
| **No Double-Spending**<br>$\text{available} \ge 0$ | Sorted row locks (`account_id ASC`) inside PL/pgSQL procedures. | [`tests/test_local_transfers.py`](tests/test_local_transfers.py) |
| **Idempotent Replay** | Unique constraint on `(idempotency_key, scope)` with SHA-256 payload hash verification. | [`tests/test_local_transfers.py`](tests/test_local_transfers.py) |
| **Forward Recovery** | Autonomous orchestrator queries unconfirmed decisions and executes settlement. | [`tests/test_distributed_failures.py`](tests/test_distributed_failures.py) |
| **Compensating Reversals** | Reversals post a new balanced journal with a backlink reference. | [`tests/test_local_transfers.py`](tests/test_local_transfers.py) |
| **Clearing Conservation**<br>$\sum \text{Clearing} = 0$ | Cross-ledger audit verifies zero-sum clearing balances across ledgers. | [`tests/test_audit_reconciliation.py`](tests/test_audit_reconciliation.py) |

---

## Failure Recovery Scenario

LedgerGuard includes a deterministic failure demonstration script illustrating crash resilience and forward recovery:

```bash
./scripts/demo_signature_recovery.sh
```

### Demonstration Sequence: Interrupted TCC Recovery

1. **Provisioning:** Creates source account Alice on Ledger 1 (funded with ₹1,000.00) and destination account Bob on Ledger 2 (₹0.00).
2. **Transfer Initiation:** Submits a ₹400.00 transfer with failpoint `FAIL_AFTER_COMMIT_BEFORE_SOURCE_CONFIRM`.
3. **Simulated Crash:** The coordinator executes Phase 1 (reserving ₹400.00 on Ledger 1), durably writes `decision = COMMIT`, and simulates a crash before Phase 2 confirmation commands are sent.
4. **Invariant Inspection During Outage:**
   - Coordinator transfer state: `COMMITTING` (Decision committed on disk).
   - Alice hold on Ledger 1: `ACTIVE` hold of ₹400.00 preserved (no premature refund).
   - Alice available balance: Reduced to ₹600.00.
   - Bob balance on Ledger 2: ₹0.00 (awaiting confirmation).
5. **Forward Recovery:** Autonomous recovery worker detects the unconfirmed transfer, executes source confirmation, then destination confirmation.
6. **Final State Verification:**
   - Alice final balance: ₹600.00 (Active hold: ₹0.00).
   - Bob final balance: ₹400.00 (Exact credit).
   - Inter-ledger clearing: $\Delta L_1 (-₹400.00) + \Delta L_2 (+₹400.00) = ₹0.00$ (exact conservation).

---

## Operator Console

LedgerGuard includes a Next.js 15 operator console providing visibility into ledger health, accounts, transfers, and reconciliation:

| Screen | Primary Functionality | Operator Controls |
| :--- | :--- | :--- |
| **Overview** | System topology, database reachability indicators, aggregate assets, liabilities, and clearing sum. | Auto-refreshed every 10 seconds, manual refresh, cluster status cards. |
| **Accounts Explorer** | Multi-ledger directory of customer wallets with posted, held, and available balances. | Account status filters, double-entry statement ledger modal. |
| **Transfer Explorer** | Transaction audit feed displaying transfer lifecycle states and workflow event timelines. | Transfer detail modal, TCC transfer lifecycle stepper, manual reversal action. |
| **Reconciliation Runner** | On-demand cross-database audit verifying inter-ledger clearing balances and active holds. | "Run Reconciliation" trigger, partial reachability detection, discrepancy viewer. |
| **Experiment Console** | Interactive failure-injection testbed simulating coordinator crashes and network timeouts. | Preset fault injection scenarios, execution stepper, final invariant inspection. |

<p align="center">
  <img src="docs/assets/ledgerguard-transfer-lifecycle.png" alt="LedgerGuard distributed transfer explorer showing TCC workflow timeline and decision audit log" width="900">
</p>

---

## Technology Stack

| Layer | Component | Version | Purpose |
| :--- | :--- | :--- | :--- |
| **Backend** | Python | 3.12+ | Core programming language |
| | FastAPI | 0.134+ | High-performance REST API framework for operator API |
| | Psycopg 3 | 3.2+ | Native PostgreSQL driver with connection pooling (`psycopg_pool`) |
| | Pydantic | 2.9+ | Strict type validation and domain schema enforcement |
| **Database** | PostgreSQL | 17-alpine | Primary relational storage engine across 3 isolated instances |
| | PL/pgSQL | 17 | Atomic stored procedures, mutation triggers, and row-level locks |
| **Workflow & Reliability** | Transactional Outbox | Custom | Reliable asynchronous event publication via `SKIP LOCKED` |
| | Command Inbox | Custom | At-least-once command deduplication on participant ledgers |
| | TCC Coordinator | Custom | Reserve/confirm/cancel coordinator with forward recovery |
| **Testing & Quality** | Pytest | 8.3+ | Automated test runner with async fixture support |
| | Hypothesis | 6.115+ | Property-based testing against an in-memory reference model |
| | Ruff | 0.7+ | Fast Python linter and code formatter |
| | Mypy | 1.13+ | Static type checker enforcing strict typing across codebase modules |
| **Frontend** | Next.js | 15.5.28 | React App Router frontend framework |
| | React / React DOM | 18.3.1 | UI component rendering library |
| | TypeScript | 5.4+ | Typed client application code |
| | PostCSS | 8.5.32 | CSS processing (overridden to resolve security advisories) |
| **Tooling & Infra** | Docker & Compose | v2 | Container orchestration for isolated database instances |
| | Astral uv | Latest | Fast Python package management and virtual environment tooling |
| | Make | Standard | Consolidated developer task automation |

---

## Quick Start

### Prerequisites

- macOS or Linux
- Python 3.12+ with [`uv`](https://github.com/astral-sh/uv)
- Docker Engine & Docker Compose v2
- Node.js 20+ & npm

### 1. Clone the Repository

```bash
git clone https://github.com/simply-mihir/LedgerGuard.git
cd LedgerGuard
```

### 2. Configure Environment

```bash
cp .env.example .env
```

> [!NOTE]
> The credentials documented in `.env.example` and `docker-compose.yml` (e.g. `ledgerguard_app_secret`, `ledgerguard_admin_secret`) are disposable defaults intended exclusively for isolated local development and testing. Real `.env` files are excluded by `.gitignore`.

### 3. Start PostgreSQL 17 Databases

Start the three isolated database containers (Coordinator, Ledger 1, Ledger 2):

```bash
docker compose up -d
```

Verify that all three database containers report healthy:

```bash
docker compose ps
```

*Note: Database ports bind exclusively to loopback (`127.0.0.1:5442`, `127.0.0.1:5443`, `127.0.0.1:5444`) to prevent external network exposure.*

### 4. Install Dependencies

Install Python dependencies in a managed virtual environment:

```bash
uv sync --extra dev
```

Install Next.js console dependencies:

```bash
cd apps/console
npm ci
cd ../..
```

### 5. Apply Database Migrations

Apply database schemas and stored procedures across all three database instances:

```bash
uv run python -m ledgerguard.cli migrate --target all
```

### 6. Start the API Server

Launch the FastAPI coordinator and operator service bound to loopback:

```bash
uv run uvicorn ledgerguard.api.app:app --host 127.0.0.1 --port 8010 --reload
```

- API Health Check: `http://127.0.0.1:8010/health`
- Interactive OpenAPI Docs: `http://127.0.0.1:8010/docs`

### 7. Launch the Operator Console

In a separate terminal, start the Next.js development server:

```bash
cd apps/console
npm run dev
```

Open **[http://localhost:3300](http://localhost:3300)** in your browser to access the operator console.

### 8. Stopping the Environment

To stop the database containers:

```bash
docker compose down
```

---

## Verification & Test Suite

The test suite validates accounting correctness, concurrency safety, failure recovery, and reconciliation across live PostgreSQL 17 instances.

### Recorded Repository Baseline (Verified November 2026)

- **Pytest Suite:** 511 passing tests plus 2 opt-in container fault tests (`uv run pytest -ra -W error`)
- **Linting:** Zero Ruff linter defects (`uv run ruff check .`)
- **Type Checking:** Zero Mypy type violations across 76 source files (`uv run mypy src`)
- **Frontend Unit Suite:** 48 passing tests across 19 suites (`npm test` in `apps/console`)
- **Real Browser E2E Suite:** 93 tests (31 per browser) across Chromium, Firefox, and WebKit (`npx playwright test` in `apps/console`)
- **Rendered Accessibility:** 0 critical/serious Axe violations; tested against WCAG 2.2 AA criteria (`@axe-core/playwright`)
- **Console Build:** Clean Next.js 15 production build (`npm run build`)
- **Production Vulnerabilities:** Zero known production vulnerabilities detected (`npm audit --omit=dev` and `pip-audit`)
- **Signature Recovery Demo:** 8/8 steps and 15/15 checkpoints passing (`./scripts/demo_signature_recovery.sh`)

### Operator Provisioning & Verification

LedgerGuard features a secure full-stack operator authentication system with Argon2id password hashing, RFC 6238 TOTP multi-factor verification with replay protection, SHA-256 hashed session tokens, and server-managed HttpOnly cookies. Plaintext passwords are never accepted via CLI flags.

```bash
# Provision local demo operator credentials (prompts hiddenly or uses LEDGERGUARD_TEST_ADMIN_PASSWORD in dev/test)
uv run python -m ledgerguard.cli seed-demo-operator --username operator --email operator@ledgerguard.internal

# Or create a custom operator with hidden interactive input and confirmation prompt
uv run python -m ledgerguard.cli create-operator --username admin --email admin@ledgerguard.internal --role ADMIN --enable-totp

# For automated CI/CD pipelines, supply password via protected standard input
printf '%s\n' "$OPERATOR_PASSWORD" | uv run python -m ledgerguard.cli create-operator --username ci_operator --email ci@ledgerguard.internal --stdin-password
```

### Execute Verification Commands

```bash
# Run complete test suite
uv run pytest -ra -W error

# Run code style and lint checks
uv run ruff check .

# Run static type checker
uv run mypy src

# Run frontend test suite
cd apps/console && npm test && cd ../..

# Run signature recovery demonstration
./scripts/demo_signature_recovery.sh

# Build Next.js operator console
cd apps/console && npm run build && cd ../..
```

### Test Suite Map

| Test Module | Tests | Primary Verification Scope |
| :--- | :---: | :--- |
| [`tests/test_accounting_kernel.py`](tests/test_accounting_kernel.py) | 14 | Integer paise bounds, balanced double-entry trigger, journal immutability triggers, role permission boundaries, zero-balance closure rules. |
| [`tests/test_api_authorization.py`](tests/test_api_authorization.py) | 51 | Read-only role enforcement on every mutating route, durable reconciliation runs, session-bound audit actors, validated request bodies, named service credentials (rotation, revocation, no MFA approvals), production disables the shared demo token and refuses unsafe configuration (insecure cookies, http origins, demo DB passwords, fault injection). |
| [`tests/test_audit_reconciliation.py`](tests/test_audit_reconciliation.py) | 4 | Multi-database reachability probing, corrupted hold cache detection, stopped-and-drained full cluster audit. |
| [`tests/test_auth_permissions.py`](tests/test_auth_permissions.py) | 2 | PostgreSQL role boundary enforcement: reporter role denied SELECT on auth tables; app role denied DELETE on operators and UPDATE on login attempts. |
| [`tests/test_chaos_campaign.py`](tests/test_chaos_campaign.py) | 6 | Deterministic seeded chaos campaign engine with post-recovery invariant checks. |
| [`tests/test_console_api_consistency.py`](tests/test_console_api_consistency.py) | 12 | Console/API contract, ledger-2 routing via the account directory, authentication on financial routes, session-bound approval identity, exact-origin CSRF. |
| [`tests/test_disaster_recovery.py`](tests/test_disaster_recovery.py) | 2 | Disaster recovery and restore verification. |
| [`tests/test_disputes_refunds.py`](tests/test_disputes_refunds.py) | 2 | Partial/full refunds, concurrent refund limits, chargeback disputes. |
| [`tests/test_distributed_failures.py`](tests/test_distributed_failures.py) | 13 | TCC failure matrix: lost prepare replies, crash after `COMMIT`, crash between confirms, frozen/closed account rejections, idempotency retries. |
| [`tests/test_dual_control_rbac.py`](tests/test_dual_control_rbac.py) | 4 | Four-eyes approvals, separation of duties, MFA and recent-auth rules. |
| [`tests/test_durable_workflow.py`](tests/test_durable_workflow.py) | 7 | Transactional outbox polling via `SKIP LOCKED`, durable coordinator decisions, command inbox deduplication, holds reservation lifecycle. |
| [`tests/test_evidence_provenance.py`](tests/test_evidence_provenance.py) | 3 | Evidence generators refuse dirty trees and record commit SHA, tree OID and clean-tree status. |
| [`tests/test_history_reconstruction.py`](tests/test_history_reconstruction.py) | 5 | As-of-time balance reconstruction and checksummed snapshots. |
| [`tests/test_local_transfers.py`](tests/test_local_transfers.py) | 9 | Atomic intra-ledger transfers, idempotency fingerprints, 100 concurrent race spends against balance limit, compensating reversals. |
| [`tests/test_operator_api.py`](tests/test_operator_api.py) | 11 | REST API endpoints, system overview metrics (never PASS when a ledger cannot be read), workflow timeline inspection, public-safe experiment blocking (`403 Forbidden`). |
| [`tests/test_operator_auth.py`](tests/test_operator_auth.py) | 16 | Argon2id verification, SHA-256 session token hashing, idle & absolute expiry, TOTP drift & replay rejection, rate limiting, CSRF and origin validation, proxy security. |
| [`tests/test_opposite_direction_concurrency.py`](tests/test_opposite_direction_concurrency.py) | 2 | Opposite-direction transfers on shared accounts (deadlock-free lock ordering). |
| [`tests/test_perf_study.py`](tests/test_perf_study.py) | 8 | Concurrency and performance study harness and provenance. |
| [`tests/test_rate_limit.py`](tests/test_rate_limit.py) | 8 | Token-bucket maths, 429 + Retry-After, separate write bucket, trusted-proxy client keys, bounded memory. |
| [`tests/test_isolation_study.py`](tests/test_isolation_study.py) | 6 | Deterministic two-session reproduction of lost update, write skew, non-repeatable read and phantom at READ COMMITTED / REPEATABLE READ / SERIALIZABLE, plus the real `post_journal` under concurrent overdraft at all three levels. |
| [`tests/test_db_timeouts.py`](tests/test_db_timeouts.py) | 9 | Pooled connections carry lock/statement/idle-in-transaction limits; a stuck lock fails fast as 55P03 and commits nothing; lock timeouts are retried until the holder releases (applied exactly once); statement timeouts are not retried; an idle-in-transaction session is terminated and frees its locks; the API answers 503 without leaking. |
| [`tests/test_row_level_security.py`](tests/test_row_level_security.py) | 12 | A customer-scoped session sees only its own accounts, balances, journal lines and headers; counterparty lines are hidden on shared journals; unset/empty/unknown scope returns nothing and a malformed one errors; the role is read-only, NOLOGIN and confined to five tables; scope does not outlive the transaction; `ledgerguard_app` and `ledgerguard_reporter` are unchanged; the documented self-rescope limit. |
| [`tests/test_query_plans.py`](tests/test_query_plans.py) | 29 | 18 hot queries planned at volume must use their intended index with no sequential scan; the catalogued SQL still exists in source; dropping each added index degrades to a sequential scan; no redundant indexes in any database; the redundant-index detector flags duplicates and prefixes. |
| [`tests/test_journal_partitioning.py`](tests/test_journal_partitioning.py) | 6 | Why native journal partitioning is not enabled: PostgreSQL refuses the real unique keys on a partitioned header, the accepted layout loses global uniqueness, hash-partitioned lines fan out on `journal_id` lookups, partition drop bypasses the immutability triggers; and the real journals stay unpartitioned. |
| [`tests/test_clock_faults.py`](tests/test_clock_faults.py) | 6 | Outbox lease and retry delay are measured on the database clock; the module reads no process clock; a control shows the old slow-clock duplicate-delivery failure. |
| [`tests/test_disk_full.py`](tests/test_disk_full.py) | 1 | A throwaway Postgres with a 16 MB data tablespace is filled; postings fail with 53100 and roll back, reconciliation and the hash chain still pass, and posting resumes after space is freed. Skips without Docker. |
| [`tests/test_infrastructure_errors.py`](tests/test_infrastructure_errors.py) | 23 | Infrastructure failures (disk full, shutdown, lost connection, lock timeout) are classified, propagate unwrapped from posting, and return 503 without detail; business rejections stay 4xx. |
| [`tests/test_idempotent_transfer_race.py`](tests/test_idempotent_transfer_race.py) | 5 | Eight concurrent submits with one idempotency key settle exactly one transfer (single debit/credit, identical receipts, reconciliation and hash chains pass); replay returns the same receipt; a changed payload is a conflict; the database itself rejects a second transfer row for a claimed key. |
| [`tests/test_benchmark_stats.py`](tests/test_benchmark_stats.py) | 4 | Confidence-interval and distinguishability helpers for the benchmarks. |
| [`tests/test_protocol_comparison.py`](tests/test_protocol_comparison.py) | 6 | TCC vs XA two-phase commit vs Saga on real PostgreSQL: crash windows, atomicity, bystander blocking. |
| [`tests/test_real_fault_injection.py`](tests/test_real_fault_injection.py) | 21 | SIGKILL of worker/API/PostgreSQL, TCP latency/partition/reset/corruption/reorder/truncation proxy, post-recovery invariants (container scenarios opt-in). |
| [`tests/test_recovery_explain.py`](tests/test_recovery_explain.py) | 2 | Deterministic explainable recovery diagnostics. |
| [`tests/test_reference_checker.py`](tests/test_reference_checker.py) | 7 | Independent reference model and canonical history checker. |
| [`tests/test_reference_model.py`](tests/test_reference_model.py) | 1 | Hypothesis stateful property tests comparing concurrent multi-account execution against an in-memory reference model. |
| [`tests/test_resilience_backpressure.py`](tests/test_resilience_backpressure.py) | 2 | Adaptive backpressure and per-participant circuit breaking. |
| [`tests/test_smoke.py`](tests/test_smoke.py) | 3 | Live PostgreSQL 17 connectivity, migration tracking tables, application connection role boundary enforcement. |
| [`tests/test_tamper_evident_journal.py`](tests/test_tamper_evident_journal.py) | 6 | Journal hash chains, checkpoints and tamper detection. |
| [`tests/test_tla_multi_transfer.py`](tests/test_tla_multi_transfer.py) | 2 | TLC model checking of the concurrent-transfer model; defective variant is refuted. |
| [`tests/test_trace_conformance.py`](tests/test_trace_conformance.py) | 4 | Real workflow histories replayed against the TLA+ transition relation; mutation corpus; TLC cross-check. |
| [`tests/test_state_machine_triggers.py`](tests/test_state_machine_triggers.py) | 75 | The database refuses illegal transfer, hold, intent and account transitions: full 7x7 transfer matrix with decision linkage, hold/intent matrices, immutable columns, creation in a later state, decision flip. |
| [`tests/test_data_checksums.py`](tests/test_data_checksums.py) | 3 | Compose initialises all databases with `--data-checksums`; a throwaway pair shows flipped page bytes are detected with checksums and returned silently without. |
| [`tests/test_storage_tuning.py`](tests/test_storage_tuning.py) | 6 | Fillfactor/autovacuum parameters on the hot-update tables, default fillfactor kept on append-only journals, and a measurement that fillfactor 90 makes every balance update HOT without growing the table. |
| [`tests/test_request_idempotency.py`](tests/test_request_idempotency.py) | 15 | Funding, cash-out and account creation honour `Idempotency-Key`: sequential and 8-way concurrent retries write once, a changed payload is `409`, a rejected request leaves no claim, the runtime role cannot delete or rewrite claims, an unknown account is `422` (never `500`), and `amount_minor`/currency reject coerced or malformed input. |
| [`tests/test_participant_conformance.py`](tests/test_participant_conformance.py) | 28 | Each ledger's intent, hold and settlement journals must refine the specification state implied by the coordinator trace: exhaustive source/destination/hold state matrix for settled, cancelled and in-flight traces, every ledger-local rule's corruption detected, the ledger refuses tampering with real rows, and tampering that bypasses the triggers is still detected (rolled back), orphan participant state reported. |
| [`tests/test_reporting_views.py`](tests/test_reporting_views.py) | 6 | Trial-balance and account-balance views agree with raw journal lines and the ledger's balance table; coordinator transfer views; reporter has SELECT only; views are `security_invoker`. |
| [`tests/test_query_stats.py`](tests/test_query_stats.py) | 4 | `pg_stat_statements` is preloaded on all three databases and attributes calls and time to a marked statement; ordering is allowlisted. |
| [`tests/test_outbox_notify.py`](tests/test_outbox_notify.py) | 3 | A committed outbox event wakes a LISTEN-ing waiter in under a second; a rolled-back one never does; idle waits time out so callers can poll. |
| [`tests/test_pitr.py`](tests/test_pitr.py) | 1 | Base backup + archived WAL recover a dropped `journal_lines` to a named restore point; later writes are excluded and the journal hash chain verifies. |
| [`tests/test_totp_resync.py`](tests/test_totp_resync.py) | 7 | A phone whose clock is minutes off is rejected, resynced from two consecutive codes (bounded to +-10 min, replay-safe, counts toward the MFA lockout, needs the password step) and then accepted; re-enrolling resets the offset. |
| [`tests/test_mfa_race.py`](tests/test_mfa_race.py) | 1 | Eight concurrent submissions of one valid TOTP code yield exactly one session (the operator row is locked for the whole verification). |
| [`tests/test_integrity_constraints.py`](tests/test_integrity_constraints.py) | 5 | The databases themselves refuse malformed currencies, a refund total above the transfer amount and non-positive reversal amounts; constraints exist and are validated where data allowed. |
| [`tests/test_cors.py`](tests/test_cors.py) | 6 | Preflight succeeds with credentials only for trusted origins; look-alike, `null` and scheme-mismatched origins get no allow-origin header; wildcard origins cannot be configured. |
| [`tests/test_advisory_singleton.py`](tests/test_advisory_singleton.py) | 4 | Session advisory-lock singletons: one holder, independent names, released when the holder is killed, and a global recovery sweep yields to a running one. |
| [`tests/test_auth_clock_skew.py`](tests/test_auth_clock_skew.py) | 4 | Sessions stay valid with the process clock ten years ahead or behind; the MFA temp token expires on a supplied database time; a full TOTP + MFA login succeeds with the process clock ten years ahead. |
| [`tests/test_customer_accounts_endpoint.py`](tests/test_customer_accounts_endpoint.py) | 3 | `GET /v1/customers/{id}/accounts` reads through row-level security: each customer sees only their own accounts and balances, unknown customers see nothing, authentication required, and the query carries no customer filter of its own. |
| [`tests/test_worker_daemon.py`](tests/test_worker_daemon.py) | 4 | The recovery worker sweeps on a timer, wakes on a committed outbox insert long before a 60 s poll, retries transient database failures but surfaces others, and forward-recovers a crashed cross-ledger transfer with exactly one debit. |
| [`tests/test_wal_full.py`](tests/test_wal_full.py) | 2 | A full `pg_wal` volume fails writes with 53100, classified as infrastructure (503); the server stops and says why. After restart, recovery waits for space, then every acknowledged row is present, no batch is half applied and writes resume. |
| [`tests/test_tracing.py`](tests/test_tracing.py) | 2 | End-to-end OpenTelemetry tracing and sensitive-data redaction. |
| **Total** | **513** | **100% passing** (2 container fault tests are opt-in) |

---

## Benchmark Baseline

Workload benchmarks measure transaction throughput, acceptance versus settlement latencies, and query plan characteristics against live PostgreSQL 17 instances:

```bash
uv run python scripts/run_benchmarks.py
```

### Recorded Baseline Observations (`docs/benchmarks/baseline_report.md`)

*Recorded on a local Docker-based development environment; results vary by hardware and workload.*

| Workload Scenario | Completed Transfers | Success Rate | Sequential Throughput | Acceptance Latency (p50) | Settlement Latency (p50) | Total Latency (p50) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Uniform Distribution** | 60 | 100.0% | **32.08 TPS** | 7.43 ms | 19.11 ms | 26.54 ms |
| **Hot Account (80% Concentration)** | 60 | 100.0% | **38.19 TPS** | 6.91 ms | 17.76 ms | 24.67 ms |

*These are single-run figures with no confidence interval (n = 60). For repeated, interleaved runs with 95% confidence intervals see [`docs/protocol_comparison.md`](docs/protocol_comparison.md). Benchmark figures represent an existing recorded baseline of single-threaded sequential client execution from [`docs/benchmarks/baseline_report.md`](docs/benchmarks/baseline_report.md). Results vary depending on host hardware, container configuration, and concurrent workload distribution. Under multi-client concurrent execution, hot accounts will serialize on row locks, resulting in elevated wait times.*

---

## Project Structure

```
LedgerGuard/
├── .env.example                               # Local environment configuration template
├── docker-compose.yml                         # 3-instance PostgreSQL 17 topology
├── Makefile                                   # Development automation targets
├── pyproject.toml                             # Python package manifest, dependencies & tool configs
├── apps/
│   └── console/                               # Next.js 15 operator console
│       ├── app/
│       │   ├── globals.css                    # Console design system & styling
│       │   ├── layout.tsx                     # Root layout & navigation header
│       │   └── page.tsx                       # Operator dashboard (5 interactive screens)
│       └── package.json                       # Next.js, React 18, TypeScript dependencies
├── docker/
│   └── init-roles.sql                         # PostgreSQL roles (ledgerguard_admin, ledgerguard_app)
├── docs/
│   ├── DEMO_SCRIPT.md                         # Presentation walkthrough & live demo guide
│   ├── adr/                                   # Architectural Decision Records (ADRs 0001–0004)
│   ├── architecture/                          # Architecture, protocol, and data model specifications
│   └── benchmarks/                            # Performance baseline reports and query execution plans
├── migrations/
│   ├── coordinator/                           # Coordinator schema migrations (directory, decisions, outbox)
│   └── ledger/                                # Participant ledger migrations (journals, holds, inbox, triggers)
├── scripts/
│   ├── demo_signature_recovery.py             # Deterministic failure injection & forward recovery demo
│   ├── demo_signature_recovery.sh             # Shell runner for the signature recovery demo
│   └── run_benchmarks.py                      # Workload benchmark runner & EXPLAIN ANALYZE generator
├── src/
│   └── ledgerguard/
│       ├── api/                               # FastAPI app factory, routes, auth, and schemas
│       ├── coordinator/                       # Transfer coordinator, directory service, failpoints
│       ├── db/                                # Migration runner and connection pool management
│       ├── domain/                            # Money types, journal templates, idempotency models
│       ├── participant/                       # Account service, posting engine, workflow handlers
│       └── worker/                            # Outbox polling, inbox processing, orchestrator recovery
└── tests/                                     # 54 automated integration, failure, and property tests
```

---

## Security & Scope Disclosures

- **Simulated Financial Environment:** LedgerGuard is an educational reference implementation designed for portfolio and architectural evaluation. It is not connected to live payment rails (UPI, IMPS, NEFT, RTGS, or SWIFT) and does not provide regulatory compliance (e.g., PCI-DSS, SOC 2, or RBI guidelines).
- **Single-Currency Kernel:** The core accounting kernel operates in integer Indian Rupee paise (`INR`). Multi-currency ledgers require foreign-exchange clearing legs.
- **Local Network Isolation:** Database ports in `docker-compose.yml` bind to loopback (`127.0.0.1`), and the API server defaults to loopback binding. In production profiles (`LEDGERGUARD_ENV=production`), fault injection endpoints return `403 Forbidden`.
- **Decentralized Storage:** Cross-database consistency is achieved through durable application-level coordinator decisions and autonomous forward recovery. Cross-database visibility is not globally atomic (an in-flight reservation state can exist across participants), with exact conservation invariants enforced at settlement. Classical database distributed transactions (XA) are deliberately avoided to preserve participant autonomy.

---

## Environment Configuration

The application is configured via environment variables. Copy `.env.example` to `.env` for local configuration:

| Variable | Purpose | Local Value |
| :--- | :--- | :--- |
| `LEDGERGUARD_ENV` | Application environment profile (`local`, `test`, `production`) | `local` |
| `FAULT_INJECTION_ENABLED` | Enables fault-injection endpoints for recovery testing | `false` |
| `COORDINATOR_DB_URL` | Application connection string for Coordinator DB | See `.env.example` |
| `COORDINATOR_ADMIN_DB_URL` | Migration runner connection string for Coordinator DB | See `.env.example` |
| `LEDGER1_DB_URL` | Application connection string for Participant Ledger 1 | See `.env.example` |
| `LEDGER1_ADMIN_DB_URL` | Migration runner connection string for Participant Ledger 1 | See `.env.example` |
| `LEDGER2_DB_URL` | Application connection string for Participant Ledger 2 | See `.env.example` |
| `LEDGER2_ADMIN_DB_URL` | Migration runner connection string for Participant Ledger 2 | See `.env.example` |
| `COORDINATOR_PORT` | HTTP port for the FastAPI coordinator service | `8010` |
| `CONSOLE_PORT` | HTTP port for the Next.js operator console | `3300` |
| `WORKER_POLL_INTERVAL_MS` | Polling interval for transactional outbox background worker | `200` |
| `WORKER_BATCH_SIZE` | Maximum batch size for `SKIP LOCKED` event claiming | `20` |

---

## Documentation & Decision Records

Detailed specifications and architectural rationale are tracked in [`docs/`](docs/):

- [ADR 0001: Immutable Double-Entry Journals & Role Segregation](docs/adr/0001-immutable-journals-and-role-separation.md)
- [ADR 0002: TCC Coordination & Forward Recovery Invariant](docs/adr/0002-tcc-and-forward-recovery.md)
- [ADR 0003: Durable Tombstone Semantics & Unresolved Obligations](docs/adr/0003-tombstone-semantics-and-unresolved-obligations.md)
- [ADR 0004: Multi-Database Reachability Probing & Clearing Reconciliation](docs/adr/0004-cross-ledger-clearing-reconciliation.md)
- [System Architecture Specification](docs/architecture/system_architecture.md)
- [TCC Transfer Protocol & State Machines](docs/architecture/protocol_tcc.md)
- [Data Models & Schemas](docs/architecture/data_models.md)
- [Benchmark Baseline Report](docs/benchmarks/baseline_report.md)
- [Demonstration & Walkthrough Script](docs/DEMO_SCRIPT.md)

---

## License

This project is licensed under the terms of the [MIT License](LICENSE).

Copyright &copy; 2026 Prateek Raushan.

---

<div align="center">
  <sub>Maintained by <a href="https://github.com/simply-mihir">simply-mihir</a> &bull; Distributed Systems Portfolio Reference</sub>
</div>
