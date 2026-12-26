"""Unit tests for MCP server concurrency, retries, and tool annotations."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from lms_polinema_mcp import __version__, server
from lms_polinema_mcp.exceptions import CredentialsNotFoundError, SessionExpiredError
from lms_polinema_mcp.models.assignment import AssignmentDetail
from lms_polinema_mcp.models.course import Course


@pytest.fixture(autouse=True)
def reset_server_state():
    server._course_cache.clear()
    server._assignment_detail_cache.clear()
    server._quiz_detail_cache.clear()
    server._refresh_generation = 0
    server._refresh_lock = None
    server._refresh_lock_loop = None
    yield
    server._course_cache.clear()
    server._assignment_detail_cache.clear()
    server._quiz_detail_cache.clear()
    server._refresh_generation = 0
    server._refresh_lock = None
    server._refresh_lock_loop = None


@pytest.mark.asyncio
async def test_single_flight_refresh_blocks_waiter_and_runs_once():
    refresh_calls = 0
    refreshed = False
    started = asyncio.Event()
    waiter_checked = asyncio.Event()
    allow_finish = asyncio.Event()

    async def fake_load_active():
        if started.is_set() and not refreshed:
            waiter_checked.set()
        return ("moodle_new", "spada_new") if refreshed else None

    async def fake_refresh() -> tuple[str, str]:
        nonlocal refresh_calls, refreshed
        refresh_calls += 1
        started.set()
        await allow_finish.wait()
        refreshed = True
        return "moodle_new", "spada_new"

    with (
        patch.object(server, "_load_active_sessions", side_effect=fake_load_active),
        patch.object(server._credential_store, "exists", return_value=True),
        patch.object(server._refresher, "refresh_async", side_effect=fake_refresh),
    ):
        t1 = asyncio.create_task(server._get_authenticated_sessions())
        await started.wait()
        t2 = asyncio.create_task(server._get_authenticated_sessions())
        await waiter_checked.wait()
        await asyncio.sleep(0)
        assert not t2.done()
        allow_finish.set()
        results = await asyncio.gather(t1, t2)

    assert refresh_calls == 1
    assert server._refresh_generation == 1
    assert results == [("moodle_new", "spada_new"), ("moodle_new", "spada_new")]


@pytest.mark.asyncio
async def test_concurrent_force_refresh_runs_once():
    refresh_calls = 0
    started = asyncio.Event()
    allow_finish = asyncio.Event()

    async def fake_load_active():
        return ("moodle_fresh", "spada_fresh")

    async def fake_refresh() -> tuple[str, str]:
        nonlocal refresh_calls
        refresh_calls += 1
        started.set()
        await allow_finish.wait()
        return "moodle_fresh", "spada_fresh"

    with (
        patch.object(server, "_load_active_sessions", side_effect=fake_load_active),
        patch.object(server._credential_store, "exists", return_value=True),
        patch.object(server._refresher, "refresh_async", side_effect=fake_refresh),
    ):
        t1 = asyncio.create_task(server._get_authenticated_sessions(force_refresh=True))
        await started.wait()
        t2 = asyncio.create_task(server._get_authenticated_sessions(force_refresh=True))
        await asyncio.sleep(0)
        allow_finish.set()
        results = await asyncio.gather(t1, t2)

    assert refresh_calls == 1
    assert server._refresh_generation == 1
    assert results == [("moodle_fresh", "spada_fresh"), ("moodle_fresh", "spada_fresh")]


@pytest.mark.asyncio
async def test_credentials_not_found_is_not_rewrapped():
    with (
        patch.object(server, "_load_active_sessions", return_value=None),
        patch.object(server._credential_store, "exists", return_value=True),
        patch.object(
            server._refresher,
            "refresh_async",
            side_effect=CredentialsNotFoundError("corrupt"),
        ),
        pytest.raises(CredentialsNotFoundError, match="corrupt"),
    ):
        await server._get_authenticated_sessions()


@pytest.mark.asyncio
async def test_run_moodle_tool_retries_once_on_session_expired():
    expected = AssignmentDetail(
        assignment_id=10,
        title="Task",
        url="https://lmsslc.polinema.ac.id/mod/assign/view.php?id=10",
        description="desc",
    )
    events: list[str] = []

    def _make_client(name: str) -> AsyncMock:
        client = AsyncMock()

        async def _enter():
            events.append(f"enter:{name}")
            return client

        async def _exit(*_args):
            events.append(f"exit:{name}")
            return False

        client.__aenter__.side_effect = _enter
        client.__aexit__.side_effect = _exit
        return client

    attempts = 0

    async def fake_op(_scraper) -> AssignmentDetail:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise SessionExpiredError("expired")
        return expected

    with (
        patch.object(
            server,
            "_get_authenticated_sessions",
            new_callable=AsyncMock,
            side_effect=[("old", "spada"), ("fresh", "spada")],
        ) as mock_auth,
        patch.object(
            server,
            "create_moodle_client",
            side_effect=[_make_client("first"), _make_client("retry")],
        ),
        patch.object(server._session_manager, "invalidate_cache") as mock_invalidate,
    ):
        result = await server._run_moodle_tool(fake_op)

    assert result == expected
    assert attempts == 2
    assert mock_auth.call_count == 2
    assert mock_auth.call_args_list[1].kwargs == {"force_refresh": True}
    mock_invalidate.assert_called_once()
    assert events.index("exit:first") < events.index("enter:retry")


@pytest.mark.asyncio
async def test_all_tools_annotated_read_only():
    tools = await server.mcp.list_tools()
    names = {tool.name for tool in tools}
    assert names == {
        "lms_list_courses",
        "lms_list_assignments",
        "lms_get_assignment_detail",
        "lms_list_materials",
        "lms_check_deadlines",
        "lms_get_course_grades",
        "lms_list_announcements",
        "lms_list_quizzes",
        "lms_get_quiz_detail",
        "lms_get_quiz_review",
        "lms_download_material",
        "lms_read_material",
    }
    cache_write_tools = {"lms_download_material", "lms_read_material"}
    for tool in tools:
        assert tool.annotations is not None
        expected_read_only = tool.name not in cache_write_tools
        assert tool.annotations.read_only_hint is expected_read_only
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.idempotent_hint is True
        assert tool.annotations.open_world_hint is True
        assert not isinstance(tool.annotations, MagicMock)


@pytest.mark.asyncio
async def test_lms_list_courses_closes_first_client_before_retry():
    events: list[str] = []
    expected = [Course(title="PBO", moodle_id=101)]

    def _make_client(name: str) -> AsyncMock:
        client = AsyncMock()

        async def _enter():
            events.append(f"enter:{name}")
            return client

        async def _exit(*_args):
            events.append(f"exit:{name}")
            return False

        client.__aenter__.side_effect = _enter
        client.__aexit__.side_effect = _exit
        return client

    async def _fake_auth(force_refresh: bool = False) -> tuple[str, str]:
        events.append(f"auth:{force_refresh}")
        return ("moodle", "spada")

    scraper_one = AsyncMock()
    scraper_one.get_enrolled_courses.side_effect = SessionExpiredError("expired")
    scraper_two = AsyncMock()
    scraper_two.get_enrolled_courses.return_value = expected

    with (
        patch.object(server, "_get_authenticated_sessions", side_effect=_fake_auth),
        patch.object(
            server,
            "create_spada_client",
            side_effect=[_make_client("first"), _make_client("retry")],
        ),
        patch.object(server, "SpadaScraper", side_effect=[scraper_one, scraper_two]),
        patch.object(server._session_manager, "invalidate_cache") as mock_invalidate,
    ):
        result = await server.lms_list_courses()

    assert result == expected
    mock_invalidate.assert_called_once()
    assert events.index("exit:first") < events.index("auth:True")
    assert events.index("auth:True") < events.index("enter:retry")


@pytest.mark.asyncio
async def test_lms_list_courses_does_not_cache_empty_result():
    client = AsyncMock()
    client.__aenter__.return_value = client
    scraper = AsyncMock()
    scraper.get_enrolled_courses.return_value = []

    with (
        patch.object(
            server,
            "_get_authenticated_sessions",
            new_callable=AsyncMock,
            return_value=("moodle", "spada"),
        ),
        patch.object(server, "create_spada_client", return_value=client),
        patch.object(server, "SpadaScraper", return_value=scraper),
    ):
        result = await server.lms_list_courses()

    assert result == []
    assert server._course_cache.get("enrolled") is None


def test_mcp_server_exposes_package_version():
    assert server.mcp.version == __version__


def test_mcp_read_only_annotations_are_explicit():
    assert server._READ_ONLY.read_only_hint is True
    assert server._READ_ONLY.destructive_hint is False
    assert server._READ_ONLY.idempotent_hint is True
    assert server._READ_ONLY.open_world_hint is True


@pytest.mark.asyncio
async def test_lms_list_materials_filters_to_material_module_types():
    from lms_polinema_mcp.models.assignment import AssignmentSummary
    from lms_polinema_mcp.models.material import CourseMaterial

    modules = [
        CourseMaterial(
            id=1,
            name="Slide",
            type="resource",
            url="https://lmsslc.polinema.ac.id/mod/resource/view.php?id=1",
        ),
        CourseMaterial(
            id=2,
            name="Docs",
            type="folder",
            url="https://lmsslc.polinema.ac.id/mod/folder/view.php?id=2",
        ),
        CourseMaterial(
            id=3,
            name="Ref",
            type="url",
            url="https://lmsslc.polinema.ac.id/mod/url/view.php?id=3",
        ),
        CourseMaterial(
            id=4,
            name="Notes",
            type="page",
            url="https://lmsslc.polinema.ac.id/mod/page/view.php?id=4",
        ),
        CourseMaterial(
            id=5,
            name="UTS",
            type="quiz",
            url="https://lmsslc.polinema.ac.id/mod/quiz/view.php?id=5",
        ),
        CourseMaterial(
            id=6,
            name="Announcements",
            type="forum",
            url="https://lmsslc.polinema.ac.id/mod/forum/view.php?id=6",
        ),
        AssignmentSummary(
            assignment_id=7,
            title="Task",
            course="",
            course_id=10,
            url="https://lmsslc.polinema.ac.id/mod/assign/view.php?id=7",
        ),
    ]

    mock_scraper = AsyncMock()
    mock_scraper.get_course_modules.return_value = modules

    async def fake_run_moodle(op):
        return await op(mock_scraper)

    with patch.object(server, "_run_moodle_tool", side_effect=fake_run_moodle):
        materials = await server.lms_list_materials(course_id=10)

    assert [m.type for m in materials] == ["resource", "folder", "url", "page"]
