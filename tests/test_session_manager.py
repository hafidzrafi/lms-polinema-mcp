"""Unit tests for SessionManager persistence, validation, and caching."""

import os
import stat
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from lms_polinema_mcp.auth.session import SessionManager
from lms_polinema_mcp.auth.storage import atomic_write_json
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import SessionExpiredError


@pytest.fixture
def temp_session_dir(tmp_path, monkeypatch):
    session_dir = tmp_path / "sessions"
    session_dir.mkdir()
    moodle_file = session_dir / "moodle_session.json"
    spada_file = session_dir / "spada_session.json"

    monkeypatch.setattr(settings, "session_dir", session_dir)
    monkeypatch.setattr(settings, "moodle_session_file", moodle_file)
    monkeypatch.setattr(settings, "spada_session_file", spada_file)
    return session_dir


def test_save_and_load_moodle_preserves_cache_and_rejects_bad_json(temp_session_dir):
    mgr = SessionManager()
    assert mgr.load_moodle() is None

    mgr.save_moodle("test_moodle_cookie_123")
    if os.name == "posix":
        assert settings.moodle_session_file is not None
        assert stat.S_IMODE(settings.moodle_session_file.stat().st_mode) == 0o600
    with patch.object(mgr, "validate_moodle") as mock_validate:
        assert mgr.get_valid_session()["MoodleSession"] == "test_moodle_cookie_123"
        mock_validate.assert_not_called()

    assert settings.moodle_session_file is not None
    settings.moodle_session_file.write_text("[]", encoding="utf-8")
    assert mgr.load_moodle() is None

    settings.moodle_session_file.write_text(
        '{"MoodleSession": 123, "saved_at": "bad"}', encoding="utf-8"
    )
    assert mgr.load_moodle() is None


def test_save_and_load_spada(temp_session_dir):
    mgr = SessionManager()
    assert mgr.load_spada() is None

    mgr.save_spada("test_spada_cookie_456")
    loaded = mgr.load_spada()

    assert loaded is not None
    assert loaded[settings.spada_cookie_name] == "test_spada_cookie_456"
    assert mgr.load_spada_cookie() == "test_spada_cookie_456"


def test_atomic_write_cleans_temp_file_on_error(tmp_path):
    target = tmp_path / "data.json"
    target.write_text('{"ok": true}', encoding="utf-8")

    with (
        patch("lms_polinema_mcp.auth.storage.os.replace", side_effect=OSError("boom")),
        pytest.raises(OSError, match="boom"),
    ):
        atomic_write_json(target, {"ok": False})

    assert target.read_text(encoding="utf-8") == '{"ok": true}'
    assert list(tmp_path.glob("*.tmp")) == []


def test_validate_moodle_success(temp_session_dir):
    mgr = SessionManager()
    mock_resp = MagicMock(
        spec=httpx.Response, status_code=200, text="<html>Dashboard User</html>"
    )

    with patch("httpx.get", return_value=mock_resp):
        assert mgr.validate_moodle("valid_session") is True


def test_validate_moodle_expired_redirect(temp_session_dir):
    mgr = SessionManager()
    mock_resp = MagicMock(spec=httpx.Response, status_code=303, text="")

    with patch("httpx.get", return_value=mock_resp):
        assert mgr.validate_moodle("expired_session") is False


def test_validate_moodle_guest_session(temp_session_dir):
    mgr = SessionManager()
    mock_resp = MagicMock(
        spec=httpx.Response,
        status_code=200,
        text="<html><a href='https://lmsslc.polinema.ac.id/login/index.php'>Login</a></html>",
    )

    with patch("httpx.get", return_value=mock_resp):
        assert mgr.validate_moodle("guest_session") is False


@pytest.mark.asyncio
async def test_validate_moodle_async(temp_session_dir):
    mgr = SessionManager()
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.get.return_value = MagicMock(
        spec=httpx.Response, status_code=200, text="<html>Dashboard</html>"
    )

    with patch("httpx.AsyncClient", return_value=mock_client):
        assert await mgr.validate_moodle_async("valid_session") is True


@pytest.mark.asyncio
async def test_get_valid_session_async_caching(temp_session_dir):
    mgr = SessionManager()
    mgr.save_moodle("async_cached_cookie")
    mgr.invalidate_cache()

    with patch.object(
        mgr, "validate_moodle_async", new_callable=AsyncMock, return_value=True
    ) as mock_validate:
        s1 = await mgr.get_valid_session_async()
        s2 = await mgr.get_valid_session_async()
        assert s1["MoodleSession"] == "async_cached_cookie"
        assert s2["MoodleSession"] == "async_cached_cookie"
        assert mock_validate.call_count == 1


def test_get_valid_session_caching(temp_session_dir):
    mgr = SessionManager()
    mgr.save_moodle("test_session_cached")
    mgr.invalidate_cache()

    mock_resp = MagicMock(
        spec=httpx.Response, status_code=200, text="<html>Dashboard</html>"
    )
    with patch("httpx.get", return_value=mock_resp) as mock_get:
        sess1 = mgr.get_valid_session()
        assert sess1["MoodleSession"] == "test_session_cached"
        assert mock_get.call_count == 1

        sess2 = mgr.get_valid_session()
        assert sess2["MoodleSession"] == "test_session_cached"
        assert mock_get.call_count == 1

        mgr.invalidate_cache()
        sess3 = mgr.get_valid_session()
        assert sess3["MoodleSession"] == "test_session_cached"
        assert mock_get.call_count == 2


def test_get_valid_session_raises_when_missing(temp_session_dir):
    mgr = SessionManager()
    with pytest.raises(SessionExpiredError, match="No Moodle session found"):
        mgr.get_valid_session()


@pytest.mark.asyncio
async def test_stale_validation_does_not_overwrite_fresh_session(temp_session_dir):
    mgr = SessionManager()
    mgr.save_moodle("old_cookie")
    mgr.invalidate_cache()

    async def slow_validate(_cookie: str) -> bool:
        # Simulate another task finishing refresh and saving a fresh session mid-check.
        mgr.save_moodle("fresh_cookie")
        return False

    with (
        patch.object(mgr, "validate_moodle_async", side_effect=slow_validate),
        pytest.raises(SessionExpiredError),
    ):
        await mgr.get_valid_session_async()

    with patch.object(mgr, "validate_moodle_async") as mock_validate:
        session = await mgr.get_valid_session_async()
        assert session["MoodleSession"] == "fresh_cookie"
        mock_validate.assert_not_called()
