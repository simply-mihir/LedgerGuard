"""Auth timing under clock skew: sessions, lockouts, approvals, TOTP and the MFA temp token all follow the database clock,
so a wrong process clock on any API instance changes nothing."""

from __future__ import annotations

import time
from uuid import uuid4

import pytest

from ledgerguard.auth.models import CreateOperatorRequest
from ledgerguard.auth.service import (
    _generate_mfa_temp_token,
    _verify_mfa_temp_token,
    authenticate_operator,
    confirm_totp_enrollment,
    create_operator_account,
    database_epoch,
    enroll_totp,
    validate_session,
    verify_mfa_login,
)
from ledgerguard.auth.totp import get_totp_code

pytestmark = pytest.mark.integration
YEAR = 365 * 24 * 3600


def _operator() -> tuple[str, str]:
    uid = uuid4().hex[:8]
    pwd = f"Pass_{uid}!Secure123"
    op = create_operator_account(CreateOperatorRequest(
        username=f"skew_{uid}", email=f"skew_{uid}@ledgerguard.internal", password=pwd,
        role="OPERATOR", enable_totp=False))
    return op.username, pwd


@pytest.mark.parametrize("offset", [+10 * YEAR, -10 * YEAR])
def test_a_session_is_valid_whatever_the_process_clock_says(monkeypatch: pytest.MonkeyPatch, offset: int) -> None:
    username, pwd = _operator()
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + offset)  # a wildly wrong application clock
    resp, raw, _csrf = authenticate_operator(username, pwd)
    assert resp.status == "SUCCESS"
    info, _ = validate_session(raw)
    assert info is not None and info.username == username, "expiry is measured by the database that stamped it"


def test_the_signed_mfa_temp_token_expires_on_the_database_clock_not_the_process_clock(
        monkeypatch: pytest.MonkeyPatch) -> None:
    op = uuid4()
    token = _generate_mfa_temp_token(op, now_epoch=1_000_000, ttl_seconds=300)
    assert _verify_mfa_temp_token(token, now_epoch=1_000_299) == op
    assert _verify_mfa_temp_token(token, now_epoch=1_000_301) is None
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 10 * YEAR)  # the process clock is irrelevant
    assert _verify_mfa_temp_token(token, now_epoch=1_000_100) == op


def test_totp_and_mfa_login_use_the_database_clock_whatever_the_process_clock_says(
        monkeypatch: pytest.MonkeyPatch) -> None:
    uid = uuid4().hex[:8]
    pwd = f"Pass_{uid}!Secure123"
    op = create_operator_account(CreateOperatorRequest(
        username=f"mfaskew_{uid}", email=f"mfaskew_{uid}@ledgerguard.internal", password=pwd,
        role="ADMIN", enable_totp=True))
    secret, _, _ = enroll_totp(op.operator_id)
    confirm_totp_enrollment(op.operator_id, get_totp_code(secret, t=database_epoch() - 30))
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 10 * YEAR)  # wildly wrong application clock
    resp, _, _ = authenticate_operator(op.username, pwd)
    assert resp.status == "MFA_REQUIRED" and resp.temp_token
    result, raw, _ = verify_mfa_login(resp.temp_token, get_totp_code(secret, t=database_epoch()))
    assert result.status == "SUCCESS" and raw
