# Disk and clock faults

Two environment faults the earlier campaigns did not cover, what was found, and what is still open.

## Disk full

`tests/test_disk_full.py` starts a **separate** `postgres:17-alpine` container (the dev databases are
never touched) whose data tablespace is a 16 MB tmpfs, creates a database in it, applies the real
ledger migrations, funds a wallet, fills the tablespace, and keeps posting until the volume refuses to
grow. It skips when Docker or the image is missing.

Observed and asserted:

* every failed posting is `psycopg.errors.DiskFull` (SQLSTATE 53100) and is rolled back;
* reads still work; reconciliation passes; the hash chain verifies; the wallet balance equals the
  number of committed journals times the amount, so nothing is half-applied;
* after space is freed, posting resumes on the same ledger and the chain continues unbroken.

**Bug found and fixed.** `post_journal_entry` (and account status changes) wrapped every database
error as a business `PostingError`, which the funding and cash-out routes return as HTTP 422 with the
raw PostgreSQL message. A full disk, a lock timeout or a shutdown therefore looked like "your request
is invalid", would not be retried by clients, leaked server text, and bypassed the 503 mapping added
with the lock timeouts. `src/ledgerguard/db/errors.py` now classifies infrastructure errors
(SQLSTATE classes 08, 40, 53, 57, 58, `55P03`, and connection errors with no SQLSTATE); they propagate
unwrapped, and the API returns `503` with `Retry-After: 5` and no detail. `55000` (closed account,
immutability) stays a business error.

## Clock faults

| Use | Clock | Under skew |
|---|---|---|
| Journal `created_at`, holds, outbox timestamps | database `NOW()` | One clock; part of each entry hash |
| Hash-chain order and verification | `sequence_number` | Independent of wall time |
| Outbox lease and retry delay | **was the app clock**, now database `NOW() + interval` | Fixed, see below |
| Idempotency wait, rate limiter | monotonic | Immune to wall-clock steps |
| MFA temp token expiry, TOTP step, approvals, lockouts, sessions | database clock | One clock for every API instance |
| Reconciliation `run_at`, reports | app wall clock | Informational only |

**Bug found and fixed.** The outbox claim stamped its lease with the worker's `datetime.now()` and
compared it with the database's `NOW()`. A worker clock slower than the database by more than the
lease made the lease expire at once, so another worker re-claimed the event (duplicate delivery; the
inbox makes consumers idempotent, but it is wasted and noisy work); a fast clock stalled retries. The
lease and the failure backoff are now computed in the database, and a test fails if `outbox.py`
imports `datetime` or `time` again.
`tests/test_clock_faults.py` includes a control showing the old failure mode.

## WAL exhaustion, clock steps and application clocks

* **WAL volume exhaustion** (`faults/wal_full.py`, `tests/test_wal_full.py`): `pg_wal` on a 48 MB tmpfs with
  archiving failing. Writes fail with SQLSTATE 53100 `could not write to file pg_wal/...`, classified as an
  infrastructure failure (HTTP 503), and the server then stops because PostgreSQL cannot continue without
  WAL space.
* **Restart recovery after WAL exhaustion** (`run_wal_restart_drill`): a supervisor loop restarts PostgreSQL
  inside the same container, so the size-limited WAL tmpfs outlives the crash. Observed: the server PANICs, and
  crash recovery does **not** complete while the volume is still full (it needs WAL space to finish). After
  space is freed it restarts by itself; every acknowledged row is present, no batch is half applied, and writes
  work again.
* **Database-host clock steps**: `reconstruct_account_balance_as_of` now treats "as of T" as a *prefix* of the
  account's sequence (`history.reconstruction.select_as_of_prefix`); a backwards step can no longer yield a
  balance that never existed. The step itself cannot be injected into a container without moving the host's
  clock, so the rule is tested with synthetic non-monotonic timestamps.
* **Application wall clocks**: sessions (creation, absolute and idle expiry), login and MFA lockouts,
  enrollment expiry and approval expiry are all measured by the database clock
  (`tests/test_auth_clock_skew.py`, `tests/test_clock_faults.py`: sessions stay valid with the process clock
  set ten years either way). TOTP and the signed MFA temp token used to depend on each API instance's own
  clock. Both now take "now" from the database (`clock_timestamp()` read inside the verifying transaction), so
  instances with different clocks agree; a test sets the process clock ten years ahead and completes a full MFA
  login. The TOTP *algorithm* (RFC 6238, +-1 step) is unchanged; only the time source moved.

## Not covered

* **fsync failure and torn writes** need block-layer fault injection (dm-flakey or similar), which a container
  cannot provide portably. PostgreSQL's own protection (full-page writes, page checksums, PANIC on fsync
  failure) is relied on; corruption *detection* is demonstrated in `docs/data_integrity.md`, fsync failure is not.
* **Authenticator-app clock** (closed for drift up to +-10 minutes): the server cannot set a user's phone clock,
  but it no longer has to widen the window for everyone. After the password step, `POST /v1/auth/mfa/resync`
  takes two consecutive codes, finds the phone's offset (`operators.totp_step_offset`, `coordinator/015`,
  bounded to +-20 steps) and stores it; verification then judges that operator's codes at the shifted time.
  Replay protection stays in server time, failures count toward the normal five-strike MFA lockout, and
  enrolling a new authenticator resets the offset. A phone more than ten minutes off must be re-enrolled
  (`tests/test_totp_resync.py`). The offset is exact to within one 30 s step (a slow user can be off by one,
  which the normal window absorbs). The console has no resync screen yet; the endpoint is API-only.
