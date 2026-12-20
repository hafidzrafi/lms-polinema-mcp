"""Credential storage manager for SIAKAD authentication."""

import json

from lms_polinema_mcp.auth.storage import atomic_write_json
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import CredentialsNotFoundError


class CredentialStore:
    """Manages persistent SIAKAD user credentials for automated session refresh."""

    def save(self, nim: str, password: str) -> None:
        """Atomically write credentials to disk with POSIX 0o600 permissions."""
        if not settings.credentials_file:
            raise ValueError("Credentials file path is not configured.")

        atomic_write_json(settings.credentials_file, {"nim": nim, "password": password})

    def load(self) -> tuple[str, str]:
        """Return stored (nim, password) or raise CredentialsNotFoundError."""
        cred_file = settings.credentials_file
        if cred_file is None:
            raise CredentialsNotFoundError(
                "No stored credentials found. Run 'uv run auth.py' to configure."
            )
        if cred_file.is_symlink():
            raise CredentialsNotFoundError("Refusing to read symlinked credentials.")
        if not cred_file.exists():
            raise CredentialsNotFoundError(
                "No stored credentials found. Run 'uv run auth.py' to configure."
            )

        try:
            data = json.loads(cred_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CredentialsNotFoundError(
                f"Failed to read credentials: {exc}"
            ) from exc

        if not isinstance(data, dict):
            raise CredentialsNotFoundError(
                "Credentials file must contain a JSON object."
            )

        nim = data.get("nim")
        password = data.get("password")
        if (
            not isinstance(nim, str)
            or not nim
            or not isinstance(password, str)
            or not password
        ):
            raise CredentialsNotFoundError(
                "Credentials file must contain non-empty string 'nim' and 'password'."
            )
        return nim, password

    def exists(self) -> bool:
        """Return True if a non-symlink credential file exists on disk."""
        cred_file = settings.credentials_file
        return bool(
            cred_file is not None and not cred_file.is_symlink() and cred_file.exists()
        )

    def delete(self) -> None:
        """Remove stored credentials from disk."""
        cred_file = settings.credentials_file
        if cred_file and not cred_file.is_symlink():
            cred_file.unlink(missing_ok=True)
