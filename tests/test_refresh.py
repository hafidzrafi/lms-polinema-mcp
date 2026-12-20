"""Unit tests for pure HTTP SessionRefresher."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from lms_polinema_mcp.auth.credentials import CredentialStore
from lms_polinema_mcp.auth.refresh import SessionRefresher
from lms_polinema_mcp.auth.session import SessionManager
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import AuthenticationError


@pytest.fixture
def mock_credential_store():
    store = MagicMock(spec=CredentialStore)
    store.load.return_value = ("000000000000", "secret_pass")
    return store


@pytest.fixture
def mock_session_manager():
    return MagicMock(spec=SessionManager)


def _make_client_factory(siakad_client: AsyncMock, lms_client: AsyncMock):
    created_kwargs: list[dict[str, object]] = []
    clients = [siakad_client, lms_client]

    def _factory(**kwargs: object) -> AsyncMock:
        created_kwargs.append(kwargs)
        client = clients.pop(0)
        client.__aenter__.return_value = client
        return client

    return _factory, created_kwargs


@pytest.mark.asyncio
async def test_refresh_async_success(mock_credential_store, mock_session_manager):
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login.json.return_value = {"output": "ok"}
    siakad_client.post.return_value = resp_post_login
    siakad_client.cookies = {"polinema_sso": "sso_token_123"}

    lms_client = AsyncMock()
    resp_slc = MagicMock(
        spec=httpx.Response, status_code=200, url="https://slc.polinema.ac.id/spada/"
    )
    spada_html = """
    <html>
        <div class="gallery_grid_item" title="PBO">
            <a href="https://lmsslc.polinema.ac.id/course/view.php?id=13430">Link</a>
        </div>
    </html>
    """
    resp_spada = MagicMock(spec=httpx.Response, status_code=200, text=spada_html)
    resp_bridge = MagicMock(spec=httpx.Response, status_code=200)
    lms_client.get.side_effect = [resp_slc, resp_spada, resp_bridge]
    lms_client.cookies = {
        "POLIMASPADA": "spada_token_456",
        "MoodleSession": "moodle_token_789",
    }

    factory, created_kwargs = _make_client_factory(siakad_client, lms_client)
    with patch("httpx.AsyncClient", side_effect=factory):
        moodle, spada = await refresher.refresh_async()

    assert moodle == "moodle_token_789"
    assert spada == "spada_token_456"
    # SIAKAD client verifies TLS; SLC/Moodle client follows allowlist.
    assert created_kwargs[0]["verify"] is True
    assert created_kwargs[1]["verify"] is False
    assert lms_client.get.call_args_list[0][0][0] == settings.slc_origin
    assert (
        lms_client.get.call_args_list[2][0][0]
        == "https://lmsslc.polinema.ac.id/course/view.php?id=13430"
    )
    mock_session_manager.save_moodle.assert_called_once_with("moodle_token_789")
    mock_session_manager.save_spada.assert_called_once_with("spada_token_456")
    mock_session_manager.invalidate_cache.assert_not_called()


@pytest.mark.asyncio
async def test_refresh_async_rejects_spoofed_bridge_url(
    mock_credential_store, mock_session_manager
):
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login.json.return_value = {"output": "ok"}
    siakad_client.post.return_value = resp_post_login
    siakad_client.cookies = {"polinema_sso": "sso_token_123"}

    lms_client = AsyncMock()
    resp_slc = MagicMock(spec=httpx.Response, status_code=200)
    spoof_html = (
        '<html><a href="https://evil.example/?x=lmsslc.polinema.ac.id">Bad</a></html>'
    )
    resp_spada = MagicMock(spec=httpx.Response, status_code=200, text=spoof_html)
    resp_bridge = MagicMock(spec=httpx.Response, status_code=200)
    lms_client.get.side_effect = [resp_slc, resp_spada, resp_bridge]
    lms_client.cookies = {
        "POLIMASPADA": "spada_token_456",
        "MoodleSession": "moodle_token_789",
    }

    factory, _ = _make_client_factory(siakad_client, lms_client)
    with patch("httpx.AsyncClient", side_effect=factory):
        await refresher.refresh_async()

    assert lms_client.get.call_args_list[2][0][0] == f"{settings.moodle_base_url}/my/"


@pytest.mark.asyncio
async def test_refresh_async_fallback_to_moodle_my(
    mock_credential_store, mock_session_manager
):
    """When SPADA has zero course bridge links, refresher falls back to /my/."""
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login.json.return_value = {"output": "ok"}
    siakad_client.post.return_value = resp_post_login
    siakad_client.cookies = {"polinema_sso": "sso_token_123"}

    lms_client = AsyncMock()
    resp_slc = MagicMock(spec=httpx.Response, status_code=200)
    resp_spada = MagicMock(
        spec=httpx.Response,
        status_code=200,
        text="<html><body>No courses</body></html>",
    )
    resp_bridge = MagicMock(spec=httpx.Response, status_code=200)
    lms_client.get.side_effect = [resp_slc, resp_spada, resp_bridge]
    lms_client.cookies = {
        "POLIMASPADA": "spada_token_456",
        "MoodleSession": "moodle_token_789",
    }

    factory, _ = _make_client_factory(siakad_client, lms_client)
    with patch("httpx.AsyncClient", side_effect=factory):
        moodle, spada = await refresher.refresh_async()

    assert moodle == "moodle_token_789"
    assert spada == "spada_token_456"
    assert lms_client.get.call_args_list[2][0][0] == f"{settings.moodle_base_url}/my/"


@pytest.mark.asyncio
async def test_refresh_async_invalid_credentials(
    mock_credential_store, mock_session_manager
):
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post = MagicMock(spec=httpx.Response, status_code=200)
    resp_post.json.return_value = {"output": "Username atau password salah"}
    siakad_client.post.return_value = resp_post
    siakad_client.cookies = {}
    siakad_client.__aenter__.return_value = siakad_client

    with (
        patch("httpx.AsyncClient", return_value=siakad_client),
        pytest.raises(AuthenticationError, match="SIAKAD login failed"),
    ):
        await refresher.refresh_async()


@pytest.mark.asyncio
async def test_refresh_async_non_json_response(
    mock_credential_store, mock_session_manager
):
    """Non-JSON HTTP 200 login response raises AuthenticationError."""
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post = MagicMock(
        spec=httpx.Response, status_code=200, text="<html>Maintenance Page</html>"
    )
    resp_post.json.side_effect = ValueError("Invalid JSON")
    siakad_client.post.return_value = resp_post
    siakad_client.__aenter__.return_value = siakad_client

    with (
        patch("httpx.AsyncClient", return_value=siakad_client),
        pytest.raises(AuthenticationError, match=r"non-JSON response \(status 200\)"),
    ):
        await refresher.refresh_async()


@pytest.mark.asyncio
async def test_refresh_async_http_status_error(
    mock_credential_store, mock_session_manager
):
    """HTTP 500 on login POST raises AuthenticationError."""
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    mock_err_resp = MagicMock(spec=httpx.Response, status_code=500)
    resp_post = MagicMock(spec=httpx.Response, status_code=500)
    resp_post.raise_for_status.side_effect = httpx.HTTPStatusError(
        "500 Internal Server Error",
        request=MagicMock(spec=httpx.Request),
        response=mock_err_resp,
    )
    siakad_client.post.return_value = resp_post
    siakad_client.__aenter__.return_value = siakad_client

    with (
        patch("httpx.AsyncClient", return_value=siakad_client),
        pytest.raises(AuthenticationError, match="SIAKAD login POST returned HTTP 500"),
    ):
        await refresher.refresh_async()


@pytest.mark.asyncio
async def test_refresh_async_network_error(mock_credential_store, mock_session_manager):
    """Network failure during login POST raises AuthenticationError."""
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    siakad_client.post.side_effect = httpx.ConnectError("Connection refused")
    siakad_client.__aenter__.return_value = siakad_client

    with (
        patch("httpx.AsyncClient", return_value=siakad_client),
        pytest.raises(
            AuthenticationError, match="Network error during SIAKAD login POST"
        ),
    ):
        await refresher.refresh_async()


@pytest.mark.asyncio
async def test_refresh_async_missing_spada_cookie(
    mock_credential_store, mock_session_manager
):
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login.json.return_value = {"output": "ok"}
    siakad_client.post.return_value = resp_post_login
    siakad_client.cookies = {"polinema_sso": "token"}

    lms_client = AsyncMock()
    lms_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    lms_client.cookies = {}

    factory, _ = _make_client_factory(siakad_client, lms_client)
    with (
        patch("httpx.AsyncClient", side_effect=factory),
        pytest.raises(AuthenticationError, match="did not issue POLIMASPADA"),
    ):
        await refresher.refresh_async()


@pytest.mark.asyncio
async def test_refresh_async_missing_moodle_cookie(
    mock_credential_store, mock_session_manager
):
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login.json.return_value = {"output": "ok"}
    siakad_client.post.return_value = resp_post_login
    siakad_client.cookies = {"polinema_sso": "token"}

    lms_client = AsyncMock()
    resp_slc = MagicMock(spec=httpx.Response, status_code=200)
    resp_spada = MagicMock(spec=httpx.Response, status_code=200, text="<html></html>")
    resp_bridge = MagicMock(spec=httpx.Response, status_code=200)
    lms_client.get.side_effect = [resp_slc, resp_spada, resp_bridge]
    lms_client.cookies = {"POLIMASPADA": "spada_val"}

    factory, _ = _make_client_factory(siakad_client, lms_client)
    with (
        patch("httpx.AsyncClient", side_effect=factory),
        pytest.raises(AuthenticationError, match="did not issue MoodleSession"),
    ):
        await refresher.refresh_async()


def test_refresh_sync_wrapper(mock_credential_store, mock_session_manager):
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)
    with patch.object(refresher, "refresh_async", new_callable=AsyncMock) as mock_async:
        mock_async.return_value = ("moodle_123", "spada_456")
        res = refresher.refresh()
        assert res == ("moodle_123", "spada_456")
        mock_async.assert_called_once()


@pytest.mark.asyncio
async def test_refresh_async_preserves_only_sso_cookies(
    mock_credential_store, mock_session_manager
):
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_cookies = httpx.Cookies()
    siakad_cookies.set("polinema_sso", "sso_val", domain=".polinema.ac.id")
    siakad_cookies.set("siakad_sess", "sess_val", domain=".polinema.ac.id")
    siakad_cookies.set("unrelated_cookie", "drop_me", domain=".polinema.ac.id")

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login.json.return_value = {"output": "ok"}
    siakad_client.post.return_value = resp_post_login
    siakad_client.cookies = siakad_cookies

    lms_client = AsyncMock()
    resp_slc = MagicMock(spec=httpx.Response, status_code=200)
    resp_spada = MagicMock(spec=httpx.Response, status_code=200, text="<html></html>")
    resp_bridge = MagicMock(spec=httpx.Response, status_code=200)
    lms_client.get.side_effect = [resp_slc, resp_spada, resp_bridge]
    lms_client.cookies = {
        "POLIMASPADA": "spada_val",
        "MoodleSession": "moodle_val",
    }

    factory, created_kwargs = _make_client_factory(siakad_client, lms_client)
    with patch("httpx.AsyncClient", side_effect=factory):
        await refresher.refresh_async()

    passed_cookies = created_kwargs[1]["cookies"]
    assert isinstance(passed_cookies, httpx.Cookies)
    assert passed_cookies.get("polinema_sso", domain=".polinema.ac.id") == "sso_val"
    assert passed_cookies.get("siakad_sess", domain=".polinema.ac.id") == "sess_val"
    assert passed_cookies.get("unrelated_cookie", domain=".polinema.ac.id") is None


@pytest.mark.asyncio
async def test_refresh_async_rejects_moodle_login_redirect(
    mock_credential_store, mock_session_manager
):
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login.json.return_value = {"output": "ok"}
    siakad_client.post.return_value = resp_post_login
    siakad_client.cookies = {"polinema_sso": "sso_token_123"}

    lms_client = AsyncMock()
    resp_slc = MagicMock(spec=httpx.Response, status_code=200)
    resp_spada = MagicMock(spec=httpx.Response, status_code=200, text="<html></html>")
    resp_bridge = MagicMock(
        spec=httpx.Response,
        status_code=200,
        url=httpx.URL("https://lmsslc.polinema.ac.id/login/index.php"),
        text="<html>Login</html>",
    )
    lms_client.get.side_effect = [resp_slc, resp_spada, resp_bridge]
    lms_client.cookies = {
        "POLIMASPADA": "spada_val",
        "MoodleSession": "guest_cookie",
    }

    factory, _ = _make_client_factory(siakad_client, lms_client)
    with (
        patch("httpx.AsyncClient", side_effect=factory),
        pytest.raises(AuthenticationError, match="redirected to login"),
    ):
        await refresher.refresh_async()

    mock_session_manager.save_moodle.assert_not_called()
    mock_session_manager.save_spada.assert_not_called()


@pytest.mark.asyncio
async def test_refresh_async_reuses_lms_client_when_ca_bundle_set(
    mock_credential_store, mock_session_manager, monkeypatch, tmp_path
):
    """Ensure SSLContext identity inequality never forces a 3rd cookie-less client."""
    monkeypatch.setattr(settings, "ca_bundle", tmp_path / "ca.pem")
    monkeypatch.setattr(settings, "http_verify_ssl", None)
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login.json.return_value = {"output": "ok"}
    siakad_client.post.return_value = resp_post_login
    siakad_client.cookies = {"polinema_sso": "sso_token_123"}

    lms_client = AsyncMock()
    resp_slc = MagicMock(spec=httpx.Response, status_code=200)
    resp_spada = MagicMock(spec=httpx.Response, status_code=200, text="<html></html>")
    resp_bridge = MagicMock(
        spec=httpx.Response,
        status_code=200,
        url=httpx.URL("https://lmsslc.polinema.ac.id/my/"),
        text="<html>Dashboard</html>",
    )
    lms_client.get.side_effect = [resp_slc, resp_spada, resp_bridge]
    lms_client.cookies = {
        "POLIMASPADA": "spada_val",
        "MoodleSession": "moodle_val",
    }

    factory, created_kwargs = _make_client_factory(siakad_client, lms_client)
    with (
        patch("lms_polinema_mcp.config.ssl.create_default_context") as mock_ssl,
        patch("httpx.AsyncClient", side_effect=factory),
    ):
        mock_ssl.side_effect = [object(), object()]
        moodle, spada = await refresher.refresh_async()

    assert len(created_kwargs) == 2
    assert moodle == "moodle_val"
    assert spada == "spada_val"


@pytest.mark.asyncio
async def test_refresh_async_split_tls_creates_third_moodle_client(
    mock_credential_store, mock_session_manager, monkeypatch
):
    """When SLC and Moodle have different TLS policies, use a 3rd Moodle client."""
    monkeypatch.setattr(settings, "insecure_ssl_hosts", ("slc.polinema.ac.id",))
    monkeypatch.setattr(settings, "http_verify_ssl", None)
    monkeypatch.setattr(settings, "ca_bundle", None)
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)

    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login = MagicMock(spec=httpx.Response, status_code=200)
    resp_post_login.json.return_value = {"output": "ok"}
    siakad_client.post.return_value = resp_post_login
    siakad_client.cookies = {"polinema_sso": "sso_token"}

    lms_client = AsyncMock()
    resp_slc = MagicMock(spec=httpx.Response, status_code=200)
    resp_spada = MagicMock(spec=httpx.Response, status_code=200, text="<html></html>")
    lms_client.get.side_effect = [resp_slc, resp_spada]
    lms_client.cookies = {"POLIMASPADA": "spada_val"}

    moodle_client = AsyncMock()
    moodle_client.get.return_value = MagicMock(
        spec=httpx.Response,
        status_code=200,
        url=httpx.URL("https://lmsslc.polinema.ac.id/my/"),
        text="<html>Dashboard</html>",
    )
    moodle_client.cookies = {"MoodleSession": "moodle_val"}

    created_kwargs: list[dict[str, object]] = []
    clients = [siakad_client, lms_client, moodle_client]

    def _factory(**kwargs: object) -> AsyncMock:
        created_kwargs.append(kwargs)
        client = clients.pop(0)
        client.__aenter__.return_value = client
        return client

    with patch("httpx.AsyncClient", side_effect=_factory):
        moodle, spada = await refresher.refresh_async(credentials=("999", "inline_pw"))

    mock_credential_store.load.assert_not_called()
    assert [c["verify"] for c in created_kwargs] == [True, False, True]
    assert moodle == "moodle_val"
    assert spada == "spada_val"


@pytest.mark.asyncio
async def test_refresh_async_handles_cookie_conflict(
    mock_credential_store, mock_session_manager
):
    refresher = SessionRefresher(mock_credential_store, mock_session_manager)
    siakad_client = AsyncMock()
    siakad_client.get.return_value = MagicMock(spec=httpx.Response, status_code=200)
    resp_post = MagicMock(spec=httpx.Response, status_code=200)
    resp_post.json.return_value = {"output": "ok"}
    siakad_client.post.return_value = resp_post
    siakad_client.cookies = MagicMock()
    siakad_client.cookies.get.side_effect = httpx.CookieConflict("duplicate")
    siakad_client.__aenter__.return_value = siakad_client

    with (
        patch("httpx.AsyncClient", return_value=siakad_client),
        pytest.raises(AuthenticationError, match="Conflicting cookies"),
    ):
        await refresher.refresh_async()
