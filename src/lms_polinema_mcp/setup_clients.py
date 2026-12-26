"""MCP client detection and safe configuration writer for polms setup."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

SERVER_KEY = "lms-polinema"
SUPPORTED_CLIENTS: tuple[str, ...] = (
    "claude-desktop",
    "claude-code",
    "grok-build",
    "cursor",
    "antigravity",
)

PlanStatus = Literal["create", "update", "unchanged", "foreign_conflict", "error"]


@dataclass(frozen=True, slots=True)
class ClientTarget:
    """Represents a detected MCP client configuration target."""

    client_id: str
    display_name: str
    config_path: Path
    detected: bool


@dataclass(frozen=True, slots=True)
class UpdatePlan:
    """Planned configuration change for a single MCP client."""

    target: ClientTarget
    status: PlanStatus
    server_entry: dict[str, object]
    existing_entry: object | None = None
    updated_payload: dict[str, object] | None = None
    error: str | None = None


def find_durable_executable(name: str) -> str | None:
    """Return a durable absolute path for executable name, or None."""
    found = shutil.which(name)
    if not found:
        return None

    candidate = Path(found)
    if not candidate.is_absolute():
        return None

    try:
        resolved_candidate = candidate.resolve()
    except OSError:
        resolved_candidate = candidate

    if os.name == "nt":
        try:
            resolved_candidate.relative_to(Path.cwd().resolve())
            return None
        except (OSError, ValueError):
            pass

    if "archive-v0" in resolved_candidate.parts or "archive-v0" in candidate.parts:
        return None

    ephemeral_roots = [Path(tempfile.gettempdir())]
    if os.name == "posix":
        ephemeral_roots.extend([Path("/tmp"), Path("/var/tmp"), Path("/dev/shm")])
    for env_var in ("XDG_RUNTIME_DIR", "UV_CACHE_DIR"):
        env_val = os.environ.get(env_var)
        if env_val:
            ephemeral_roots.append(Path(env_val))

    for root in ephemeral_roots:
        try:
            resolved_root = root.resolve()
        except OSError:
            resolved_root = root
        try:
            resolved_candidate.relative_to(resolved_root)
            return None
        except ValueError:
            continue

    return str(candidate)


def resolve_uvx_command() -> str:
    """Return a durable absolute uvx path when available, falling back to 'uvx'.

    Preserves manager aliases (for example Homebrew or ~/.local/bin) without
    resolving symlinks into versioned cellar directories, and ignores ephemeral
    temporary or runtime directories.
    """
    return find_durable_executable("uvx") or "uvx"


def build_server_entry(command: str | None = None) -> dict[str, object]:
    """Build the standard MCP server entry written to client configs.

    Prefers uvx when installed; falls back to a durable polms binary for users
    who installed via pipx/pip without uv, or bare 'uvx' otherwise.
    """
    if command is not None:
        return {"command": command, "args": ["polms"]}

    uvx_path = find_durable_executable("uvx")
    if uvx_path is not None:
        return {"command": uvx_path, "args": ["polms"]}

    polms_path = find_durable_executable("polms")
    if polms_path is not None:
        return {"command": polms_path, "args": []}

    return {"command": "uvx", "args": ["polms"]}


def build_manual_config_snippet(
    command: str | None = None,
    server_entry: dict[str, object] | None = None,
) -> str:
    """Return a formatted manual mcpServers JSON snippet."""
    entry = server_entry if server_entry is not None else build_server_entry(command)
    payload = {"mcpServers": {SERVER_KEY: entry}}
    return json.dumps(payload, indent=2)


def _claude_desktop_path(home: Path, platform_name: str, appdata: str | None) -> Path:
    if platform_name == "darwin":
        return (
            home
            / "Library"
            / "Application Support"
            / "Claude"
            / "claude_desktop_config.json"
        )
    if platform_name == "win32":
        base = Path(appdata) if appdata else (home / "AppData" / "Roaming")
        return base / "Claude" / "claude_desktop_config.json"
    return home / ".config" / "Claude" / "claude_desktop_config.json"


def detect_clients(
    *,
    home: Path | None = None,
    platform_name: str | None = None,
    appdata: str | None = None,
) -> list[ClientTarget]:
    """Return candidate MCP client targets with detection flags."""
    resolved_home = (home or Path.home()).expanduser()
    resolved_platform = platform_name or sys.platform
    resolved_appdata = appdata if appdata is not None else os.environ.get("APPDATA")

    claude_desktop_cfg = _claude_desktop_path(
        resolved_home, resolved_platform, resolved_appdata
    )
    claude_code_cfg = resolved_home / ".claude.json"
    cursor_cfg = resolved_home / ".cursor" / "mcp.json"
    agy_cli_cfg = resolved_home / ".gemini" / "config" / "mcp_config.json"
    agy_desktop_cfg = resolved_home / ".gemini" / "antigravity" / "mcp_config.json"

    targets: list[ClientTarget] = [
        ClientTarget(
            client_id="claude-desktop",
            display_name="Claude Desktop",
            config_path=claude_desktop_cfg,
            detected=claude_desktop_cfg.exists() or claude_desktop_cfg.parent.exists(),
        ),
        ClientTarget(
            client_id="claude-code",
            display_name="Claude Code",
            config_path=claude_code_cfg,
            detected=claude_code_cfg.exists() or (resolved_home / ".claude").exists(),
        ),
        ClientTarget(
            client_id="grok-build",
            display_name="Grok Build (Cursor)",
            config_path=cursor_cfg,
            detected=cursor_cfg.exists() or cursor_cfg.parent.exists(),
        ),
    ]

    agy_cli_detected = agy_cli_cfg.exists() or agy_cli_cfg.parent.exists()
    agy_desktop_detected = agy_desktop_cfg.exists() or agy_desktop_cfg.parent.exists()
    if agy_cli_detected or not agy_desktop_detected:
        targets.append(
            ClientTarget(
                client_id="antigravity",
                display_name="Antigravity CLI",
                config_path=agy_cli_cfg,
                detected=agy_cli_detected,
            )
        )
    if agy_desktop_detected:
        targets.append(
            ClientTarget(
                client_id="antigravity",
                display_name="Antigravity Desktop",
                config_path=agy_desktop_cfg,
                detected=True,
            )
        )

    return targets


_OWNED_NAMES = frozenset({"polms", "plms", "lms-polinema-mcp", "lms_polinema_mcp"})
_PACKAGE_RUNNERS = frozenset({"uvx", "pipx"})
_PYTHON_RUNNERS = frozenset({"python", "python3", "py"})


def _normalize_token(raw: str) -> str:
    """Normalize an executable or package arg token to its bare lowercase name."""
    token = raw.strip().lower()
    if not token:
        return ""
    base = Path(token.replace("\\", "/")).name
    for suffix in (".exe", ".cmd", ".bat", ".py"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    for sep in ("@", "==", ">=", "<=", "~=", "!=", "["):
        if sep in base:
            base = base.split(sep, 1)[0]
    return base


def _is_owned_package_spec(arg: str) -> bool:
    """Return True if arg is a plain PyPI package spec for polms (no URL/scope)."""
    cleaned = arg.strip().lower()
    if (
        not cleaned
        or cleaned.startswith(("-", "@"))
        or "/" in cleaned
        or "\\" in cleaned
    ):
        return False
    if "://" in cleaned or "git+" in cleaned:
        return False
    return _normalize_token(cleaned) in _OWNED_NAMES


def is_owned_entry(entry: object) -> bool:
    """Return True if an existing mcpServers entry appears to belong to polms."""
    if not isinstance(entry, dict):
        return False

    raw_command = entry.get("command")
    if not isinstance(raw_command, str):
        return False
    cmd_name = _normalize_token(raw_command)
    if cmd_name in _OWNED_NAMES:
        return True

    raw_args = entry.get("args", [])
    if not isinstance(raw_args, list) or not all(isinstance(a, str) for a in raw_args):
        return False
    args: list[str] = raw_args

    if cmd_name in _PACKAGE_RUNNERS:
        idx = 0
        while idx < len(args):
            tok = args[idx].strip()
            if tok == "--from" and idx + 1 < len(args):
                if _is_owned_package_spec(args[idx + 1]):
                    return True
                idx += 2
                continue
            if tok.startswith("-"):
                idx += 1
                continue
            return _is_owned_package_spec(tok)
        return False

    if cmd_name == "uv":
        for idx, tok in enumerate(args):
            low = tok.strip().lower()
            if low == "run" and idx + 1 < len(args):
                for sub in args[idx + 1 :]:
                    s_low = sub.strip().lower()
                    if s_low.startswith("-"):
                        continue
                    if s_low in _OWNED_NAMES or _is_owned_package_spec(s_low):
                        return True
        return False

    if cmd_name in _PYTHON_RUNNERS:
        for idx, tok in enumerate(args):
            if tok.strip() == "-m" and idx + 1 < len(args):
                mod = args[idx + 1].strip().lower()
                return mod in ("lms_polinema_mcp.server", "lms_polinema_mcp.cli")
        return False

    return False


def plan_client_update(
    target: ClientTarget, server_entry: dict[str, object]
) -> UpdatePlan:
    """Inspect a client config file and produce a safe non-mutating update plan."""
    path = target.config_path
    if path.is_symlink() or path.parent.is_symlink():
        return UpdatePlan(
            target=target,
            status="error",
            server_entry=server_entry,
            error=f"Refusing to modify symlinked config path: {path}",
        )

    payload: dict[str, object]
    if path.exists():
        try:
            raw_text = path.read_text(encoding="utf-8-sig")
            parsed = json.loads(raw_text) if raw_text.strip() else {}
        except (OSError, json.JSONDecodeError) as exc:
            return UpdatePlan(
                target=target,
                status="error",
                server_entry=server_entry,
                error=f"Invalid JSON in {path}: {exc}",
            )
        if not isinstance(parsed, dict):
            return UpdatePlan(
                target=target,
                status="error",
                server_entry=server_entry,
                error=f"Expected top-level JSON object in {path}.",
            )
        payload = dict(parsed)
    else:
        payload = {}

    raw_servers = payload.get("mcpServers")
    if raw_servers is None:
        servers: dict[str, object] = {}
    elif isinstance(raw_servers, dict):
        servers = dict(raw_servers)
    else:
        return UpdatePlan(
            target=target,
            status="error",
            server_entry=server_entry,
            error=f"Expected 'mcpServers' to be a JSON object in {path}.",
        )

    existing_entry = servers.get(SERVER_KEY)
    if isinstance(existing_entry, dict) and is_owned_entry(existing_entry):
        merged_entry: dict[str, object] = {**existing_entry, **server_entry}
        if existing_entry == merged_entry:
            return UpdatePlan(
                target=target,
                status="unchanged",
                server_entry=merged_entry,
                existing_entry=existing_entry,
                updated_payload=payload,
            )
        servers[SERVER_KEY] = merged_entry
        payload["mcpServers"] = servers
        return UpdatePlan(
            target=target,
            status="update",
            server_entry=merged_entry,
            existing_entry=existing_entry,
            updated_payload=payload,
        )

    if existing_entry == server_entry:
        return UpdatePlan(
            target=target,
            status="unchanged",
            server_entry=server_entry,
            existing_entry=existing_entry,
            updated_payload=payload,
        )

    servers[SERVER_KEY] = server_entry
    payload["mcpServers"] = servers
    status: PlanStatus = "create" if existing_entry is None else "foreign_conflict"

    return UpdatePlan(
        target=target,
        status=status,
        server_entry=server_entry,
        existing_entry=existing_entry,
        updated_payload=payload,
    )


def apply_client_update(plan: UpdatePlan) -> Path | None:
    """Apply an UpdatePlan atomically, creating a timestamped backup when modified.

    Returns the backup file path if an existing file was backed up, else None.
    """
    if plan.status == "unchanged":
        return None
    if plan.status == "error" or plan.updated_payload is None:
        raise ValueError(plan.error or "Cannot apply invalid update plan.")

    path = plan.target.config_path
    if path.is_symlink() or path.parent.is_symlink():
        raise OSError(f"Refusing to write symlinked config path: {path}")

    path.parent.mkdir(parents=True, exist_ok=True)

    backup_path: Path | None = None
    if path.exists():
        read_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        read_fd = os.open(path, read_flags)
        with os.fdopen(read_fd, "rb") as src_handle:
            original_bytes = src_handle.read()

        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        write_flags = (
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        )
        for attempt in range(10):
            suffix = "" if attempt == 0 else f".{attempt}"
            candidate_backup = path.with_name(f"{path.name}.polms.{stamp}{suffix}.bak")
            try:
                backup_fd = os.open(candidate_backup, write_flags, 0o600)
                backup_path = candidate_backup
                break
            except FileExistsError:
                continue
        else:
            raise OSError(f"Unable to allocate unique backup file for {path}")

        with os.fdopen(backup_fd, "wb") as backup_handle:
            if os.name == "posix":
                os.fchmod(backup_handle.fileno(), 0o600)
            backup_handle.write(original_bytes)
            backup_handle.flush()
            os.fsync(backup_handle.fileno())

    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(plan.updated_payload, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise

    return backup_path


def get_registered_clients(
    *,
    home: Path | None = None,
    platform_name: str | None = None,
    appdata: str | None = None,
) -> list[tuple[ClientTarget, bool]]:
    """Return detected clients and whether SERVER_KEY is registered in each."""
    results: list[tuple[ClientTarget, bool]] = []
    for target in detect_clients(
        home=home, platform_name=platform_name, appdata=appdata
    ):
        if not target.detected:
            continue
        registered = False
        if target.config_path.exists() and not target.config_path.is_symlink():
            try:
                raw = target.config_path.read_text(encoding="utf-8-sig")
                data = json.loads(raw) if raw.strip() else {}
                servers = data.get("mcpServers") if isinstance(data, dict) else None
                registered = isinstance(servers, dict) and SERVER_KEY in servers
            except (OSError, json.JSONDecodeError):
                registered = False
        results.append((target, registered))
    return results
