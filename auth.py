#!/usr/bin/env python3
"""Interactive setup script for LMS Polinema MCP credentials and session."""

import getpass
import sys

import httpx

from lms_polinema_mcp.auth.credentials import CredentialStore
from lms_polinema_mcp.auth.refresh import SessionRefresher
from lms_polinema_mcp.auth.session import SessionManager
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import AuthenticationError, LMSError


def main() -> None:
    """Run interactive setup to store credentials and perform initial login."""
    print(f"LMS {settings.institution_name} MCP - Setup and Authentication")

    store = CredentialStore()
    session_mgr = SessionManager()

    try:
        if store.exists():
            response = (
                input("Existing credentials found. Re-authenticate? [y/N]: ")
                .strip()
                .lower()
            )
            if response != "y":
                print("Operation canceled.")
                return

        nim = input("Enter NIM     : ").strip()
        if not nim:
            print("Error: NIM cannot be empty.")
            sys.exit(1)

        password = getpass.getpass("Enter Password: ").strip()
        if not password:
            print("Error: Password cannot be empty.")
            sys.exit(1)
    except KeyboardInterrupt:
        print("\nOperation canceled.")
        sys.exit(130)

    store.save(nim, password)
    print("Credentials stored.")
    print("Starting authentication via HTTP client...")

    refresher = SessionRefresher(store, session_mgr)
    try:
        refresher.refresh()
        print(f"Authentication successful. Session saved to {settings.session_dir}")
    except AuthenticationError as exc:
        print(f"Authentication failed: {exc}")
        sys.exit(1)
    except (LMSError, httpx.HTTPError, OSError) as exc:
        print(f"Error occurred during authentication: {exc}")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nAuthentication canceled.")
        sys.exit(130)


if __name__ == "__main__":
    main()
