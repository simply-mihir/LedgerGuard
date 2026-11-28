"""A phone whose clock is wrong can be resynchronised without widening the window for anyone."""

from __future__ import annotations

from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from ledgerguard.api.app import app
from ledgerguard.auth.models import CreateOperatorRequest
from ledgerguard.auth.service import (
    confirm_totp_enrollment,
    create_operator_account,
    database_epoch,
    enroll_totp,
)
from ledgerguard.auth.totp import get_totp_code
from ledgerguard.config import settings

pytestmark = pytest.mark.integration
client = TestClient(app)
STEP = 30


def _operator() -> dict[str, object]:
    uid = uuid4().hex[:8]
    pwd = f"Pass_{uid}!Secure123"
    op = create_operator_account(CreateOperatorRequest(
        username=f"resync_{uid}", email=f"resync_{uid}@ledgerguard.internal", password=pwd,
        role="ADMIN", enable_totp=True))
    secret, _, _ = enroll_totp(op.operator_id)
    confirm_totp_enrollment(op.operator_id, get_totp_code(secret, t=database_epoch() - STEP))
    return {"op": op, "password": pwd, "secret": secret}


def _temp(m: dict[str, object]) -> str:
    r = client.post("/v1/auth/login", json={"identifier": m["op"].username, "password": m["password"]})  # type: ignore[attr-defined]
    return str(r.json()["temp_token"])


def _codes(secret: str, offset_steps: int, t: int | None = None) -> tuple[str, str]:
    now = (t if t is not None else database_epoch()) + offset_steps * STEP
    return get_totp_code(secret, t=now - STEP), get_totp_code(secret, t=now)


def _offset(op_id: object) -> int:
    with psycopg.connect(settings.coordinator_admin_db_url) as c:
        row = c.execute("SELECT totp_step_offset FROM operators WHERE operator_id = %s", (op_id,)).fetchone()
        assert row is not None
        return int(row[0])


def test_a_phone_five_minutes_fast_is_rejected_then_resynced_then_accepted() -> None:
    m = _operator()
    secret = str(m["secret"])
    offset = 10  # five minutes ahead
    c1, c2 = _codes(secret, offset)

    assert client.post("/v1/auth/mfa/verify", json={"temp_token": _temp(m), "code": c2}).status_code == 401

    r = client.post("/v1/auth/mfa/resync", json={"temp_token": _temp(m), "code1": c1, "code2": c2})
    assert r.status_code == 200, r.text
    got = r.json()["offset_steps"]
    assert abs(got - offset) <= 1, "exact unless a 30 s boundary falls between minting and verifying"
    assert r.json()["offset_seconds"] == got * STEP and r.json()["status"] == "RESYNCED"
    assert _offset(m["op"].operator_id) == got  # type: ignore[attr-defined]

    nxt = get_totp_code(secret, t=database_epoch() + got * STEP + STEP)  # the phone's next code
    ok = client.post("/v1/auth/mfa/verify", json={"temp_token": _temp(m), "code": nxt})
    assert ok.status_code == 200, ok.text


def test_a_slow_phone_resyncs_too() -> None:
    m = _operator()
    c1, c2 = _codes(str(m["secret"]), -7)
    r = client.post("/v1/auth/mfa/resync", json={"temp_token": _temp(m), "code1": c1, "code2": c2})
    assert r.status_code == 200 and abs(r.json()["offset_steps"] + 7) <= 1


def test_resync_cannot_replay_the_same_codes() -> None:
    m = _operator()
    c1, c2 = _codes(str(m["secret"]), 4)
    assert client.post("/v1/auth/mfa/resync", json={"temp_token": _temp(m), "code1": c1, "code2": c2}).status_code == 200
    again = client.post("/v1/auth/mfa/resync", json={"temp_token": _temp(m), "code1": c1, "code2": c2})
    assert again.status_code == 401, "already-accepted codes are a replay, whatever offset they imply"


def test_an_offset_beyond_ten_minutes_is_refused_and_counts_as_a_failure() -> None:
    m = _operator()
    c1, c2 = _codes(str(m["secret"]), 30)  # fifteen minutes ahead: re-enrol the device instead
    r = client.post("/v1/auth/mfa/resync", json={"temp_token": _temp(m), "code1": c1, "code2": c2})
    assert r.status_code == 401
    assert _offset(m["op"].operator_id) == 0  # type: ignore[attr-defined]


def test_non_consecutive_or_wrong_codes_never_resync_and_repeated_failure_locks() -> None:
    m = _operator()
    secret = str(m["secret"])
    tok = _temp(m)  # minted before the lock: a locked operator cannot start a new login
    now = database_epoch()
    gap = (get_totp_code(secret, t=now - 2 * STEP), get_totp_code(secret, t=now))  # not consecutive
    assert client.post("/v1/auth/mfa/resync", json={"temp_token": tok, "code1": gap[0], "code2": gap[1]}).status_code == 401
    for _ in range(4):
        client.post("/v1/auth/mfa/resync", json={"temp_token": tok, "code1": "000000", "code2": "000001"})
    c1, c2 = _codes(secret, 3)
    locked = client.post("/v1/auth/mfa/resync", json={"temp_token": tok, "code1": c1, "code2": c2})
    assert locked.status_code == 401, "five failures lock MFA, so even correct codes are refused"
    assert _offset(m["op"].operator_id) == 0  # type: ignore[attr-defined]


def test_resync_needs_the_password_step_and_a_valid_token() -> None:
    r = client.post("/v1/auth/mfa/resync", json={"temp_token": "not-a-token", "code1": "123456", "code2": "123457"})
    assert r.status_code == 401


def test_enrolling_a_new_authenticator_resets_the_offset() -> None:
    m = _operator()
    secret = str(m["secret"])
    c1, c2 = _codes(secret, 5)
    assert client.post("/v1/auth/mfa/resync", json={"temp_token": _temp(m), "code1": c1, "code2": c2}).status_code == 200
    op_id = m["op"].operator_id  # type: ignore[attr-defined]
    new_secret, _, _ = enroll_totp(op_id)
    assert confirm_totp_enrollment(op_id, get_totp_code(new_secret, t=database_epoch() + STEP)) is True
    assert _offset(op_id) == 0
