"""Unit tests for backward-compatible auth.py wrapper and polms auth."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from lms_polinema_mcp import cli
from lms_polinema_mcp.exceptions import AuthenticationError


def _load_auth_module():
    auth_path = Path(__file__).resolve().parent.parent / "auth.py"
    spec = importlib.util.spec_from_file_location("auth_script", auth_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_auth_does_not_save_credentials_when_login_fails():
    auth = _load_auth_module()
    mock_store = MagicMock()
    mock_store.exists.return_value = False
    mock_refresher = MagicMock()
    mock_refresher.refresh.side_effect = AuthenticationError("invalid credentials")

    with (
        patch.object(cli, "CredentialStore", return_value=mock_store),
        patch.object(cli, "SessionManager", return_value=MagicMock()),
        patch.object(cli, "SessionRefresher", return_value=mock_refresher),
        patch("builtins.input", return_value="000000000000"),
        patch("getpass.getpass", return_value="wrong_pw"),
        pytest.raises(SystemExit) as exc_info,
    ):
        auth.main()

    assert exc_info.value.code == 1
    mock_refresher.refresh.assert_called_once_with(
        credentials=("000000000000", "wrong_pw")
    )
    mock_store.save.assert_not_called()


def test_auth_saves_credentials_only_after_login_succeeds():
    auth = _load_auth_module()
    mock_store = MagicMock()
    mock_store.exists.return_value = False
    mock_refresher = MagicMock()
    mock_refresher.refresh.return_value = ("moodle", "spada")

    with (
        patch.object(cli, "CredentialStore", return_value=mock_store),
        patch.object(cli, "SessionManager", return_value=MagicMock()),
        patch.object(cli, "SessionRefresher", return_value=mock_refresher),
        patch("builtins.input", return_value="000000000000"),
        patch("getpass.getpass", return_value="good_pw"),
    ):
        auth.main()

    mock_refresher.refresh.assert_called_once_with(
        credentials=("000000000000", "good_pw")
    )
    mock_store.save.assert_called_once_with("000000000000", "good_pw")


def test_run_auth_cancel_empty_and_eof_paths():
    mock_store = MagicMock()
    mock_store.exists.return_value = True

    with (
        patch.object(cli, "CredentialStore", return_value=mock_store),
        patch.object(cli, "SessionManager", return_value=MagicMock()),
        patch("builtins.input", return_value="n"),
    ):
        assert cli.run_auth() == 0

    mock_store.exists.return_value = False
    with (
        patch.object(cli, "CredentialStore", return_value=mock_store),
        patch.object(cli, "SessionManager", return_value=MagicMock()),
        patch("builtins.input", return_value=""),
    ):
        assert cli.run_auth() == 1

    with (
        patch.object(cli, "CredentialStore", return_value=mock_store),
        patch.object(cli, "SessionManager", return_value=MagicMock()),
        patch("builtins.input", side_effect=EOFError),
    ):
        assert cli.run_auth() == 1

    with (
        patch.object(cli, "CredentialStore", return_value=mock_store),
        patch.object(cli, "SessionManager", return_value=MagicMock()),
        patch("builtins.input", side_effect=KeyboardInterrupt),
    ):
        assert cli.run_auth() == 130


def test_auth_wrapper_emits_deprecation_warning_to_stderr(capsys):
    auth = _load_auth_module()
    with patch.object(auth, "run_auth", return_value=0):
        auth.main()

    captured = capsys.readouterr()
    assert "Deprecated: use 'polms auth' instead of 'auth.py'." in captured.err
    assert "Deprecated" not in captured.out

    with (
        patch.object(auth, "run_auth", return_value=130),
        pytest.raises(SystemExit) as exc_info,
    ):
        auth.main()
    assert exc_info.value.code == 130
    assert (
        "Deprecated: use 'polms auth' instead of 'auth.py'." in capsys.readouterr().err
    )


def test_run_auth_prompts_specify_siakad():
    mock_store = MagicMock()
    mock_store.exists.return_value = False
    mock_refresher = MagicMock()
    mock_refresher.refresh.return_value = ("moodle", "spada")

    with (
        patch.object(cli, "CredentialStore", return_value=mock_store),
        patch.object(cli, "SessionManager", return_value=MagicMock()),
        patch.object(cli, "SessionRefresher", return_value=mock_refresher),
        patch("builtins.input", return_value="000000000000") as mock_input,
        patch("getpass.getpass", return_value="good_pw") as mock_getpass,
    ):
        assert cli.run_auth() == 0

    mock_input.assert_called_once_with("Enter SIAKAD NIM     : ")
    mock_getpass.assert_called_once_with("Enter SIAKAD Password: ")
