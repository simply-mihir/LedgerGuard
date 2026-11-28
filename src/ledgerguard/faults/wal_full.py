"""WAL-volume exhaustion on a throwaway PostgreSQL (the dev databases are never touched).

``pg_wal`` lives on a 48 MB tmpfs and archiving is made to fail, so WAL segments cannot be recycled and
the volume fills. Observed behaviour (asserted by ``tests/test_wal_full.py``): writes fail with SQLSTATE
53100 ("could not write to file pg_wal/..."), which the API classifies as an infrastructure failure
(503, nothing wrapped as a business rejection), and the server then stops, because PostgreSQL cannot
continue without WAL space.

Restart recovery is covered by ``run_wal_restart_drill``: a supervisor loop restarts PostgreSQL inside the
same container, so the size-limited WAL tmpfs survives the crash and the post-crash state can be examined.
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from uuid import uuid4

import psycopg

from ledgerguard.db.errors import is_infrastructure_error
from ledgerguard.faults.disk_full import IMAGE

WAL_MB = 48


@dataclass(frozen=True)
class WalFullResult:
    batches_before_failure: int
    error_sqlstate: str | None
    error_is_infrastructure: bool
    server_stopped: bool
    log_mentions_wal: bool


def run_wal_full_drill() -> WalFullResult:
    name = f"lg-walfull-{uuid4().hex[:8]}"
    subprocess.run([
        "docker", "run", "-d", "--name", name, "-e", "POSTGRES_USER=u", "-e", "POSTGRES_PASSWORD=p",
        "-e", "POSTGRES_DB=postgres", "-e", "POSTGRES_INITDB_WALDIR=/walvol/wal",
        "--tmpfs", f"/walvol:rw,size={WAL_MB}m,uid=70,gid=70,mode=0700", "-p", "127.0.0.1::5432",
        IMAGE, "postgres", "-c", "archive_mode=on", "-c", "archive_command=false",
        "-c", "max_wal_size=32MB", "-c", "min_wal_size=32MB", "-c", "wal_keep_size=0",
    ], check=True, capture_output=True)
    try:
        out = subprocess.run(["docker", "port", name, "5432/tcp"], check=True, capture_output=True,
                             text=True).stdout.splitlines()[0]
        url = f"postgresql://u:p@127.0.0.1:{int(out.rsplit(':', 1)[1])}/postgres"
        _wait(url)
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("CREATE TABLE t (i int, p text)")
        batches = 0
        err: Exception | None = None
        try:
            with psycopg.connect(url, autocommit=True) as c:
                while batches < 5000:
                    c.execute("INSERT INTO t SELECT g, repeat('x', 2000) FROM generate_series(1, 500) g")
                    batches += 1
        except Exception as exc:  # noqa: BLE001 - the failure is the subject
            err = exc
        stopped = _wait_stopped(name)
        logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
        return WalFullResult(
            batches_before_failure=batches,
            error_sqlstate=getattr(err, "sqlstate", None),
            error_is_infrastructure=bool(err and is_infrastructure_error(err)),
            server_stopped=stopped,
            log_mentions_wal="pg_wal" in (logs.stdout + logs.stderr),
        )
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def _wait(url: str, timeout_s: int = 90) -> None:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        try:
            with psycopg.connect(url, connect_timeout=2):
                pass
            time.sleep(1.5)
            with psycopg.connect(url, connect_timeout=2):
                return
        except psycopg.Error:
            time.sleep(0.5)
    raise RuntimeError("throwaway postgres did not become ready")


def _wait_stopped(name: str, timeout_s: int = 40) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        running = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", name],
                                 capture_output=True, text=True).stdout.strip()
        if running != "true":
            return True
        time.sleep(1)
    return False


@dataclass(frozen=True)
class WalRestartResult:
    acknowledged_rows: int
    crashed: bool
    recovered_before_space_freed: bool
    recovered_after_space_freed: bool
    rows_after_recovery: int
    acknowledged_rows_all_present: bool
    no_partial_batch: bool
    writes_work_again: bool


BATCH_ROWS = 500


def run_wal_restart_drill() -> WalRestartResult:
    """Fill a small WAL volume until PostgreSQL PANICs, let a supervisor restart it, then free space.

    Asserted outcome: every acknowledged row survives crash recovery, no batch is half applied, and once
    space is available again the server accepts reads and writes. ``recovered_before_space_freed`` records
    honestly whether recovery succeeded with the volume still full."""
    name = f"lg-walrestart-{uuid4().hex[:8]}"
    server = ("docker-entrypoint.sh postgres -c archive_mode=on "
              "-c 'archive_command=test -f /walvol/archive_ok' "
              "-c max_wal_size=32MB -c min_wal_size=32MB -c wal_keep_size=0")
    subprocess.run([
        "docker", "run", "-d", "--name", name, "-e", "POSTGRES_USER=u", "-e", "POSTGRES_PASSWORD=p",
        "-e", "POSTGRES_DB=postgres", "-e", "POSTGRES_INITDB_WALDIR=/walvol/wal",
        "--tmpfs", f"/walvol:rw,size={WAL_MB}m,uid=70,gid=70,mode=0700", "-p", "127.0.0.1::5432",
        "--entrypoint", "sh", IMAGE, "-c", f"while true; do {server}; sleep 1; done",
    ], check=True, capture_output=True)
    try:
        out = subprocess.run(["docker", "port", name, "5432/tcp"], check=True, capture_output=True,
                             text=True).stdout.splitlines()[0]
        url = f"postgresql://u:p@127.0.0.1:{int(out.rsplit(':', 1)[1])}/postgres"
        _wait(url)
        subprocess.run(["docker", "exec", name, "dd", "if=/dev/zero", "of=/walvol/ballast", "bs=1M", "count=6"],
                       check=True, capture_output=True)
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("CREATE TABLE t (i int, p text)")
        acked = 0
        try:
            with psycopg.connect(url, autocommit=True) as c:
                while acked < 5000:
                    c.execute(f"INSERT INTO t SELECT g, repeat('x', 2000) FROM generate_series(1, {BATCH_ROWS}) g")
                    acked += 1
        except psycopg.Error:
            pass
        crashed = _log_contains(name, "PANIC", 40)
        before = _accepts_connections(url, 25)
        subprocess.run(["docker", "exec", name, "sh", "-c", "rm -f /walvol/ballast; touch /walvol/archive_ok"],
                       check=True, capture_output=True)
        after = before or _accepts_connections(url, 90)
        rows = 0
        writes = False
        if after:
            with psycopg.connect(url, autocommit=True) as c:
                row = c.execute("SELECT count(*) FROM t").fetchone()
                rows = int(row[0]) if row else 0
                c.execute("INSERT INTO t VALUES (-1, 'again')")
                writes = True
        return WalRestartResult(
            acknowledged_rows=acked * BATCH_ROWS, crashed=crashed, recovered_before_space_freed=before,
            recovered_after_space_freed=after, rows_after_recovery=rows,
            acknowledged_rows_all_present=rows >= acked * BATCH_ROWS,
            no_partial_batch=(rows % BATCH_ROWS) == 0, writes_work_again=writes)
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def _log_contains(name: str, needle: str, timeout_s: int) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
        if needle in logs.stdout + logs.stderr:
            return True
        time.sleep(1)
    return False


def _accepts_connections(url: str, timeout_s: int) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        try:
            with psycopg.connect(url, connect_timeout=2) as c:
                c.execute("SELECT 1")
                return True
        except psycopg.Error:
            time.sleep(1)
    return False
