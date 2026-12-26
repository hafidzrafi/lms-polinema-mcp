"""Unit tests for MCP client detection and safe configuration updates."""

import json
import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest

from lms_polinema_mcp.setup_clients import (
    SERVER_KEY,
    apply_client_update,
    build_server_entry,
    detect_clients,
    get_registered_clients,
    is_owned_entry,
    plan_client_update,
    resolve_uvx_command,
)


def test_detect_clients_macos(tmp_path: Path):
    (tmp_path / "Library" / "Application Support" / "Claude").mkdir(parents=True)
    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".gemini" / "config").mkdir(parents=True)

    targets = detect_clients(home=tmp_path, platform_name="darwin")
    by_name = {t.display_name: t for t in targets}

    assert by_name["Claude Desktop"].detected is True
    assert by_name["Claude Code"].detected is False
    assert by_name["Grok Build (Cursor)"].detected is True
    assert by_name["Antigravity CLI"].detected is True


def test_detect_clients_windows_and_linux(tmp_path: Path):
    appdata = tmp_path / "AppData" / "Roaming"
    (appdata / "Claude").mkdir(parents=True)
    win_targets = detect_clients(
        home=tmp_path, platform_name="win32", appdata=str(appdata)
    )
    claude_win = next(t for t in win_targets if t.client_id == "claude-desktop")
    assert claude_win.detected is True
    assert claude_win.config_path == appdata / "Claude" / "claude_desktop_config.json"

    (tmp_path / ".config" / "Claude").mkdir(parents=True)
    linux_targets = detect_clients(home=tmp_path, platform_name="linux")
    claude_linux = next(t for t in linux_targets if t.client_id == "claude-desktop")
    assert claude_linux.detected is True


def test_plan_and_apply_preserves_existing_keys_and_creates_backup(tmp_path: Path):
    cfg = tmp_path / ".cursor" / "mcp.json"
    cfg.parent.mkdir(parents=True)
    original = {
        "theme": "dark",
        "mcpServers": {
            "other-server": {"command": "npx", "args": ["-y", "other"]},
        },
    }
    # Write with UTF-8 BOM to verify BOM tolerance.
    cfg.write_text("\ufeff" + json.dumps(original, indent=2), encoding="utf-8")

    target = next(
        t
        for t in detect_clients(home=tmp_path, platform_name="darwin")
        if t.client_id == "grok-build"
    )
    entry = build_server_entry("/opt/homebrew/bin/uvx")
    plan = plan_client_update(target, entry)
    assert plan.status == "create"

    backup = apply_client_update(plan)
    assert backup is not None
    assert backup.exists()
    if os.name == "posix":
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600

    written = json.loads(cfg.read_text(encoding="utf-8"))
    assert written["theme"] == "dark"
    assert (
        written["mcpServers"]["other-server"] == original["mcpServers"]["other-server"]
    )
    assert written["mcpServers"][SERVER_KEY] == entry

    # Re-planning an identical entry must be an idempotent no-op without backup.
    second_plan = plan_client_update(target, entry)
    assert second_plan.status == "unchanged"
    assert apply_client_update(second_plan) is None


def test_plan_detects_owned_update_vs_foreign_conflict(tmp_path: Path):
    cfg = tmp_path / ".cursor" / "mcp.json"
    cfg.parent.mkdir(parents=True)
    target = next(
        t
        for t in detect_clients(home=tmp_path, platform_name="darwin")
        if t.client_id == "grok-build"
    )
    entry = build_server_entry("/opt/homebrew/bin/uvx")

    # Owned legacy entry
    cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    SERVER_KEY: {
                        "command": "uv",
                        "args": ["run", "lms-polinema-mcp"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    assert plan_client_update(target, entry).status == "update"

    # Unrelated foreign entry
    cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    SERVER_KEY: {"command": "/usr/local/bin/custom-tool", "args": []}
                }
            }
        ),
        encoding="utf-8",
    )
    assert plan_client_update(target, entry).status == "foreign_conflict"


def test_plan_refuses_symlink_and_invalid_json(tmp_path: Path):
    real_cfg = tmp_path / "real.json"
    real_cfg.write_text("{}", encoding="utf-8")
    cursor_dir = tmp_path / ".cursor"
    cursor_dir.mkdir()
    symlink_cfg = cursor_dir / "mcp.json"
    symlink_cfg.symlink_to(real_cfg)

    target = next(
        t
        for t in detect_clients(home=tmp_path, platform_name="darwin")
        if t.client_id == "grok-build"
    )
    entry = build_server_entry("/opt/homebrew/bin/uvx")

    sym_plan = plan_client_update(target, entry)
    assert sym_plan.status == "error"
    assert "symlink" in (sym_plan.error or "").lower()

    symlink_cfg.unlink()
    symlink_cfg.write_text("{not valid json", encoding="utf-8")
    bad_plan = plan_client_update(target, entry)
    assert bad_plan.status == "error"
    assert "Invalid JSON" in (bad_plan.error or "")


def test_resolve_uvx_command_ignores_temp_dir(tmp_path: Path):
    with patch(
        "lms_polinema_mcp.setup_clients.shutil.which",
        return_value="/opt/homebrew/bin/uvx",
    ):
        assert resolve_uvx_command() == "/opt/homebrew/bin/uvx"

    with patch("lms_polinema_mcp.setup_clients.shutil.which", return_value=None):
        assert resolve_uvx_command() == "uvx"

    with (
        patch(
            "lms_polinema_mcp.setup_clients.tempfile.gettempdir",
            return_value=str(tmp_path),
        ),
        patch(
            "lms_polinema_mcp.setup_clients.shutil.which",
            return_value=str(tmp_path / "ephemeral" / "uvx"),
        ),
    ):
        assert resolve_uvx_command() == "uvx"


def test_is_owned_entry():
    assert is_owned_entry({"command": "uvx", "args": ["polms"]}) is True
    assert is_owned_entry({"command": "uvx", "args": ["plms"]}) is True
    assert (
        is_owned_entry({"command": "python", "args": ["-m", "lms_polinema_mcp.server"]})
        is True
    )
    assert is_owned_entry({"command": "node", "args": ["other.js"]}) is False
    assert is_owned_entry({"command": "/opt/plms-tools/bin/run", "args": []}) is False
    assert (
        is_owned_entry(
            {"command": "node", "args": ["--config", "/tmp/my-polms-app.json"]}
        )
        is False
    )
    assert (
        is_owned_entry({"command": "npx", "args": ["-y", "@other-org/polms"]}) is False
    )
    assert (
        is_owned_entry({"command": "docker", "args": ["run", "--name", "polms", "img"]})
        is False
    )
    assert (
        is_owned_entry(
            {"command": "uvx", "args": ["polms@https://evil.example/pkg.whl"]}
        )
        is False
    )
    assert is_owned_entry("invalid") is False


def test_owned_update_preserves_user_env_overrides(tmp_path: Path):
    cfg = tmp_path / ".cursor" / "mcp.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    SERVER_KEY: {
                        "command": "uv",
                        "args": ["run", "lms-polinema-mcp"],
                        "env": {"LMS_POLINEMA_CA_BUNDLE": "/etc/ssl/campus.pem"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    target = next(
        t
        for t in detect_clients(home=tmp_path, platform_name="darwin")
        if t.client_id == "grok-build"
    )
    entry = build_server_entry("/opt/homebrew/bin/uvx")
    plan = plan_client_update(target, entry)
    assert plan.status == "update"
    assert plan.server_entry["env"] == {"LMS_POLINEMA_CA_BUNDLE": "/etc/ssl/campus.pem"}

    apply_client_update(plan)
    written = json.loads(cfg.read_text(encoding="utf-8"))
    assert written["mcpServers"][SERVER_KEY]["env"] == {
        "LMS_POLINEMA_CA_BUNDLE": "/etc/ssl/campus.pem"
    }
    assert plan_client_update(target, entry).status == "unchanged"


def test_get_registered_clients_handles_valid_bom_symlink_and_invalid(tmp_path: Path):
    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".cursor" / "mcp.json").write_text(
        "\ufeff" + json.dumps({"mcpServers": {SERVER_KEY: {"command": "uvx"}}}),
        encoding="utf-8",
    )
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude.json").write_text("{corrupt", encoding="utf-8")

    (tmp_path / ".gemini" / "config").mkdir(parents=True)
    real = tmp_path / "real.json"
    real.write_text(json.dumps({"mcpServers": {SERVER_KEY: {}}}), encoding="utf-8")
    (tmp_path / ".gemini" / "config" / "mcp_config.json").symlink_to(real)

    results = get_registered_clients(home=tmp_path, platform_name="darwin")
    by_id = {t.client_id: reg for t, reg in results}
    assert by_id["grok-build"] is True
    assert by_id["claude-code"] is False
    assert by_id["antigravity"] is False
    assert "claude-desktop" not in by_id


def test_resolve_uvx_command_rejects_relative_path():
    with patch("lms_polinema_mcp.setup_clients.shutil.which", return_value="./uvx"):
        assert resolve_uvx_command() == "uvx"


def test_find_durable_executable_rejects_uvx_archive_cache_and_tmp():
    from lms_polinema_mcp.setup_clients import find_durable_executable

    uvx_cache_bin = "/Users/student/.cache/uv/archive-v0/abc123def/bin/polms"
    with patch(
        "lms_polinema_mcp.setup_clients.shutil.which", return_value=uvx_cache_bin
    ):
        assert find_durable_executable("polms") is None

    with patch(
        "lms_polinema_mcp.setup_clients.shutil.which", return_value="/tmp/polms"
    ):
        assert find_durable_executable("polms") is None


def test_build_server_entry_falls_back_to_polms_when_uvx_missing():
    def fake_which(name: str) -> str | None:
        return "/usr/local/bin/polms" if name == "polms" else None

    with patch("lms_polinema_mcp.setup_clients.shutil.which", side_effect=fake_which):
        assert build_server_entry() == {
            "command": "/usr/local/bin/polms",
            "args": [],
        }

    with patch("lms_polinema_mcp.setup_clients.shutil.which", return_value=None):
        assert build_server_entry() == {"command": "uvx", "args": ["polms"]}


def test_apply_client_update_raises_on_error_plan(tmp_path: Path):
    target = next(
        t
        for t in detect_clients(home=tmp_path, platform_name="darwin")
        if t.client_id == "grok-build"
    )
    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".cursor" / "mcp.json").write_text("{bad", encoding="utf-8")
    plan = plan_client_update(target, build_server_entry("/opt/homebrew/bin/uvx"))
    with pytest.raises(ValueError, match="Invalid JSON"):
        apply_client_update(plan)
