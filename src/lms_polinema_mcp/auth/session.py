"""Session management module with validation and in-memory caching."""

import json
import logging
import threading
import time
from typing import TypedDict

import httpx

from lms_polinema_mcp.auth.storage import atomic_write_json
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import SessionExpiredError

logger = logging.getLogger(__name__)


class SessionData(TypedDict):
    """Moodle session storage representation."""

    MoodleSession: str
    saved_at: float


def is_moodle_login_response(resp: httpx.Response) -> bool:
    """Return True when a Moodle response represents a login or guest page."""
    url = getattr(resp, "url", None)
    path = getattr(url, "path", "")
    if isinstance(path, str) and path.endswith("/login/index.php"):
        return True
    text = resp.text
    return "login/index.php" in text and (
        'id="login"' in text or "id='login'" in text or "loginform" in text
    )


class SessionManager:
    """Manages persistence and validity of Moodle and SPADA session cookies."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cached_session: SessionData | None = None
        self._cache_timestamp: float = 0.0
        self._cache_version: int = 0

    def save_moodle(self, moodle_session: str) -> None:
        """Atomically persist Moodle session cookie with POSIX 0o600 permissions."""
        if not settings.moodle_session_file:
            return

        saved_at = time.time()
        data: dict[str, object] = {
            settings.moodle_cookie_name: moodle_session,
            "saved_at": saved_at,
        }
        atomic_write_json(settings.moodle_session_file, data)

        with self._lock:
            self._cached_session = {
                "MoodleSession": moodle_session,
                "saved_at": saved_at,
            }
            self._cache_timestamp = time.monotonic()
            self._cache_version += 1

    def save_spada(self, polimaspada: str) -> None:
        """Atomically persist SPADA portal cookie with POSIX 0o600 permissions."""
        if not settings.spada_session_file:
            return

        data: dict[str, object] = {
            settings.spada_cookie_name: polimaspada,
            "saved_at": time.time(),
        }
        atomic_write_json(settings.spada_session_file, data)

    def load_moodle(self) -> SessionData | None:
        """Read Moodle session from disk or return None if missing or invalid."""
        moodle_file = settings.moodle_session_file
        if not moodle_file or not moodle_file.exists() or moodle_file.is_symlink():
            return None
        try:
            raw = json.loads(moodle_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.debug("Failed to read Moodle session file: %s", exc)
            return None

        if not isinstance(raw, dict):
            return None
        cookie = raw.get(settings.moodle_cookie_name) or raw.get("MoodleSession")
        saved_at = raw.get("saved_at", 0.0)
        if not isinstance(cookie, str) or not cookie:
            return None
        if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)):
            saved_at = 0.0
        return {"MoodleSession": cookie, "saved_at": float(saved_at)}

    def load_spada(self) -> dict[str, object] | None:
        """Read SPADA session from disk or return None if missing or invalid."""
        spada_file = settings.spada_session_file
        if not spada_file or not spada_file.exists() or spada_file.is_symlink():
            return None
        try:
            data = json.loads(spada_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError) as exc:
            logger.debug("Failed to read SPADA session file: %s", exc)
            return None

    def load_spada_cookie(self) -> str:
        """Return stored SPADA session cookie string, or empty string if missing."""
        data = self.load_spada() or {}
        cookie = data.get(settings.spada_cookie_name)
        return cookie if isinstance(cookie, str) else ""

    @staticmethod
    def _is_valid_moodle_response(resp: httpx.Response) -> bool:
        """Return True if Moodle /my/ response represents an authenticated session."""
        if resp.status_code != 200:
            return False
        # Moodle can return 200 for guest sessions while embedding a login link.
        return "login/index.php" not in resp.text

    def validate_moodle(self, moodle_session: str) -> bool:
        """Synchronously validate a Moodle session against the live server."""
        url = f"{settings.moodle_base_url}/my/"
        try:
            resp = httpx.get(
                url,
                cookies={settings.moodle_cookie_name: moodle_session},
                follow_redirects=False,
                timeout=min(settings.http_timeout, 10.0),
                verify=settings.httpx_verify_for(url),
            )
            return self._is_valid_moodle_response(resp)
        except httpx.HTTPError as exc:
            logger.warning("Moodle session validation network check failed: %s", exc)
            return False

    async def validate_moodle_async(self, moodle_session: str) -> bool:
        """Asynchronously validate a Moodle session against the live server."""
        url = f"{settings.moodle_base_url}/my/"
        try:
            async with httpx.AsyncClient(
                follow_redirects=False,
                timeout=min(settings.http_timeout, 10.0),
                verify=settings.httpx_verify_for(url),
            ) as client:
                resp = await client.get(
                    url,
                    cookies={settings.moodle_cookie_name: moodle_session},
                )
            return self._is_valid_moodle_response(resp)
        except httpx.HTTPError as exc:
            logger.warning("Moodle session validation network check failed: %s", exc)
            return False

    def _get_cached_session_and_version(self) -> tuple[SessionData | None, int]:
        with self._lock:
            now = time.monotonic()
            if (
                self._cached_session is not None
                and (now - self._cache_timestamp) < settings.session_cache_ttl_seconds
            ):
                return self._cached_session, self._cache_version
            return None, self._cache_version

    def _store_if_current(self, stored: SessionData, expected_version: int) -> None:
        with self._lock:
            if self._cache_version == expected_version:
                self._cached_session = stored
                self._cache_timestamp = time.monotonic()
                self._cache_version += 1

    def _invalidate_if_current(self, expected_version: int) -> None:
        with self._lock:
            if self._cache_version == expected_version:
                self._cached_session = None
                self._cache_timestamp = 0.0
                self._cache_version += 1

    def get_valid_session(self) -> SessionData:
        """Return a validated Moodle session or raise SessionExpiredError."""
        cached, version = self._get_cached_session_and_version()
        if cached is not None:
            return cached

        stored = self.load_moodle()
        if not stored:
            raise SessionExpiredError("No Moodle session found on disk.")

        if not self.validate_moodle(stored["MoodleSession"]):
            self._invalidate_if_current(version)
            raise SessionExpiredError("Moodle session has expired or is invalid.")

        self._store_if_current(stored, version)
        return stored

    async def get_valid_session_async(self) -> SessionData:
        """Asynchronously return a validated Moodle session or raise."""
        cached, version = self._get_cached_session_and_version()
        if cached is not None:
            return cached

        stored = self.load_moodle()
        if not stored:
            raise SessionExpiredError("No Moodle session found on disk.")

        if not await self.validate_moodle_async(stored["MoodleSession"]):
            self._invalidate_if_current(version)
            raise SessionExpiredError("Moodle session has expired or is invalid.")

        self._store_if_current(stored, version)
        return stored

    def invalidate_cache(self) -> None:
        """Invalidate the in-memory validation cache."""
        with self._lock:
            self._cached_session = None
            self._cache_timestamp = 0.0
            self._cache_version += 1
