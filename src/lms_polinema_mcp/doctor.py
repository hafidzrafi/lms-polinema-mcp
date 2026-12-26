"""Environment, credential, TLS, session, and MCP client diagnostics."""

from __future__ import annotations

import asyncio
import os
import stat
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import httpx

from lms_polinema_mcp.auth.credentials import CredentialStore
from lms_polinema_mcp.auth.session import SessionManager
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import CredentialsNotFoundError
from lms_polinema_mcp.setup_clients import get_registered_clients

CheckStatus = Literal["ok", "warn", "fail"]


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Single diagnostic check result."""

    name: str
    status: CheckStatus
    detail: str
    hint: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize check result to a JSON-friendly dictionary."""
        data = asdict(self)
        if data["hint"] is None:
            data.pop("hint")
        return data


def _posix_mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _check_session_dir() -> CheckResult:
    session_dir = settings.session_dir
    if session_dir.is_symlink():
        return CheckResult(
            name="session_dir",
            status="fail",
            detail=f"Session directory is a symlink: {session_dir}",
            hint="Remove the symlink and run 'polms setup'.",
        )
    if not session_dir.exists():
        return CheckResult(
            name="session_dir",
            status="warn",
            detail=f"Session directory does not exist yet: {session_dir}",
            hint="Run 'polms setup' to initialize credentials and session storage.",
        )
    if os.name != "posix":
        return CheckResult(
            name="session_dir",
            status="ok",
            detail=(
                f"Session directory exists at {session_dir} "
                "(Windows ACLs are not enforced automatically)."
            ),
        )
    mode = _posix_mode(session_dir)
    if mode != 0o700:
        return CheckResult(
            name="session_dir",
            status="warn",
            detail=(
                f"Session directory {session_dir} has mode {oct(mode)}, expected 0o700."
            ),
            hint=f"Run 'chmod 700 {session_dir}'.",
        )
    return CheckResult(
        name="session_dir",
        status="ok",
        detail=f"Session directory {session_dir} has mode 0o700.",
    )


def _check_credentials(store: CredentialStore) -> CheckResult:
    cred_file = settings.credentials_file
    if cred_file is None:
        return CheckResult(
            name="credentials",
            status="fail",
            detail="Credentials file path is not configured.",
            hint="Run 'polms setup' to configure credentials.",
        )
    if cred_file.is_symlink():
        return CheckResult(
            name="credentials",
            status="fail",
            detail=f"Credentials file is a symlink: {cred_file}",
            hint="Remove the symlink and run 'polms setup'.",
        )
    try:
        store.load()
    except CredentialsNotFoundError as exc:
        return CheckResult(
            name="credentials",
            status="fail",
            detail=str(exc),
            hint="Run 'polms setup' or 'polms auth' to save verified credentials.",
        )

    if os.name == "posix":
        mode = _posix_mode(cred_file)
        if mode != 0o600:
            return CheckResult(
                name="credentials",
                status="warn",
                detail=(
                    f"Credentials file {cred_file} is valid but has mode "
                    f"{oct(mode)}, expected 0o600."
                ),
                hint=f"Run 'chmod 600 {cred_file}'.",
            )
    return CheckResult(
        name="credentials",
        status="ok",
        detail=f"Credentials file {cred_file} is readable and valid.",
    )


async def _check_siakad_tls() -> CheckResult:
    url = settings.siakad_base_url
    try:
        verify = settings.httpx_verify_for(url)
    except OSError as exc:
        return CheckResult(
            name="siakad_tls",
            status="fail",
            detail=f"Invalid TLS configuration for {url}: {exc}",
            hint="Verify LMS_POLINEMA_CA_BUNDLE points to a readable PEM file.",
        )

    if verify is False:
        return CheckResult(
            name="siakad_tls",
            status="fail",
            detail=f"TLS verification is disabled for SIAKAD ({url}).",
            hint="Unset LMS_POLINEMA_HTTP_VERIFY_SSL or set it to true.",
        )

    try:
        async with httpx.AsyncClient(
            verify=verify,
            timeout=min(settings.http_timeout, 10.0),
            follow_redirects=False,
        ) as client:
            resp = await client.get(url)
        return CheckResult(
            name="siakad_tls",
            status="ok",
            detail=f"SIAKAD TLS handshake succeeded ({url}, HTTP {resp.status_code}).",
        )
    except (httpx.HTTPError, OSError) as exc:
        return CheckResult(
            name="siakad_tls",
            status="fail",
            detail=f"SIAKAD TLS/network check failed for {url}: {exc}",
            hint="Check network connectivity or configure LMS_POLINEMA_CA_BUNDLE.",
        )


def _check_session_file_safety(name: str, file_path: Path | None) -> CheckResult | None:
    if file_path is None:
        return None
    if file_path.is_symlink():
        return CheckResult(
            name=name,
            status="fail",
            detail=f"Session file is a symlink: {file_path}",
            hint="Remove the symlink and run 'polms auth'.",
        )
    if file_path.exists() and os.name == "posix":
        mode = _posix_mode(file_path)
        if mode != 0o600:
            return CheckResult(
                name=name,
                status="warn",
                detail=(
                    f"Session file {file_path} has mode {oct(mode)}, expected 0o600."
                ),
                hint=f"Run 'chmod 600 {file_path}'.",
            )
    return None


async def _check_moodle_session(session_mgr: SessionManager) -> CheckResult:
    safety = _check_session_file_safety("moodle_session", settings.moodle_session_file)
    if safety is not None:
        return safety

    stored = session_mgr.load_moodle()
    if not stored:
        return CheckResult(
            name="moodle_session",
            status="warn",
            detail="No Moodle session cookie stored yet.",
            hint="Run 'polms auth' or invoke any read command to auto-refresh.",
        )
    valid = await session_mgr.validate_moodle_async(stored["MoodleSession"])
    if not valid:
        return CheckResult(
            name="moodle_session",
            status="warn",
            detail="Stored Moodle session has expired (auto-refresh will renew it).",
            hint="Run 'polms auth' to refresh immediately.",
        )
    return CheckResult(
        name="moodle_session",
        status="ok",
        detail="Stored Moodle session is active.",
    )


def _check_spada_session(session_mgr: SessionManager) -> CheckResult:
    safety = _check_session_file_safety("spada_session", settings.spada_session_file)
    if safety is not None:
        return safety

    cookie = session_mgr.load_spada_cookie()
    if not cookie:
        return CheckResult(
            name="spada_session",
            status="warn",
            detail="No SPADA session cookie stored yet.",
            hint="Run 'polms auth' or invoke any read command to auto-refresh.",
        )
    return CheckResult(
        name="spada_session",
        status="ok",
        detail="Stored SPADA session cookie is present.",
    )


def _check_mcp_clients() -> CheckResult:
    detected = get_registered_clients()
    if not detected:
        return CheckResult(
            name="mcp_clients",
            status="warn",
            detail="No supported MCP clients detected on this host.",
            hint="Run 'polms setup' to print manual JSON configuration.",
        )
    registered_names = [target.display_name for target, is_reg in detected if is_reg]
    if not registered_names:
        detected_names = ", ".join(target.display_name for target, _ in detected)
        return CheckResult(
            name="mcp_clients",
            status="warn",
            detail=(
                f"Detected clients ({detected_names}) do not have "
                "lms-polinema registered."
            ),
            hint="Run 'polms setup' to register automatically.",
        )
    return CheckResult(
        name="mcp_clients",
        status="ok",
        detail=f"Registered in: {', '.join(registered_names)}.",
    )


async def run_diagnostics(
    *,
    store: CredentialStore | None = None,
    session_mgr: SessionManager | None = None,
) -> list[CheckResult]:
    """Run all diagnostic checks and return structured CheckResult items."""
    cred_store = store or CredentialStore()
    mgr = session_mgr or SessionManager()

    siakad_result, moodle_result = await asyncio.gather(
        _check_siakad_tls(),
        _check_moodle_session(mgr),
    )

    results = [
        _check_session_dir(),
        _check_credentials(cred_store),
        siakad_result,
        moodle_result,
        _check_spada_session(mgr),
        _check_mcp_clients(),
    ]
    return results


def has_failures(results: list[CheckResult]) -> bool:
    """Return True if any required diagnostic check failed."""
    return any(item.status == "fail" for item in results)
