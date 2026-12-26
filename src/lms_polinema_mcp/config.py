"""Configuration settings for LMS Polinema MCP server."""

import ssl
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings configured via LMS_POLINEMA_ environment variables."""

    institution_name: str = "Polinema"
    institution_full_name: str = "Politeknik Negeri Malang"

    siakad_base_url: str = "https://siakad.polinema.ac.id"

    spada_base_url: str = "https://slc.polinema.ac.id/spada"
    spada_cookie_name: str = "POLIMASPADA"

    moodle_base_url: str = "https://lmsslc.polinema.ac.id"
    moodle_cookie_name: str = "MoodleSession"

    session_dir: Path = Path.home() / ".lms_polinema"
    cache_dir: Path | None = None
    moodle_session_file: Path | None = None
    spada_session_file: Path | None = None
    credentials_file: Path | None = None

    http_timeout: float = Field(default=20.0, gt=0)
    max_download_mb: int = Field(default=50, ge=0)
    # Optional path to a PEM CA bundle (for example certifi + campus intermediate CA).
    ca_bundle: Path | None = None
    # When None, TLS is verified for every host except insecure_ssl_hosts.
    # SIAKAD receives plaintext credentials and must verify TLS by default.
    http_verify_ssl: bool | None = None
    # Polinema SLC/Moodle chains omit an intermediate CA in default trust stores.
    insecure_ssl_hosts: tuple[str, ...] = (
        "lmsslc.polinema.ac.id",
        "slc.polinema.ac.id",
    )

    course_cache_ttl_seconds: int = Field(default=1800, ge=0)
    session_cache_ttl_seconds: int = Field(default=300, ge=0)
    detail_cache_ttl_seconds: int = Field(default=120, ge=0)

    # Intentionally do not auto-load CWD .env: launching from an untrusted directory
    # could override base URLs or TLS settings and hijack credentials.
    model_config = SettingsConfigDict(
        env_prefix="LMS_POLINEMA_",
        extra="ignore",
    )

    @field_validator("ca_bundle", "cache_dir", mode="before")
    @classmethod
    def _empty_path_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("siakad_base_url", "spada_base_url", "moodle_base_url")
    @classmethod
    def _require_https_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        parsed = urlparse(normalized)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                f"Base URL must use https:// with a valid hostname, got {value!r}."
            )
        return normalized

    def model_post_init(self, __context: object) -> None:
        """Normalize paths and initialize default file locations inside session_dir."""
        self.session_dir = self.session_dir.expanduser()
        self.cache_dir = (
            self.cache_dir.expanduser()
            if self.cache_dir is not None
            else self.session_dir / "cache"
        )
        if self.ca_bundle is not None:
            self.ca_bundle = self.ca_bundle.expanduser()
        self.moodle_session_file = (
            self.moodle_session_file.expanduser()
            if self.moodle_session_file is not None
            else self.session_dir / "moodle_session.json"
        )
        self.spada_session_file = (
            self.spada_session_file.expanduser()
            if self.spada_session_file is not None
            else self.session_dir / "spada_session.json"
        )
        self.credentials_file = (
            self.credentials_file.expanduser()
            if self.credentials_file is not None
            else self.session_dir / "credentials.json"
        )

    def should_verify_ssl(self, url: str) -> bool:
        """Return whether TLS verification is enabled for the given URL."""
        if self.http_verify_ssl is not None:
            return self.http_verify_ssl
        if self.ca_bundle is not None:
            return True
        hostname = (urlparse(url).hostname or "").lower()
        return hostname not in {h.lower() for h in self.insecure_ssl_hosts}

    def httpx_verify_for(self, url: str) -> bool | ssl.SSLContext:
        """Return the httpx verify argument for the given URL."""
        if self.ca_bundle is not None and self.http_verify_ssl is not False:
            return ssl.create_default_context(cafile=str(self.ca_bundle))
        return self.should_verify_ssl(url)

    @property
    def slc_origin(self) -> str:
        """Return the scheme and netloc of the configured SPADA/SLC portal."""
        parsed = urlparse(self.spada_base_url)
        return f"{parsed.scheme}://{parsed.netloc}"

    @property
    def moodle_hostname(self) -> str:
        """Return the lowercased hostname of the configured Moodle instance."""
        return (urlparse(self.moodle_base_url).hostname or "").lower()

    def is_valid_moodle_url(self, href: str) -> bool:
        """Return True when href matches configured Moodle HTTPS origin."""
        target_host = self.moodle_hostname
        if not target_host:
            return False
        try:
            parsed = urlparse(href)
            port = parsed.port
            expected_port = urlparse(self.moodle_base_url).port or 443
        except ValueError:
            return False
        return (
            parsed.scheme == "https"
            and not parsed.username
            and not parsed.password
            and (parsed.hostname or "").lower() == target_host
            and (port or 443) == expected_port
        )


settings = Settings()
