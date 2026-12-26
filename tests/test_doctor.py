"""Unit tests for polms doctor diagnostics."""

import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from lms_polinema_mcp import doctor
from lms_polinema_mcp.auth.credentials import CredentialStore
from lms_polinema_mcp.auth.session import SessionManager
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.setup_clients import ClientTarget


@pytest.mark.asyncio
async def test_doctor_healthy_environment(tmp_path: Path, monkeypatch):
    session_dir = tmp_path / ".lms_polinema"
    session_dir.mkdir(mode=0o700)
    cred_file = session_dir / "credentials.json"
    cred_file.write_text(
        json.dumps({"nim": "2541720001", "password": "secret"}), encoding="utf-8"
    )
    if os.name == "posix":
        os.chmod(session_dir, 0o700)
        os.chmod(cred_file, 0o600)

    monkeypatch.setattr(settings, "session_dir", session_dir)
    monkeypatch.setattr(settings, "credentials_file", cred_file)

    mock_session = MagicMock(spec=SessionManager)
    mock_session.load_moodle.return_value = {"MoodleSession": "abc", "saved_at": 1.0}
    mock_session.validate_moodle_async = AsyncMock(return_value=True)
    mock_session.load_spada_cookie.return_value = "spada_cookie"

    mock_http = AsyncMock()
    mock_http.__aenter__.return_value = mock_http
    mock_http.get.return_value = MagicMock(spec=httpx.Response, status_code=200)

    fake_target = ClientTarget(
        client_id="cursor",
        display_name="Cursor",
        config_path=tmp_path / ".cursor" / "mcp.json",
        detected=True,
    )

    with (
        patch("lms_polinema_mcp.doctor.httpx.AsyncClient", return_value=mock_http),
        patch(
            "lms_polinema_mcp.doctor.get_registered_clients",
            return_value=[(fake_target, True)],
        ),
    ):
        results = await doctor.run_diagnostics(
            store=CredentialStore(), session_mgr=mock_session
        )

    assert doctor.has_failures(results) is False
    assert all(r.status == "ok" for r in results)


@pytest.mark.asyncio
async def test_doctor_fails_on_missing_credentials_and_tls_error(
    tmp_path: Path, monkeypatch
):
    session_dir = tmp_path / ".lms_polinema"
    session_dir.mkdir(mode=0o755)
    cred_file = session_dir / "credentials.json"

    monkeypatch.setattr(settings, "session_dir", session_dir)
    monkeypatch.setattr(settings, "credentials_file", cred_file)

    mock_session = MagicMock(spec=SessionManager)
    mock_session.load_moodle.return_value = None
    mock_session.load_spada_cookie.return_value = ""

    mock_http = AsyncMock()
    mock_http.__aenter__.return_value = mock_http
    mock_http.get.side_effect = httpx.ConnectError("TLS handshake failed")

    with (
        patch("lms_polinema_mcp.doctor.httpx.AsyncClient", return_value=mock_http),
        patch("lms_polinema_mcp.doctor.get_registered_clients", return_value=[]),
    ):
        results = await doctor.run_diagnostics(
            store=CredentialStore(), session_mgr=mock_session
        )

    by_name = {r.name: r for r in results}
    assert by_name["credentials"].status == "fail"
    assert by_name["siakad_tls"].status == "fail"
    assert by_name["moodle_session"].status == "warn"
    assert by_name["spada_session"].status == "warn"
    assert by_name["mcp_clients"].status == "warn"
    assert doctor.has_failures(results) is True


@pytest.mark.asyncio
async def test_doctor_fails_when_siakad_tls_disabled_or_ca_bundle_missing(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(settings, "http_verify_ssl", False)
    disabled = await doctor._check_siakad_tls()
    assert disabled.status == "fail"
    assert "disabled" in disabled.detail.lower()

    monkeypatch.setattr(settings, "http_verify_ssl", None)
    monkeypatch.setattr(settings, "ca_bundle", tmp_path / "nonexistent.pem")
    bad_ca = await doctor._check_siakad_tls()
    assert bad_ca.status == "fail"
    assert "Invalid TLS configuration" in bad_ca.detail


@pytest.mark.asyncio
async def test_doctor_checks_session_file_symlink_and_loose_mode(
    tmp_path: Path, monkeypatch
):
    real_file = tmp_path / "real.json"
    real_file.write_text("{}", encoding="utf-8")
    sym_moodle = tmp_path / "moodle_session.json"
    sym_moodle.symlink_to(real_file)
    spada_file = tmp_path / "spada_session.json"
    spada_file.write_text(json.dumps({"POLIMASPADA": "tok"}), encoding="utf-8")
    if os.name == "posix":
        os.chmod(spada_file, 0o644)

    monkeypatch.setattr(settings, "moodle_session_file", sym_moodle)
    monkeypatch.setattr(settings, "spada_session_file", spada_file)

    mgr = MagicMock(spec=SessionManager)
    moodle_res = await doctor._check_moodle_session(mgr)
    assert moodle_res.status == "fail"
    assert "symlink" in moodle_res.detail.lower()

    spada_res = doctor._check_spada_session(mgr)
    if os.name == "posix":
        assert spada_res.status == "warn"
        assert "0o600" in spada_res.detail


def test_internal_dataclasses_use_slots():
    from lms_polinema_mcp.setup_clients import UpdatePlan

    assert hasattr(doctor.CheckResult, "__slots__")
    assert hasattr(ClientTarget, "__slots__")
    assert hasattr(UpdatePlan, "__slots__")
