"""Unit tests for CredentialStore persistence and error handling."""

import os
import stat

import pytest

from lms_polinema_mcp.auth.credentials import CredentialStore
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import CredentialsNotFoundError


@pytest.fixture
def isolated_credentials(tmp_path, monkeypatch):
    session_dir = tmp_path / "creds_dir"
    cred_file = session_dir / "credentials.json"
    monkeypatch.setattr(settings, "session_dir", session_dir)
    monkeypatch.setattr(settings, "credentials_file", cred_file)
    return session_dir, cred_file


def test_init_does_not_create_session_dir(isolated_credentials):
    session_dir, _ = isolated_credentials
    store = CredentialStore()
    assert not session_dir.exists()
    assert store.exists() is False


def test_save_load_overwrite_delete(isolated_credentials):
    session_dir, cred_file = isolated_credentials
    store = CredentialStore()

    store.save("000000000000", "dummy-secret")
    assert session_dir.exists()
    assert store.exists() is True
    assert store.load() == ("000000000000", "dummy-secret")

    store.save("111111111111", "rotated-secret")
    assert store.load() == ("111111111111", "rotated-secret")
    assert list(session_dir.glob("*.tmp")) == []

    if os.name == "posix":
        assert stat.S_IMODE(session_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(cred_file.stat().st_mode) == 0o600

    store.delete()
    assert store.exists() is False
    # Calling delete again on absent file is a no-op.
    store.delete()


def test_unconfigured_credentials_file(monkeypatch):
    monkeypatch.setattr(settings, "credentials_file", None)
    store = CredentialStore()
    assert store.exists() is False
    with pytest.raises(ValueError, match="not configured"):
        store.save("000000000000", "pw")
    with pytest.raises(CredentialsNotFoundError):
        store.load()
    store.delete()


def test_load_missing_raises(isolated_credentials):
    store = CredentialStore()
    with pytest.raises(CredentialsNotFoundError, match="No stored credentials"):
        store.load()


@pytest.mark.parametrize(
    "payload",
    [
        "{not-json",
        "[]",
        '{"nim": "000000000000"}',
        '{"nim": 123, "password": "pw"}',
        '{"nim": "", "password": "pw"}',
    ],
)
def test_load_invalid_json_shapes_raise(isolated_credentials, payload):
    session_dir, cred_file = isolated_credentials
    session_dir.mkdir(parents=True)
    cred_file.write_text(payload, encoding="utf-8")

    store = CredentialStore()
    with pytest.raises(CredentialsNotFoundError):
        store.load()


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink behavior")
def test_symlink_credentials_rejected(isolated_credentials, tmp_path):
    session_dir, cred_file = isolated_credentials
    session_dir.mkdir(parents=True)
    real_target = tmp_path / "real.json"
    real_target.write_text('{"nim": "000", "password": "pw"}', encoding="utf-8")
    cred_file.symlink_to(real_target)

    store = CredentialStore()
    assert store.exists() is False
    with pytest.raises(CredentialsNotFoundError, match="symlink"):
        store.load()
    with pytest.raises(OSError, match="symlink"):
        store.save("111", "new")

    # Dangling symlink must still be rejected as a symlink rather than "missing".
    real_target.unlink()
    assert store.exists() is False
    with pytest.raises(CredentialsNotFoundError, match="symlink"):
        store.load()
