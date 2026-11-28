"""WAL volume exhaustion: clients get a classified infrastructure failure, never a business rejection."""

from __future__ import annotations

import pytest

from ledgerguard.faults.disk_full import docker_available
from ledgerguard.faults.wal_full import run_wal_full_drill

pytestmark = pytest.mark.skipif(not docker_available(), reason="docker or postgres:17-alpine not available")


def test_a_full_wal_volume_fails_writes_as_a_classified_infrastructure_error() -> None:
    r = run_wal_full_drill()
    assert r.batches_before_failure > 0, "writes succeeded until the volume filled"
    assert r.error_sqlstate in {"53100", "58030"} or r.error_sqlstate is None, r  # disk full / io / dropped
    assert r.error_is_infrastructure, "the failure must classify as infrastructure (503), not a business error"
    assert r.server_stopped and r.log_mentions_wal, "the server stops because it cannot write WAL, and says so"


def test_after_wal_exhaustion_a_restart_recovers_every_acknowledged_row_once_space_is_freed() -> None:
    from ledgerguard.faults.wal_full import run_wal_restart_drill

    r = run_wal_restart_drill()
    assert r.crashed, "the exhausted server PANICs rather than continuing without WAL"
    assert not r.recovered_before_space_freed, "recovery needs WAL space; it must not pretend to succeed while full"
    assert r.recovered_after_space_freed, "the server restarts by itself once space exists again"
    assert r.acknowledged_rows > 0 and r.acknowledged_rows_all_present, "no acknowledged commit is lost"
    assert r.no_partial_batch, "each batch is all-or-nothing after crash recovery"
    assert r.writes_work_again
