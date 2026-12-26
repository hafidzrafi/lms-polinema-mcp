"""Unit tests for polms CLI entrypoint, help, typo suggestions, and subcommands."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from lms_polinema_mcp import __version__, cli, doctor, server
from lms_polinema_mcp.exceptions import AuthenticationError
from lms_polinema_mcp.models.assignment import (
    AssignmentDetail,
    AssignmentSummary,
    Attachment,
    DeadlineItem,
)
from lms_polinema_mcp.models.course import Course
from lms_polinema_mcp.models.material import CourseMaterial
from lms_polinema_mcp.setup_clients import SERVER_KEY, detect_clients


def test_cli_no_args_starts_mcp_server():
    with patch.object(server, "main") as mock_serve:
        cli.main([])
    mock_serve.assert_called_once()


def test_cli_serve_starts_mcp_server():
    with patch.object(server, "main") as mock_serve:
        cli.main(["serve"])
    mock_serve.assert_called_once()


def test_cli_version_flag(capsys):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--version"])
    assert exc_info.value.code == 0
    assert f"polms {__version__}" in capsys.readouterr().out


def test_cli_help_flag(capsys):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--help"])
    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "polms setup" in out
    assert "polms doctor" in out


def test_cli_unknown_command_suggests_close_match(capsys):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["cours"])
    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "Did you mean 'courses'?" in err


def test_cli_courses_json_and_text(capsys):
    courses = [
        Course(
            title="PBO",
            moodle_id=101,
            moodle_url="https://lmsslc.polinema.ac.id/course/view.php?id=101",
        ),
        Course(title="Agama", moodle_id=None, moodle_url=None),
    ]
    with patch.object(
        server, "lms_list_courses", new_callable=AsyncMock, return_value=courses
    ):
        cli.main(["courses", "--json"])
        data = json.loads(capsys.readouterr().out)
        assert len(data) == 2
        assert data[0]["title"] == "PBO"

        cli.main(["courses"])
        text = capsys.readouterr().out
        assert "101  PBO" in text
        assert "-  Agama" in text


def test_cli_assignments_with_course_filter(capsys):
    items = [
        AssignmentSummary(
            assignment_id=50,
            title="Jobsheet 1",
            course="PBO",
            course_id=101,
            url="https://lmsslc.polinema.ac.id/mod/assign/view.php?id=50",
        )
    ]
    with patch.object(
        server, "lms_list_assignments", new_callable=AsyncMock, return_value=items
    ) as mock_fn:
        cli.main(["assignments", "--course-id", "101", "--json"])
    mock_fn.assert_awaited_once_with(course_id=101)
    data = json.loads(capsys.readouterr().out)
    assert data[0]["assignment_id"] == 50


def test_cli_assignment_detail_text_and_json(capsys):
    detail = AssignmentDetail(
        assignment_id=50,
        title="Jobsheet 1",
        url="https://lmsslc.polinema.ac.id/mod/assign/view.php?id=50",
        description="Submit PDF",
        attachments=[
            Attachment(
                filename="guide.pdf", url="https://lmsslc.polinema.ac.id/guide.pdf"
            )
        ],
        submission_status="No attempt",
        grading_status="Not graded",
        due_date="Friday, 1 Jan 2027",
    )
    with patch.object(
        server, "lms_get_assignment_detail", new_callable=AsyncMock, return_value=detail
    ):
        cli.main(["assignment", "50"])
        out = capsys.readouterr().out
        assert "Jobsheet 1" in out
        assert "guide.pdf" in out

        cli.main(["assignment", "50", "--json"])
        data = json.loads(capsys.readouterr().out)
        assert data["assignment_id"] == 50


def test_cli_materials_and_deadlines(capsys):
    materials = [
        CourseMaterial(
            id=1,
            name="Slide 1",
            type="resource",
            url="https://lmsslc.polinema.ac.id/mod/resource/view.php?id=1",
        )
    ]
    deadlines = [
        DeadlineItem(
            course="PBO",
            title="Jobsheet 1",
            due_date="Friday",
            submission_status="No attempt",
            url="https://lmsslc.polinema.ac.id/mod/assign/view.php?id=50",
        )
    ]
    with patch.object(
        server, "lms_list_materials", new_callable=AsyncMock, return_value=materials
    ):
        cli.main(["materials", "101"])
        assert "[resource] Slide 1" in capsys.readouterr().out

    with patch.object(
        server, "lms_check_deadlines", new_callable=AsyncMock, return_value=deadlines
    ):
        cli.main(["deadlines"])
        assert "[No attempt] PBO - Jobsheet 1 (Friday)" in capsys.readouterr().out


def test_cli_lms_error_exits_with_code_1(capsys):
    with (
        patch.object(
            server,
            "lms_list_courses",
            new_callable=AsyncMock,
            side_effect=AuthenticationError("bad login"),
        ),
        pytest.raises(SystemExit) as exc_info,
    ):
        cli.main(["courses"])
    assert exc_info.value.code == 1
    assert "bad login" in capsys.readouterr().err


def test_cli_broken_pipe_exits_141():
    with (
        patch.object(
            server,
            "lms_list_courses",
            new_callable=AsyncMock,
            side_effect=BrokenPipeError(),
        ),
        pytest.raises(SystemExit) as exc_info,
    ):
        cli.main(["courses"])
    assert exc_info.value.code == 141


def test_cli_doctor_json_exit_code(capsys):
    ok_results = [
        doctor.CheckResult(name="credentials", status="ok", detail="valid"),
        doctor.CheckResult(
            name="moodle_session",
            status="warn",
            detail="expired",
            hint="Run 'polms auth'",
        ),
    ]
    with patch.object(
        cli, "run_diagnostics", new_callable=AsyncMock, return_value=ok_results
    ):
        cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 2
    assert payload[0]["status"] == "ok"
    assert payload[1]["hint"] == "Run 'polms auth'"

    fail_results = [
        doctor.CheckResult(name="credentials", status="fail", detail="missing"),
    ]
    with (
        patch.object(
            cli, "run_diagnostics", new_callable=AsyncMock, return_value=fail_results
        ),
        pytest.raises(SystemExit) as exc_info,
    ):
        cli.main(["doctor", "--json"])
    assert exc_info.value.code == 1


def test_run_setup_dry_run_does_not_write(tmp_path: Path, capsys):
    cursor_dir = tmp_path / ".cursor"
    cursor_dir.mkdir()
    cfg = cursor_dir / "mcp.json"

    with (
        patch(
            "lms_polinema_mcp.cli.detect_clients",
            return_value=detect_clients(home=tmp_path, platform_name="darwin"),
        ),
        patch(
            "lms_polinema_mcp.cli.build_server_entry",
            return_value={"command": "/opt/homebrew/bin/uvx", "args": ["polms"]},
        ),
    ):
        code = cli.run_setup(dry_run=True, skip_auth=True, client_filter="cursor")

    assert code == 0
    assert not cfg.exists()
    out = capsys.readouterr().out
    assert "Dry run complete" in out


def test_run_setup_interactive_paths_and_conflicts(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_offer_global_install", lambda: 0)
    with (
        patch(
            "lms_polinema_mcp.cli.detect_clients",
            return_value=detect_clients(home=tmp_path, platform_name="darwin"),
        ),
        patch(
            "lms_polinema_mcp.cli.build_server_entry",
            return_value={"command": "/opt/homebrew/bin/uvx", "args": ["polms"]},
        ),
    ):
        assert cli.run_setup(dry_run=False, skip_auth=True) == 0
    assert "No supported MCP clients detected" in capsys.readouterr().out

    with patch.object(cli, "run_auth", return_value=1):
        assert cli.run_setup(dry_run=False, skip_auth=False) == 1

    cursor_dir = tmp_path / ".cursor"
    cursor_dir.mkdir()
    cfg = cursor_dir / "mcp.json"
    cfg.write_text(
        json.dumps(
            {"mcpServers": {SERVER_KEY: {"command": "/usr/bin/foreign", "args": []}}}
        ),
        encoding="utf-8",
    )
    with (
        patch(
            "lms_polinema_mcp.cli.detect_clients",
            return_value=detect_clients(home=tmp_path, platform_name="darwin"),
        ),
        patch(
            "lms_polinema_mcp.cli.build_server_entry",
            return_value={"command": "/opt/homebrew/bin/uvx", "args": ["polms"]},
        ),
        patch("builtins.input", side_effect=["y", "n"]),
    ):
        assert cli.run_setup(dry_run=False, skip_auth=True, client_filter="cursor") == 0
    out = capsys.readouterr().out
    assert "Skipped Grok Build (Cursor)" in out
    assert "Restart your MCP client" not in out

    with (
        patch(
            "lms_polinema_mcp.cli.detect_clients",
            return_value=detect_clients(home=tmp_path, platform_name="darwin"),
        ),
        patch(
            "lms_polinema_mcp.cli.build_server_entry",
            return_value={"command": "/opt/homebrew/bin/uvx", "args": ["polms"]},
        ),
        patch("builtins.input", return_value="n"),
    ):
        assert cli.run_setup(dry_run=False, skip_auth=True, client_filter="cursor") == 0

    with (
        patch(
            "lms_polinema_mcp.cli.detect_clients",
            return_value=detect_clients(home=tmp_path, platform_name="darwin"),
        ),
        patch(
            "lms_polinema_mcp.cli.build_server_entry",
            return_value={"command": "/opt/homebrew/bin/uvx", "args": ["polms"]},
        ),
        patch("builtins.input", side_effect=EOFError),
    ):
        assert cli.run_setup(dry_run=False, skip_auth=True, client_filter="cursor") == 1

    with (
        patch(
            "lms_polinema_mcp.cli.detect_clients",
            return_value=detect_clients(home=tmp_path, platform_name="darwin"),
        ),
        patch(
            "lms_polinema_mcp.cli.build_server_entry",
            return_value={"command": "/opt/homebrew/bin/uvx", "args": ["polms"]},
        ),
        patch("builtins.input", side_effect=KeyboardInterrupt),
    ):
        assert (
            cli.run_setup(dry_run=False, skip_auth=True, client_filter="cursor") == 130
        )

    with (
        patch(
            "lms_polinema_mcp.cli.detect_clients",
            return_value=detect_clients(home=tmp_path, platform_name="darwin"),
        ),
        patch(
            "lms_polinema_mcp.cli.build_server_entry",
            return_value={"command": "/opt/homebrew/bin/uvx", "args": ["polms"]},
        ),
        patch("builtins.input", side_effect=["y", "y"]),
    ):
        cli.main(["setup", "--skip-auth", "--client", "cursor"])
    written = json.loads(cfg.read_text(encoding="utf-8"))
    assert written["mcpServers"][SERVER_KEY]["args"] == ["polms"]


def test_offer_global_install_skips_when_polms_on_path_or_uv_missing():
    with (
        patch.object(
            cli,
            "find_durable_executable",
            side_effect=lambda name: (
                "/usr/local/bin/polms" if name == "polms" else "/usr/local/bin/uv"
            ),
        ),
        patch("builtins.input") as mock_input,
        patch("lms_polinema_mcp.cli.subprocess.run") as mock_run,
    ):
        assert cli._offer_global_install() == 0
    mock_input.assert_not_called()
    mock_run.assert_not_called()

    with (
        patch.object(cli, "find_durable_executable", return_value=None),
        patch("builtins.input") as mock_input,
        patch("lms_polinema_mcp.cli.subprocess.run") as mock_run,
    ):
        assert cli._offer_global_install() == 0
    mock_input.assert_not_called()
    mock_run.assert_not_called()


def test_offer_global_install_runs_uv_tool_install_and_handles_edge_cases(capsys):
    def fake_which(name: str) -> str | None:
        return "/Users/test/.local/bin/uv" if name == "uv" else None

    with (
        patch.object(cli, "find_durable_executable", side_effect=fake_which),
        patch("builtins.input", return_value="y"),
        patch("lms_polinema_mcp.cli.subprocess.run") as mock_run,
    ):
        mock_run.return_value.returncode = 0
        assert cli._offer_global_install() == 0
    mock_run.assert_called_once_with(
        ["/Users/test/.local/bin/uv", "tool", "install", "--upgrade", "polms"],
        check=False,
    )

    with (
        patch.object(cli, "find_durable_executable", side_effect=fake_which),
        patch("builtins.input", return_value="n"),
        patch("lms_polinema_mcp.cli.subprocess.run") as mock_run,
    ):
        assert cli._offer_global_install() == 0
    mock_run.assert_not_called()

    with (
        patch.object(cli, "find_durable_executable", side_effect=fake_which),
        patch("builtins.input", return_value="y"),
        patch("lms_polinema_mcp.cli.subprocess.run") as mock_run,
    ):
        mock_run.return_value.returncode = 2
        assert cli._offer_global_install() == 0
    err = capsys.readouterr().err
    assert "Warning:" in err
    assert "status 2" in err

    with (
        patch.object(cli, "find_durable_executable", side_effect=fake_which),
        patch("builtins.input", return_value="y"),
        patch(
            "lms_polinema_mcp.cli.subprocess.run",
            side_effect=OSError("exec format error"),
        ),
    ):
        assert cli._offer_global_install() == 0
    assert "exec format error" in capsys.readouterr().err

    with (
        patch.object(cli, "find_durable_executable", side_effect=fake_which),
        patch("builtins.input", return_value="y"),
        patch("lms_polinema_mcp.cli.subprocess.run", side_effect=KeyboardInterrupt),
    ):
        assert cli._offer_global_install() == 130
    assert "Setup canceled." in capsys.readouterr().out

    with (
        patch.object(cli, "find_durable_executable", side_effect=fake_which),
        patch("builtins.input", side_effect=EOFError),
        patch("lms_polinema_mcp.cli.subprocess.run") as mock_run,
    ):
        assert cli._offer_global_install() == 1
    mock_run.assert_not_called()
    assert "Input stream closed" in capsys.readouterr().err

    with (
        patch.object(cli, "find_durable_executable", side_effect=fake_which),
        patch("builtins.input", side_effect=KeyboardInterrupt),
        patch("lms_polinema_mcp.cli.subprocess.run") as mock_run,
    ):
        assert cli._offer_global_install() == 130
    mock_run.assert_not_called()
    assert "Setup canceled." in capsys.readouterr().out


def test_run_setup_dry_run_never_offers_global_install(tmp_path: Path):
    (tmp_path / ".cursor").mkdir()
    with (
        patch(
            "lms_polinema_mcp.cli.detect_clients",
            return_value=detect_clients(home=tmp_path, platform_name="darwin"),
        ),
        patch(
            "lms_polinema_mcp.cli.build_server_entry",
            return_value={"command": "/opt/homebrew/bin/uvx", "args": ["polms"]},
        ),
        patch.object(cli, "_offer_global_install") as mock_offer,
    ):
        assert cli.run_setup(dry_run=True, skip_auth=True, client_filter="cursor") == 0
    mock_offer.assert_not_called()


def test_run_setup_propagates_global_install_exit_code(tmp_path: Path):
    with (
        patch(
            "lms_polinema_mcp.cli.detect_clients",
            return_value=detect_clients(home=tmp_path, platform_name="darwin"),
        ),
        patch(
            "lms_polinema_mcp.cli.build_server_entry",
            return_value={"command": "/opt/homebrew/bin/uvx", "args": ["polms"]},
        ),
        patch.object(cli, "_offer_global_install", return_value=130) as mock_offer,
    ):
        assert cli.run_setup(dry_run=False, skip_auth=True) == 130
    mock_offer.assert_called_once()
