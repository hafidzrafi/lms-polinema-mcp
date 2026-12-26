"""LMS Polinema MCP Server implementation."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TypeVar

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from lms_polinema_mcp import __version__
from lms_polinema_mcp.auth.credentials import CredentialStore
from lms_polinema_mcp.auth.refresh import SessionRefresher
from lms_polinema_mcp.auth.session import SessionManager
from lms_polinema_mcp.cache import TTLCache
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import (
    AuthenticationError,
    CredentialsNotFoundError,
    LMSError,
    SessionExpiredError,
)
from lms_polinema_mcp.models.announcement import AnnouncementsResult
from lms_polinema_mcp.models.assignment import (
    AssignmentDetail,
    AssignmentSummary,
    DeadlineItem,
)
from lms_polinema_mcp.models.course import Course
from lms_polinema_mcp.models.grade import GradeItem
from lms_polinema_mcp.models.material import (
    CourseMaterial,
    DownloadedMaterial,
    MaterialContent,
    ModuleType,
)
from lms_polinema_mcp.models.quiz import QuizDetail, QuizReviewResult, QuizSummary
from lms_polinema_mcp.services.http import create_moodle_client, create_spada_client
from lms_polinema_mcp.services.moodle import MoodleScraper
from lms_polinema_mcp.services.spada import SpadaScraper

logger = logging.getLogger(__name__)

mcp = MCPServer("lms-polinema-mcp", version=__version__)
_READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
_CACHE_WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)

_T = TypeVar("_T")

_session_manager = SessionManager()
_credential_store = CredentialStore()
_refresher = SessionRefresher(_credential_store, _session_manager)
_course_cache: TTLCache[list[Course]] = TTLCache(
    ttl_seconds=settings.course_cache_ttl_seconds
)
_assignment_detail_cache: TTLCache[AssignmentDetail] = TTLCache(
    ttl_seconds=settings.detail_cache_ttl_seconds
)
_quiz_detail_cache: TTLCache[QuizDetail] = TTLCache(
    ttl_seconds=settings.detail_cache_ttl_seconds
)
_refresh_lock: asyncio.Lock | None = None
_refresh_lock_loop: asyncio.AbstractEventLoop | None = None
_refresh_generation = 0


def _get_refresh_lock() -> asyncio.Lock:
    """Return an asyncio.Lock bound to the currently running event loop."""
    global _refresh_lock, _refresh_lock_loop
    loop = asyncio.get_running_loop()
    if _refresh_lock is None or _refresh_lock_loop is not loop:
        _refresh_lock = asyncio.Lock()
        _refresh_lock_loop = loop
    return _refresh_lock


async def _load_active_sessions() -> tuple[str, str] | None:
    """Return active (moodle_session, polimaspada) cookies if valid on disk/cache."""
    try:
        session = await _session_manager.get_valid_session_async()
    except SessionExpiredError:
        return None
    polimaspada = _session_manager.load_spada_cookie()
    if not polimaspada:
        return None
    return session["MoodleSession"], polimaspada


async def _get_authenticated_sessions(force_refresh: bool = False) -> tuple[str, str]:
    """Return active session cookies, auto-refreshing with single-flight locking."""
    global _refresh_generation

    generation_before_wait = _refresh_generation

    if not force_refresh:
        active = await _load_active_sessions()
        if active is not None:
            return active
        logger.info("Session expired or missing. Attempting auto-refresh.")

    async with _get_refresh_lock():
        if _refresh_generation != generation_before_wait:
            active = await _load_active_sessions()
            if active is not None:
                return active

        if not _credential_store.exists():
            raise CredentialsNotFoundError(
                "LMS session expired and no stored credentials found. "
                "Please run 'polms setup' to configure."
            )

        try:
            moodle_session, polimaspada = await _refresher.refresh_async()
        except CredentialsNotFoundError:
            raise
        except AuthenticationError as exc:
            raise AuthenticationError(
                f"Failed to automatically refresh LMS session: {exc}. "
                "Please run 'polms setup' to re-authenticate."
            ) from exc
        except (httpx.HTTPError, LMSError, OSError) as exc:
            raise AuthenticationError(
                f"Error refreshing LMS session ({type(exc).__name__}). "
                "Please run 'polms setup' to re-authenticate."
            ) from exc

        _refresh_generation += 1
        return moodle_session, polimaspada


async def _run_moodle_tool(
    operation: Callable[[MoodleScraper], Awaitable[_T]],
) -> _T:
    """Execute a Moodle scraper coroutine, retrying once after session refresh."""
    moodle_session, _ = await _get_authenticated_sessions()
    async with create_moodle_client(moodle_session) as client:
        try:
            return await operation(
                MoodleScraper(
                    client,
                    assignment_cache=_assignment_detail_cache,
                    quiz_cache=_quiz_detail_cache,
                )
            )
        except SessionExpiredError:
            _session_manager.invalidate_cache()

    moodle_session, _ = await _get_authenticated_sessions(force_refresh=True)
    async with create_moodle_client(moodle_session) as retry_client:
        return await operation(
            MoodleScraper(
                retry_client,
                assignment_cache=_assignment_detail_cache,
                quiz_cache=_quiz_detail_cache,
            )
        )


@mcp.tool(annotations=_READ_ONLY)
async def lms_list_courses() -> list[Course]:
    """Return enrolled academic courses for the current semester from SPADA portal."""
    cached = _course_cache.get("enrolled")
    if cached is not None:
        return cached

    _, polimaspada = await _get_authenticated_sessions()
    courses: list[Course] | None
    async with create_spada_client(polimaspada) as client:
        try:
            courses = await SpadaScraper(client).get_enrolled_courses()
        except SessionExpiredError:
            _session_manager.invalidate_cache()
            courses = None

    if courses is None:
        _, polimaspada = await _get_authenticated_sessions(force_refresh=True)
        async with create_spada_client(polimaspada) as retry_client:
            courses = await SpadaScraper(retry_client).get_enrolled_courses()

    if courses:
        _course_cache.set("enrolled", courses)
    return courses


def _require_positive_id(value: int, name: str) -> int:
    """Validate that an integer Moodle resource identifier is strictly positive."""
    if isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value}.")
    return value


@mcp.tool(annotations=_READ_ONLY)
async def lms_list_assignments(course_id: int | None = None) -> list[AssignmentSummary]:
    """Return all active assignments, optionally filtered by specific course_id."""
    if course_id is not None:
        _require_positive_id(course_id, "course_id")
    courses = await lms_list_courses()
    return await _run_moodle_tool(
        lambda scraper: scraper.get_all_assignments(courses, course_id_filter=course_id)
    )


@mcp.tool(annotations=_READ_ONLY)
async def lms_get_assignment_detail(assignment_id: int) -> AssignmentDetail:
    """Return assignment instructions, attachments, and submission status."""
    _require_positive_id(assignment_id, "assignment_id")
    return await _run_moodle_tool(
        lambda scraper: scraper.get_assignment_detail(assignment_id)
    )


@mcp.tool(annotations=_READ_ONLY)
async def lms_list_materials(course_id: int) -> list[CourseMaterial]:
    """Return course material items for a specific Moodle course_id."""
    _require_positive_id(course_id, "course_id")

    async def _fetch(scraper: MoodleScraper) -> list[CourseMaterial]:
        modules = await scraper.get_course_modules(course_id)
        return [
            m
            for m in modules
            if isinstance(m, CourseMaterial) and m.type in ModuleType.MATERIAL_TYPES
        ]

    return await _run_moodle_tool(_fetch)


@mcp.tool(annotations=_READ_ONLY)
async def lms_check_deadlines() -> list[DeadlineItem]:
    """Return deadline summary for all active assignments across enrolled courses."""
    courses = await lms_list_courses()
    return await _run_moodle_tool(lambda scraper: scraper.get_deadlines(courses))


@mcp.tool(annotations=_READ_ONLY)
async def lms_get_course_grades(course_id: int) -> list[GradeItem]:
    """Return Moodle grade report items for a specific course_id."""
    _require_positive_id(course_id, "course_id")
    return await _run_moodle_tool(lambda scraper: scraper.get_course_grades(course_id))


@mcp.tool(annotations=_READ_ONLY)
async def lms_list_announcements(course_id: int) -> AnnouncementsResult:
    """Return course forum announcements, or status='no_forum' when none exists."""
    _require_positive_id(course_id, "course_id")
    return await _run_moodle_tool(
        lambda scraper: scraper.get_course_announcements(course_id)
    )


@mcp.tool(annotations=_READ_ONLY)
async def lms_list_quizzes(course_id: int | None = None) -> list[QuizSummary]:
    """Return read-only quiz summaries across enrolled courses."""
    if course_id is not None:
        _require_positive_id(course_id, "course_id")
    courses = await lms_list_courses()
    return await _run_moodle_tool(
        lambda scraper: scraper.get_all_quizzes(courses, course_id_filter=course_id)
    )


@mcp.tool(annotations=_READ_ONLY)
async def lms_get_quiz_detail(quiz_id: int) -> QuizDetail:
    """Return read-only quiz metadata and attempt history from mod/quiz/view.php."""
    _require_positive_id(quiz_id, "quiz_id")
    return await _run_moodle_tool(lambda scraper: scraper.get_quiz_detail(quiz_id))


@mcp.tool(annotations=_READ_ONLY)
async def lms_get_quiz_review(
    quiz_id: int, attempt_id: int | None = None
) -> QuizReviewResult:
    """Return quiz review questions when permitted by Moodle's review gate."""
    _require_positive_id(quiz_id, "quiz_id")
    if attempt_id is not None:
        _require_positive_id(attempt_id, "attempt_id")
    return await _run_moodle_tool(
        lambda scraper: scraper.get_quiz_review(quiz_id, attempt_id=attempt_id)
    )


async def download_material_to(
    url: str, dest_dir: str | None = None
) -> DownloadedMaterial:
    """Internal CLI helper allowing an explicit user-chosen output directory."""
    target_dir: Path | None = None
    if dest_dir is not None:
        if not dest_dir.strip():
            raise ValueError("Destination directory cannot be empty or whitespace.")
        target_dir = Path(dest_dir)
    return await _run_moodle_tool(
        lambda scraper: scraper.download_material(url, dest_dir=target_dir)
    )


@mcp.tool(annotations=_CACHE_WRITE)
async def lms_download_material(url: str) -> DownloadedMaterial:
    """Download an original Moodle file into the private 0o600 local cache."""
    return await _run_moodle_tool(
        lambda scraper: scraper.download_material(url, dest_dir=None)
    )


@mcp.tool(annotations=_CACHE_WRITE)
async def lms_read_material(url: str, max_chars: int = 20000) -> MaterialContent:
    """Read text from Moodle page/folder/text material, or cache binary file."""
    return await _run_moodle_tool(
        lambda scraper: scraper.read_material(url, max_chars=max_chars)
    )


def main() -> None:
    """Start MCP stdio server transport."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
