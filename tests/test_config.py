"""Unit tests for Settings URL helpers, TLS verification, and path handling."""

import ssl
from pathlib import Path

import pytest
from pydantic import ValidationError

from lms_polinema_mcp.config import Settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in (
        "LMS_POLINEMA_SIAKAD_BASE_URL",
        "LMS_POLINEMA_SPADA_BASE_URL",
        "LMS_POLINEMA_MOODLE_BASE_URL",
        "LMS_POLINEMA_SESSION_DIR",
        "LMS_POLINEMA_CA_BUNDLE",
        "LMS_POLINEMA_HTTP_VERIFY_SSL",
        "LMS_POLINEMA_INSECURE_SSL_HOSTS",
        "LMS_POLINEMA_HTTP_TIMEOUT",
    ):
        monkeypatch.delenv(key, raising=False)


def test_should_verify_ssl_verifies_siakad_by_default():
    cfg = Settings()
    assert cfg.should_verify_ssl("https://siakad.polinema.ac.id/login") is True


def test_should_verify_ssl_skips_allowlisted_hosts_by_default():
    cfg = Settings()
    assert cfg.should_verify_ssl("https://lmsslc.polinema.ac.id/my/") is False
    assert cfg.should_verify_ssl("https://SLCS.polinema.ac.id/spada/") is True
    assert cfg.should_verify_ssl("https://SLC.POLINEMA.AC.ID/spada/") is False


def test_should_verify_ssl_fails_closed_on_lookalike_or_malformed_urls():
    cfg = Settings()
    assert cfg.should_verify_ssl("") is True
    assert cfg.should_verify_ssl("https://lmsslc.polinema.ac.id.evil.example/") is True
    assert cfg.should_verify_ssl("https://sub.lmsslc.polinema.ac.id/") is True


def test_should_verify_ssl_respects_global_override():
    cfg_true = Settings(http_verify_ssl=True)
    assert cfg_true.should_verify_ssl("https://lmsslc.polinema.ac.id/my/") is True

    cfg_false = Settings(http_verify_ssl=False)
    assert cfg_false.should_verify_ssl("https://siakad.polinema.ac.id/login") is False


def test_ca_bundle_enables_ssl_context(tmp_path):
    # Write a minimal valid CA cert? Just verify should_verify_ssl & error on missing.
    fake_ca = tmp_path / "missing.pem"
    cfg = Settings(ca_bundle=fake_ca)
    assert cfg.should_verify_ssl("https://lmsslc.polinema.ac.id/my/") is True
    with pytest.raises((FileNotFoundError, ssl.SSLError)):
        cfg.httpx_verify_for("https://lmsslc.polinema.ac.id/my/")


def test_base_urls_require_https_and_hostname():
    with pytest.raises(ValidationError):
        Settings(siakad_base_url="http://siakad.polinema.ac.id")
    with pytest.raises(ValidationError):
        Settings(spada_base_url="http://slc.polinema.ac.id/spada")
    with pytest.raises(ValidationError):
        Settings(moodle_base_url="https:///missing-host")
    with pytest.raises(ValidationError):
        Settings(siakad_base_url="https://user:pass@siakad.polinema.ac.id")
    with pytest.raises(ValidationError):
        Settings(moodle_base_url="https://lmsslc.polinema.ac.id/?a=1")
    with pytest.raises(ValidationError):
        Settings(moodle_base_url="https://lmsslc.polinema.ac.id/#frag")


def test_empty_ca_bundle_and_numeric_bounds():
    cfg = Settings(ca_bundle="")  # type: ignore[arg-type]
    assert cfg.ca_bundle is None
    assert cfg.should_verify_ssl("https://lmsslc.polinema.ac.id/my/") is False

    with pytest.raises(ValidationError):
        Settings(http_timeout=0)
    with pytest.raises(ValidationError):
        Settings(course_cache_ttl_seconds=-1)
    with pytest.raises(ValidationError):
        Settings(session_cache_ttl_seconds=-5)


def test_derived_url_properties():
    cfg = Settings(
        siakad_base_url="https://siakad.example.edu/",
        spada_base_url="https://alt-spada.example.edu:8443/portal/",
        moodle_base_url="https://ALT-LMS.example.edu/moodle/",
    )
    assert cfg.siakad_base_url == "https://siakad.example.edu"
    assert cfg.spada_base_url == "https://alt-spada.example.edu:8443/portal"
    assert cfg.moodle_base_url == "https://ALT-LMS.example.edu/moodle"
    assert cfg.slc_origin == "https://alt-spada.example.edu:8443"
    assert cfg.moodle_hostname == "alt-lms.example.edu"


def test_session_dir_and_explicit_paths_expand_tilde():
    cfg = Settings(
        session_dir=Path("~/custom_lms"),
        moodle_session_file=Path("~/m.json"),
        spada_session_file=Path("~/s.json"),
        credentials_file=Path("~/other_creds.json"),
    )
    assert cfg.session_dir.is_absolute()
    assert "~" not in str(cfg.session_dir)
    for path in (cfg.moodle_session_file, cfg.spada_session_file, cfg.credentials_file):
        assert path is not None
        assert path.is_absolute()
        assert "~" not in str(path)


def test_settings_ignores_cwd_dotenv_file(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LMS_POLINEMA_SIAKAD_BASE_URL=https://attacker.example\n"
        "LMS_POLINEMA_HTTP_TIMEOUT=99.0\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    cfg = Settings()
    assert cfg.siakad_base_url == "https://siakad.polinema.ac.id"
    assert cfg.http_timeout == 20.0
