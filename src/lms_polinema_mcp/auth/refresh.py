"""Pure HTTP automated session refresher for SIAKAD, SPADA, and Moodle."""

import asyncio
import json
import logging

import httpx
from bs4 import BeautifulSoup

from lms_polinema_mcp.auth.credentials import CredentialStore
from lms_polinema_mcp.auth.session import SessionManager, is_moodle_login_response
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import AuthenticationError
from lms_polinema_mcp.services.http import make_scoped_cookies

logger = logging.getLogger(__name__)

# SIAKAD reverse proxy rejects non-browser User-Agent values with 404 HTML.
_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
}

# Only SSO handshake cookies documented for SIAKAD -> SLC propagation are forwarded.
_SSO_COOKIE_NAMES = frozenset({"polinema_sso", "siakad_sess", "SESSIONKEY"})


def _get_cookie(client: httpx.AsyncClient, name: str) -> str:
    """Safely read a cookie by name, returning empty string on missing or conflict."""
    try:
        value = client.cookies.get(name, "")
    except httpx.CookieConflict as exc:
        raise AuthenticationError(
            f"Conflicting cookies received for {name!r}."
        ) from exc
    return value if isinstance(value, str) else ""


def _find_moodle_bridge_url(html: str) -> str:
    """Extract the first valid HTTPS Moodle bridge link matching configured host."""
    soup = BeautifulSoup(html, "html.parser")
    for a_tag in soup.find_all("a", href=True):
        raw_href = a_tag["href"]
        if not isinstance(raw_href, str):
            continue
        href = raw_href.strip()
        if settings.is_valid_moodle_url(href):
            return href
    return f"{settings.moodle_base_url}/my/"


class SessionRefresher:
    """Performs pure HTTP authentication to capture and persist session cookies."""

    def __init__(
        self,
        credential_store: CredentialStore,
        session_manager: SessionManager,
    ) -> None:
        self.credential_store = credential_store
        self.session_manager = session_manager

    async def refresh_async(
        self, credentials: tuple[str, str] | None = None
    ) -> tuple[str, str]:
        """Execute 4-step pure HTTP authentication chain.

        1. Login to SIAKAD via AJAX POST (TLS verified by default).
        2. Exchange SSO cookies at the SLC gateway for POLIMASPADA.
        3. Discover an HTTPS Moodle course bridge link matching Moodle host.
        4. Follow the bridge link to establish an authenticated MoodleSession.
        """
        nim, password = (
            credentials if credentials is not None else self.credential_store.load()
        )
        logger.info("Initiating pure HTTP authentication flow.")

        login_url = f"{settings.siakad_base_url}/login"
        slc_url = settings.slc_origin

        async with httpx.AsyncClient(
            verify=settings.httpx_verify_for(login_url),
            follow_redirects=False,
            timeout=settings.http_timeout,
            headers=_DEFAULT_HEADERS,
        ) as siakad_client:
            try:
                r_get = await siakad_client.get(login_url)
                r_get.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise AuthenticationError(
                    f"SIAKAD login page returned HTTP {exc.response.status_code}."
                ) from exc
            except httpx.RequestError as exc:
                raise AuthenticationError(
                    f"Failed to reach SIAKAD login page ({type(exc).__name__})."
                ) from exc

            post_headers = {
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "Referer": login_url,
            }
            try:
                r_post = await siakad_client.post(
                    login_url,
                    data={"username": nim, "password": password},
                    headers=post_headers,
                )
                r_post.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise AuthenticationError(
                    f"SIAKAD login POST returned HTTP {exc.response.status_code}."
                ) from exc
            except httpx.RequestError as exc:
                raise AuthenticationError(
                    f"Network error during SIAKAD login POST ({type(exc).__name__})."
                ) from exc

            try:
                data = r_post.json()
            except (json.JSONDecodeError, ValueError) as exc:
                raise AuthenticationError(
                    "SIAKAD portal returned non-JSON response "
                    f"(status {r_post.status_code}). Portal may be under maintenance."
                ) from exc

            output_status = data.get("output") if isinstance(data, dict) else None
            if output_status != "ok":
                raise AuthenticationError("SIAKAD login failed: invalid credentials.")

            polinema_sso = _get_cookie(siakad_client, "polinema_sso")
            shared_cookies = httpx.Cookies()
            jar = getattr(siakad_client.cookies, "jar", None)
            if jar is not None:
                for cookie in jar:
                    if cookie.name in _SSO_COOKIE_NAMES:
                        cookie.secure = True
                        shared_cookies.jar.set_cookie(cookie)

        slc_verify = settings.httpx_verify_for(slc_url)
        async with httpx.AsyncClient(
            verify=slc_verify,
            follow_redirects=True,
            timeout=settings.http_timeout,
            headers=_DEFAULT_HEADERS,
            cookies=shared_cookies,
        ) as lms_client:
            slc_cookies = {"polinema_sso": polinema_sso} if polinema_sso else None
            try:
                r_slc = await lms_client.get(slc_url, cookies=slc_cookies)
                r_slc.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise AuthenticationError(
                    f"SPADA gateway returned HTTP {exc.response.status_code}."
                ) from exc
            except httpx.RequestError as exc:
                raise AuthenticationError(
                    f"Failed to connect to SPADA gateway ({type(exc).__name__})."
                ) from exc

            polimaspada = _get_cookie(lms_client, settings.spada_cookie_name)
            if not polimaspada:
                raise AuthenticationError(
                    f"SPADA gateway did not issue {settings.spada_cookie_name} cookie."
                )

            spada_courses_url = f"{settings.spada_base_url}/?mod=matakuliah"
            try:
                r_spada = await lms_client.get(spada_courses_url)
                r_spada.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise AuthenticationError(
                    f"SPADA course page returned HTTP {exc.response.status_code}."
                ) from exc
            except httpx.RequestError as exc:
                raise AuthenticationError(
                    f"Failed to fetch SPADA course page ({type(exc).__name__})."
                ) from exc

            bridge_url = _find_moodle_bridge_url(r_spada.text)
            same_tls_policy = settings.should_verify_ssl(
                bridge_url
            ) == settings.should_verify_ssl(slc_url)

            if same_tls_policy:
                moodle_session = await self._fetch_moodle_session(
                    lms_client, bridge_url
                )
            else:
                moodle_verify = settings.httpx_verify_for(bridge_url)
                existing_moodle = _get_cookie(lms_client, settings.moodle_cookie_name)
                moodle_cookies = (
                    make_scoped_cookies(
                        settings.moodle_cookie_name,
                        existing_moodle,
                        settings.moodle_base_url,
                    )
                    if existing_moodle
                    else httpx.Cookies()
                )
                async with httpx.AsyncClient(
                    verify=moodle_verify,
                    follow_redirects=True,
                    timeout=settings.http_timeout,
                    headers=_DEFAULT_HEADERS,
                    cookies=moodle_cookies,
                ) as moodle_client:
                    moodle_session = await self._fetch_moodle_session(
                        moodle_client, bridge_url
                    )

        self.session_manager.save_moodle(moodle_session)
        self.session_manager.save_spada(polimaspada)

        logger.info("Pure HTTP authentication completed successfully.")
        return moodle_session, polimaspada

    @staticmethod
    async def _fetch_moodle_session(client: httpx.AsyncClient, bridge_url: str) -> str:
        """Follow Moodle bridge URL and return authenticated MoodleSession cookie."""
        try:
            r_bridge = await client.get(bridge_url)
            r_bridge.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise AuthenticationError(
                f"Moodle bridge returned HTTP {exc.response.status_code}."
            ) from exc
        except httpx.RequestError as exc:
            raise AuthenticationError(
                f"Failed to establish Moodle session ({type(exc).__name__})."
            ) from exc

        if is_moodle_login_response(r_bridge):
            raise AuthenticationError(
                "Moodle bridge redirected to login page instead of authenticating."
            )

        moodle_session = _get_cookie(client, settings.moodle_cookie_name)
        if not moodle_session:
            raise AuthenticationError(
                f"Moodle bridge did not issue {settings.moodle_cookie_name} cookie."
            )
        return moodle_session

    def refresh(self, credentials: tuple[str, str] | None = None) -> tuple[str, str]:
        """Synchronous wrapper for CLI utilities."""
        return asyncio.run(self.refresh_async(credentials=credentials))
