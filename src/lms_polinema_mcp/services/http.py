"""HTTP client factories for SPADA and Moodle requests."""

from urllib.parse import urlparse

import httpx

from lms_polinema_mcp import __version__
from lms_polinema_mcp.config import settings


def make_scoped_cookies(name: str, value: str, base_url: str) -> httpx.Cookies:
    """Return a cookie jar scoped to base_url's hostname with secure=True."""
    cookies = httpx.Cookies()
    hostname = urlparse(base_url).hostname or ""
    if hostname:
        cookies.set(name, value, domain=hostname)
        for cookie in cookies.jar:
            if cookie.name == name and cookie.domain == hostname:
                cookie.secure = True
                cookie.domain_specified = False
    return cookies


def create_moodle_client(moodle_session: str) -> httpx.AsyncClient:
    """Return an async HTTP client pre-configured for Moodle requests."""
    return httpx.AsyncClient(
        cookies=make_scoped_cookies(
            settings.moodle_cookie_name, moodle_session, settings.moodle_base_url
        ),
        headers={
            "User-Agent": f"Mozilla/5.0 (compatible; lms-polinema-mcp/{__version__})",
            "Accept-Language": "en-US,en;q=0.9",
        },
        follow_redirects=True,
        verify=settings.httpx_verify_for(settings.moodle_base_url),
        timeout=settings.http_timeout,
    )


def create_spada_client(polimaspada: str) -> httpx.AsyncClient:
    """Return an async HTTP client pre-configured for SPADA portal requests."""
    return httpx.AsyncClient(
        cookies=make_scoped_cookies(
            settings.spada_cookie_name, polimaspada, settings.spada_base_url
        ),
        headers={
            "User-Agent": f"Mozilla/5.0 (compatible; lms-polinema-mcp/{__version__})",
            "Accept-Language": "en-US,en;q=0.9",
        },
        follow_redirects=True,
        verify=settings.httpx_verify_for(settings.spada_base_url),
        timeout=settings.http_timeout,
    )
