#!/usr/bin/env python3
"""Backward-compatible wrapper for interactive authentication setup."""

import sys

from lms_polinema_mcp.cli import run_auth


def main() -> None:
    """Delegate interactive credential setup to polms auth."""
    print("Deprecated: use 'polms auth' instead of 'auth.py'.", file=sys.stderr)
    code = run_auth()
    if code != 0:
        sys.exit(code)


if __name__ == "__main__":
    main()
