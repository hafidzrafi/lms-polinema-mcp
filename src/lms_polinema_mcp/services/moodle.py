"""HTML parser and scraper for Moodle LMS courses and assignments."""

import asyncio
import contextlib
import hashlib
import logging
import os
import posixpath
import re
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup, Tag

from lms_polinema_mcp.auth.session import is_moodle_login_response
from lms_polinema_mcp.auth.storage import ensure_private_dir
from lms_polinema_mcp.cache import TTLCache
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import ParseError, SessionExpiredError
from lms_polinema_mcp.models.announcement import AnnouncementItem, AnnouncementsResult
from lms_polinema_mcp.models.assignment import (
    AssignmentDetail,
    AssignmentSummary,
    Attachment,
    DeadlineItem,
)
from lms_polinema_mcp.models.course import Course
from lms_polinema_mcp.models.grade import GradeItem
from lms_polinema_mcp.models.material import (
    CourseMaterial,
    DownloadedMaterial,
    FolderFileItem,
    MaterialContent,
    ModuleType,
)
from lms_polinema_mcp.models.quiz import (
    QuizAttempt,
    QuizDetail,
    QuizQuestionReview,
    QuizReviewResult,
    QuizSummary,
    ReviewState,
)

logger = logging.getLogger(__name__)

_MOD_TYPE_SUFFIX_RE = re.compile(
    r"\s+(Assignment|File|Folder|Quiz|URL|Page|Forum)$", re.IGNORECASE
)
_SUBMISSION_TABLE_FIELDS = {
    "submission status": "submission_status",
    "grading status": "grading_status",
    "due date": "due_date",
    "time remaining": "time_remaining",
    "last modified": "last_modified",
}


def _extract_id_param(href: str) -> int | None:
    values = parse_qs(urlparse(href).query).get("id")
    if values and values[0].isdigit():
        return int(values[0])
    return None


def _is_valid_moodle_module_url(href: str) -> bool:
    """Return True if href is an HTTPS /mod/ link on the configured Moodle host."""
    return settings.is_valid_moodle_url(href) and "/mod/" in urlparse(href).path


def _is_safe_http_url(href: str) -> bool:
    """Return True for http/https attachment links (reject javascript/data/file)."""
    parsed = urlparse(href)
    return parsed.scheme in ("http", "https") and bool(parsed.hostname)


_MAX_HTML_WRAPPER_BYTES = 2 * 1024 * 1024
_MAX_READ_CHARS = 200_000
_MAX_REDIRECT_HOPS = 5
_MAX_HTML_WRAPPER_HOPS = 3
_MATERIAL_PATH_PREFIXES = (
    "/mod/resource/",
    "/mod/folder/",
    "/mod/page/",
    "/pluginfile.php/",
)
_ANNOUNCEMENT_FORUM_NAMES = ("announcements", "announcement", "pengumuman", "news")


def _select_best_grade(grades: list[str]) -> str | None:
    """Return the highest numeric grade string, falling back to the last entry."""
    valid = [g.strip() for g in grades if g and g.strip() != "-"]
    if not valid:
        return None
    best_val: float | None = None
    best_str: str | None = None
    for raw in valid:
        m = re.search(r"-?\d+(?:\.\d+)?", raw.replace(",", "."))
        if m:
            val = float(m.group(0))
            if best_val is None or val > best_val:
                best_val = val
                best_str = raw
    return best_str if best_str is not None else valid[-1]


def _is_login_html(final_url: str, raw_html: str) -> bool:
    """Match the same strict Moodle login page markers as is_moodle_login_response."""
    if urlparse(final_url).path.endswith("/login/index.php"):
        return True
    return "login/index.php" in raw_html and (
        'id="login"' in raw_html or "id='login'" in raw_html or "loginform" in raw_html
    )


def _sanitize_filename(raw: str) -> str:
    """Return a safe single-segment filename stripped of path traversal."""
    cleaned = unquote(raw).replace("\\", "/")
    name = Path(cleaned).name.strip().strip(".")
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name)
    return name or "material.bin"


def _extract_filename(headers: httpx.Headers, url: str) -> str:
    """Extract a safe filename from Content-Disposition or URL path."""
    disp = headers.get("content-disposition", "")
    if disp:
        star = re.search(r"filename\*\s*=\s*(?:UTF-8'')?([^;\r\n]+)", disp, re.I)
        if star:
            return _sanitize_filename(star.group(1).strip().strip('"'))
        plain = re.search(r'filename\s*=\s*"?([^";\r\n]+)"?', disp, re.I)
        if plain:
            return _sanitize_filename(plain.group(1))
    path_name = Path(urlparse(url).path).name
    return _sanitize_filename(path_name) if path_name else "material.bin"


class MoodleScraper:
    """Scrapes module, assignment, and submission data from Moodle LMS pages."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        assignment_cache: TTLCache[AssignmentDetail] | None = None,
        quiz_cache: TTLCache[QuizDetail] | None = None,
    ) -> None:
        self.client = client
        self._assignment_cache = assignment_cache
        self._quiz_cache = quiz_cache

    async def get_course_modules(
        self, course_id: int
    ) -> list[CourseMaterial | AssignmentSummary]:
        """Fetch all activity modules and assignments for a single course page.

        Returns a list of CourseMaterial items or AssignmentSummary items.
        """
        url = f"{settings.moodle_base_url}/course/view.php?id={course_id}"
        try:
            resp = await self.client.get(url)
            resp.raise_for_status()
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise ParseError(
                f"Failed to fetch course modules for course {course_id}: {exc}"
            ) from exc

        if is_moodle_login_response(resp):
            raise SessionExpiredError("Moodle session expired during course fetch.")

        soup = BeautifulSoup(resp.text, "html.parser")
        items: list[CourseMaterial | AssignmentSummary] = []
        seen_urls: set[str] = set()

        for a_tag in soup.find_all("a", href=re.compile(r"/mod/")):
            raw_href = a_tag.get("href")
            if not isinstance(raw_href, str):
                continue
            href = raw_href.strip()
            if not _is_valid_moodle_module_url(href) or href in seen_urls:
                continue
            seen_urls.add(href)

            inst = a_tag.find(class_="instancename")
            raw_name = inst.text.strip() if inst else a_tag.get_text(strip=True)
            clean_name = _MOD_TYPE_SUFFIX_RE.sub("", raw_name).strip() or raw_name

            mod_type = urlparse(href).path.split("/mod/")[1].split("/")[0]
            mod_id = _extract_id_param(href)

            if mod_type == "assign" and mod_id is not None:
                items.append(
                    AssignmentSummary(
                        assignment_id=mod_id,
                        title=clean_name,
                        course="",
                        course_id=course_id,
                        url=href,
                    )
                )
            else:
                items.append(
                    CourseMaterial(
                        id=mod_id,
                        name=clean_name,
                        type=mod_type,
                        url=href,
                    )
                )

        return items

    async def get_assignment_detail(self, assignment_id: int) -> AssignmentDetail:
        """Fetch complete assignment instructions and submission table."""
        cache_key = str(assignment_id)
        if self._assignment_cache is not None:
            cached = self._assignment_cache.get(cache_key)
            if cached is not None:
                return cached

        url = f"{settings.moodle_base_url}/mod/assign/view.php?id={assignment_id}"
        try:
            resp = await self.client.get(url)
            resp.raise_for_status()
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise ParseError(
                f"Failed to fetch assignment page {assignment_id}: {exc}"
            ) from exc

        if is_moodle_login_response(resp):
            raise SessionExpiredError(
                "Moodle session expired during assignment detail fetch."
            )

        soup = BeautifulSoup(resp.text, "html.parser")

        title_elem = (
            soup.select_one("#region-main h2")
            or soup.select_one('[role="main"] h2')
            or soup.select_one(".page-header-headings h1")
            or soup.find("h2")
            or soup.find("h3")
        )
        title = title_elem.text.strip() if title_elem else "Assignment"

        intro = soup.find(id="intro")
        description = intro.get_text(separator="\n", strip=True) if intro else ""

        attachments: list[Attachment] = []
        if intro:
            for a_link in intro.find_all("a", href=True):
                raw_href = a_link.get("href")
                filename = a_link.get_text(strip=True)
                if (
                    filename
                    and isinstance(raw_href, str)
                    and _is_safe_http_url(raw_href.strip())
                ):
                    attachments.append(
                        Attachment(filename=filename, url=raw_href.strip())
                    )

        fields: dict[str, str | None] = {
            "submission_status": "Unknown",
            "grading_status": "Unknown",
            "due_date": None,
            "time_remaining": None,
            "last_modified": None,
        }

        table = soup.select_one(
            ".submissionstatustable table.generaltable"
        ) or soup.find("table", class_="generaltable")
        if table:
            for row in table.find_all("tr"):
                th = row.find("th")
                td = row.find("td")
                if th and td:
                    header = th.text.strip().lower()
                    val = td.text.strip()
                    for key_substr, field_key in _SUBMISSION_TABLE_FIELDS.items():
                        if key_substr in header:
                            fields[field_key] = val
                            break

        detail = AssignmentDetail(
            assignment_id=assignment_id,
            title=title,
            url=url,
            description=description,
            attachments=attachments,
            submission_status=fields["submission_status"] or "Unknown",
            grading_status=fields["grading_status"] or "Unknown",
            due_date=fields["due_date"],
            time_remaining=fields["time_remaining"],
            last_modified=fields["last_modified"],
        )
        if self._assignment_cache is not None:
            self._assignment_cache.set(cache_key, detail)
        return detail

    async def get_all_assignments(
        self, courses: list[Course], course_id_filter: int | None = None
    ) -> list[AssignmentSummary]:
        """Concurrently fetch assignment summaries across all active courses."""
        targets = [c for c in courses if c.moodle_id is not None]
        if course_id_filter is not None:
            targets = [c for c in targets if c.moodle_id == course_id_filter]

        if not targets:
            return []

        sem = asyncio.Semaphore(5)

        async def _fetch_course_assignments(course: Course) -> list[AssignmentSummary]:
            if course.moodle_id is None:
                return []
            try:
                async with sem:
                    modules = await self.get_course_modules(course.moodle_id)
            except ParseError as exc:
                logger.warning(
                    "Skipping assignments for course %d due to fetch error: %s",
                    course.moodle_id,
                    exc,
                )
                return []
            return [
                item.model_copy(update={"course": course.title})
                for item in modules
                if isinstance(item, AssignmentSummary)
            ]

        tasks = [asyncio.create_task(_fetch_course_assignments(c)) for c in targets]
        try:
            results = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        all_assignments: list[AssignmentSummary] = []
        for subset in results:
            all_assignments.extend(subset)

        return all_assignments

    async def get_deadlines(self, courses: list[Course]) -> list[DeadlineItem]:
        """Concurrently fetch deadlines for assignments and quizzes across courses."""
        targets = [c for c in courses if c.moodle_id is not None]
        if not targets:
            return []

        sem = asyncio.Semaphore(5)

        async def _fetch_course_items(
            course: Course,
        ) -> tuple[list[AssignmentSummary], list[tuple[Course, CourseMaterial]]]:
            if course.moodle_id is None:
                return [], []
            try:
                async with sem:
                    modules = await self.get_course_modules(course.moodle_id)
            except ParseError as exc:
                logger.warning(
                    "Skipping deadlines for course %d due to fetch error: %s",
                    course.moodle_id,
                    exc,
                )
                return [], []
            assigns = [
                item.model_copy(update={"course": course.title})
                for item in modules
                if isinstance(item, AssignmentSummary)
            ]
            quizzes = [
                (course, item)
                for item in modules
                if isinstance(item, CourseMaterial)
                and item.type == ModuleType.QUIZ
                and item.id is not None
            ]
            return assigns, quizzes

        mod_tasks = [asyncio.create_task(_fetch_course_items(c)) for c in targets]
        try:
            mod_results = await asyncio.gather(*mod_tasks)
        except BaseException:
            for task in mod_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*mod_tasks, return_exceptions=True)
            raise

        assignments: list[AssignmentSummary] = []
        quiz_refs: list[tuple[Course, CourseMaterial]] = []
        for a_list, q_list in mod_results:
            assignments.extend(a_list)
            quiz_refs.extend(q_list)

        if not assignments and not quiz_refs:
            return []

        async def _fetch_assign_deadline(summary: AssignmentSummary) -> DeadlineItem:
            try:
                async with sem:
                    detail = await self.get_assignment_detail(summary.assignment_id)
                return DeadlineItem(
                    course=summary.course,
                    title=summary.title,
                    item_type="assignment",
                    due_date=detail.due_date,
                    time_remaining=detail.time_remaining,
                    submission_status=detail.submission_status,
                    url=summary.url,
                )
            except ParseError as exc:
                logger.warning(
                    "Failed to fetch detail for deadline %d: %s",
                    summary.assignment_id,
                    exc,
                )
                return DeadlineItem(
                    course=summary.course,
                    title=summary.title,
                    item_type="assignment",
                    due_date=None,
                    time_remaining=None,
                    submission_status="Unknown",
                    url=summary.url,
                )

        async def _fetch_quiz_deadline(
            course: Course, mat: CourseMaterial
        ) -> DeadlineItem:
            assert mat.id is not None
            try:
                async with sem:
                    qdetail = await self.get_quiz_detail(mat.id)
                status = (
                    qdetail.attempts[-1].state if qdetail.attempts else "No attempt"
                )
                return DeadlineItem(
                    course=course.title,
                    title=qdetail.title,
                    item_type="quiz",
                    due_date=qdetail.closes_at,
                    time_remaining=None,
                    submission_status=status,
                    url=mat.url,
                )
            except ParseError as exc:
                logger.warning(
                    "Failed to fetch detail for quiz deadline %d: %s",
                    mat.id,
                    exc,
                )
                return DeadlineItem(
                    course=course.title,
                    title=mat.name,
                    item_type="quiz",
                    due_date=None,
                    time_remaining=None,
                    submission_status="Unknown",
                    url=mat.url,
                )

        tasks: list[asyncio.Task[DeadlineItem]] = [
            *(asyncio.create_task(_fetch_assign_deadline(a)) for a in assignments),
            *(asyncio.create_task(_fetch_quiz_deadline(c, m)) for c, m in quiz_refs),
        ]
        try:
            deadlines = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return list(deadlines)

    async def get_course_grades(self, course_id: int) -> list[GradeItem]:
        """Fetch and parse Moodle user grade report rows for a single course."""
        url = f"{settings.moodle_base_url}/grade/report/user/index.php?id={course_id}"
        try:
            resp = await self.client.get(url)
            resp.raise_for_status()
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise ParseError(
                f"Failed to fetch course grades for course {course_id}: {exc}"
            ) from exc

        if is_moodle_login_response(resp):
            raise SessionExpiredError("Moodle session expired during grades fetch.")

        soup = BeautifulSoup(resp.text, "html.parser")
        table = soup.select_one("table.user-grade")
        if table is None:
            return []

        items: list[GradeItem] = []
        for row in table.select("tbody tr"):
            grade_cell = row.select_one("td.column-grade")
            name_cell = row.select_one("th.column-itemname") or row.select_one(
                "td.column-itemname"
            )
            if grade_cell is None or name_cell is None:
                continue

            item_name = name_cell.get_text(" ", strip=True)
            if not item_name:
                continue

            name_classes = set(name_cell.get("class") or [])
            is_total = (
                "baggt" in name_classes
                or "baggb" in name_classes
                or "course total" in item_name.lower()
                or item_name.lower() == "total"
            )

            def _cell_text(
                selector: str, default: str = "", target_row: Tag = row
            ) -> str:
                cell = target_row.select_one(selector)
                return cell.get_text(" ", strip=True) if cell is not None else default

            items.append(
                GradeItem(
                    item_name=item_name,
                    weight=_cell_text("td.column-weight"),
                    grade=grade_cell.get_text(" ", strip=True) or "-",
                    range=_cell_text("td.column-range"),
                    percentage=_cell_text("td.column-percentage") or "-",
                    feedback=_cell_text("td.column-feedback"),
                    contribution=_cell_text("td.column-contributiontocoursetotal"),
                    is_total=is_total,
                )
            )

        return items

    async def get_course_announcements(self, course_id: int) -> AnnouncementsResult:
        """Fetch announcements from a course's Moodle forum, or report no_forum."""
        modules = await self.get_course_modules(course_id)
        forums = [
            m
            for m in modules
            if isinstance(m, CourseMaterial) and m.type == ModuleType.FORUM
        ]
        if not forums:
            return AnnouncementsResult(
                course_id=course_id, status="no_forum", announcements=[]
            )

        chosen_forum = next(
            (
                f
                for f in forums
                if any(k in f.name.lower() for k in _ANNOUNCEMENT_FORUM_NAMES)
            ),
            forums[0],
        )
        forum_url = chosen_forum.url
        try:
            resp = await self.client.get(forum_url)
            resp.raise_for_status()
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise ParseError(
                f"Failed to fetch forum page for course {course_id}: {exc}"
            ) from exc

        if is_moodle_login_response(resp):
            raise SessionExpiredError("Moodle session expired during forum fetch.")

        soup = BeautifulSoup(resp.text, "html.parser")
        discussions: list[tuple[int | None, str, str, str | None, str]] = []
        seen_urls: set[str] = set()

        for row in soup.select(
            "table.forumheaderlist tbody tr, table.discussion-list tbody tr"
        ):
            link = row.select_one('a[href*="mod/forum/discuss.php"]')
            if link is None:
                continue
            raw_href = link.get("href")
            if not isinstance(raw_href, str):
                continue
            href = raw_href.strip()
            if not settings.is_valid_moodle_url(href) or href in seen_urls:
                continue
            seen_urls.add(href)

            title = link.get_text(" ", strip=True) or "Announcement"
            author_el = row.select_one("td.author")
            author = author_el.get_text(" ", strip=True) if author_el else ""
            time_el = row.select_one("td.lastpost time") or row.select_one(
                "td.lastpost"
            )
            posted_at = time_el.get_text(" ", strip=True) if time_el else None

            d_vals = parse_qs(urlparse(href).query).get("d")
            disc_id = int(d_vals[0]) if d_vals and d_vals[0].isdigit() else None
            discussions.append((disc_id, title, author, posted_at, href))

        if not discussions:
            return AnnouncementsResult(
                course_id=course_id, status="ok", announcements=[]
            )

        sem = asyncio.Semaphore(5)

        async def _fetch_post(
            entry: tuple[int | None, str, str, str | None, str],
        ) -> AnnouncementItem:
            disc_id, title, author, posted_at, href = entry
            body = ""
            try:
                async with sem:
                    post_resp = await self.client.get(href)
                    post_resp.raise_for_status()
                if is_moodle_login_response(post_resp):
                    raise SessionExpiredError(
                        "Moodle session expired during announcement fetch."
                    )
                post_soup = BeautifulSoup(post_resp.text, "html.parser")
                first_post = post_soup.select_one(".forumpost") or post_soup.select_one(
                    '[data-region="post"]'
                )
                if first_post is not None:
                    body_el = first_post.select_one(
                        ".posting"
                    ) or first_post.select_one(".post-content-container")
                    if body_el is not None:
                        body = body_el.get_text(separator="\n", strip=True)
                    t_el = first_post.select_one("time")
                    if t_el is not None:
                        first_time = t_el.get_text(" ", strip=True)
                        if first_time:
                            posted_at = first_time
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                logger.warning("Failed to fetch announcement %s: %s", href, exc)

            return AnnouncementItem(
                discussion_id=disc_id,
                title=title,
                author=author,
                posted_at=posted_at,
                url=href,
                body=body,
            )

        tasks = [asyncio.create_task(_fetch_post(d)) for d in discussions]
        try:
            items = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

        return AnnouncementsResult(
            course_id=course_id, status="ok", announcements=list(items)
        )

    @staticmethod
    def _parse_quiz_info(
        soup: BeautifulSoup,
    ) -> tuple[str | None, str | None, str | None, str | None]:
        """Extract open/close times, time limit, and attempts from .quizinfo."""
        opens_at: str | None = None
        closes_at: str | None = None
        time_limit: str | None = None
        attempts_allowed: str | None = None

        info = soup.select_one(".quizinfo")
        if info is None:
            return opens_at, closes_at, time_limit, attempts_allowed

        open_markers = ("opened at ", "opened on ", "will open on ", "opens on ")
        close_markers = ("closed on ", "will close on ", "closes on ", "will close at ")
        for p_tag in info.find_all("p"):
            line = p_tag.get_text(" ", strip=True)
            lower = line.lower()
            if lower.startswith("attempts allowed:"):
                attempts_allowed = line.split(":", 1)[1].strip()
                continue
            if lower.startswith("time limit:"):
                time_limit = line.split(":", 1)[1].strip()
                continue
            for marker in open_markers:
                idx = lower.find(marker)
                if idx != -1:
                    opens_at = line[idx + len(marker) :].strip()
                    break
            for marker in close_markers:
                idx = lower.find(marker)
                if idx != -1:
                    closes_at = line[idx + len(marker) :].strip()
                    break

        return opens_at, closes_at, time_limit, attempts_allowed

    @staticmethod
    def _parse_review_cell(cell: Tag) -> tuple[ReviewState, str | None, str | None]:
        """Return (review_state, review_url, review_available_at) for a Review cell."""
        link = cell.select_one('a[href*="mod/quiz/review.php"]')
        if link is not None:
            raw_href = link.get("href")
            if isinstance(raw_href, str) and settings.is_valid_moodle_url(
                raw_href.strip()
            ):
                return "available", raw_href.strip(), None

        text = cell.get_text(" ", strip=True)
        lower = text.lower()
        if "not permitted" in lower:
            return "blocked", None, None
        if lower.startswith("available "):
            return "pending", None, text[len("available ") :].strip()
        if "available" in lower:
            return "pending", None, text
        return "none", None, None

    async def get_quiz_detail(
        self, quiz_id: int, *, use_cache: bool = True
    ) -> QuizDetail:
        """Fetch read-only quiz metadata and attempt history from mod/quiz/view.php."""
        cache_key = str(quiz_id)
        if use_cache and self._quiz_cache is not None:
            cached = self._quiz_cache.get(cache_key)
            if cached is not None:
                return cached

        url = f"{settings.moodle_base_url}/mod/quiz/view.php?id={quiz_id}"
        try:
            resp = await self.client.get(url)
            resp.raise_for_status()
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise ParseError(f"Failed to fetch quiz {quiz_id}: {exc}") from exc

        if is_moodle_login_response(resp):
            raise SessionExpiredError("Moodle session expired during quiz fetch.")

        soup = BeautifulSoup(resp.text, "html.parser")
        title_elem = (
            soup.select_one("#region-main h2")
            or soup.select_one('[role="main"] h2')
            or soup.select_one(".page-header-headings h1")
            or soup.find("h2")
        )
        title = title_elem.get_text(" ", strip=True) if title_elem else "Quiz"

        opens_at, closes_at, time_limit, attempts_allowed = self._parse_quiz_info(soup)
        attempts: list[QuizAttempt] = []
        table = soup.select_one("table.quizattemptsummary")
        if table is not None:
            headers = [
                th.get_text(" ", strip=True).lower() for th in table.select("thead th")
            ]
            for row in table.select("tbody tr"):
                cells = row.find_all(["th", "td"])
                if not cells:
                    continue
                state = "Unknown"
                marks: str | None = None
                grade: str | None = None
                rev_state: ReviewState = "none"
                rev_url: str | None = None
                rev_avail: str | None = None
                attempt_id: int | None = None

                for idx, cell in enumerate(cells):
                    col = headers[idx] if idx < len(headers) else ""
                    txt = cell.get_text(" ", strip=True)
                    if "state" in col:
                        state = txt or "Unknown"
                    elif "mark" in col:
                        marks = txt or None
                    elif "grade" in col:
                        grade = txt or None
                    elif "review" in col:
                        rev_state, rev_url, rev_avail = self._parse_review_cell(cell)
                        if rev_url:
                            att_vals = parse_qs(urlparse(rev_url).query).get("attempt")
                            if att_vals and att_vals[0].isdigit():
                                attempt_id = int(att_vals[0])

                attempts.append(
                    QuizAttempt(
                        attempt_id=attempt_id,
                        state=state,
                        marks=marks,
                        grade=grade,
                        review_state=rev_state,
                        review_url=rev_url,
                        review_available_at=rev_avail,
                    )
                )

        overall_state: ReviewState = "none"
        overall_avail: str | None = None
        if attempts:
            last = attempts[-1]
            overall_state = last.review_state
            overall_avail = last.review_available_at

        detail = QuizDetail(
            quiz_id=quiz_id,
            title=title,
            url=url,
            opens_at=opens_at,
            closes_at=closes_at,
            time_limit=time_limit,
            attempts_allowed=attempts_allowed,
            review_state=overall_state,
            review_available_at=overall_avail,
            attempts=attempts,
        )
        if self._quiz_cache is not None:
            self._quiz_cache.set(cache_key, detail)
        return detail

    async def get_all_quizzes(
        self, courses: list[Course], course_id_filter: int | None = None
    ) -> list[QuizSummary]:
        """Concurrently fetch quiz summaries across enrolled courses."""
        targets = [c for c in courses if c.moodle_id is not None]
        if course_id_filter is not None:
            targets = [c for c in targets if c.moodle_id == course_id_filter]
        if not targets:
            return []

        sem = asyncio.Semaphore(5)

        async def _course_quizzes(course: Course) -> list[QuizSummary]:
            if course.moodle_id is None:
                return []
            try:
                async with sem:
                    modules = await self.get_course_modules(course.moodle_id)
            except ParseError as exc:
                logger.warning(
                    "Skipping quizzes for course %d due to fetch error: %s",
                    course.moodle_id,
                    exc,
                )
                return []

            quiz_mods = [
                m
                for m in modules
                if isinstance(m, CourseMaterial)
                and m.type == ModuleType.QUIZ
                and m.id is not None
            ]
            summaries: list[QuizSummary] = []
            for mod in quiz_mods:
                assert mod.id is not None
                try:
                    async with sem:
                        detail = await self.get_quiz_detail(mod.id)
                    grades = [a.grade for a in detail.attempts if a.grade]
                    summaries.append(
                        QuizSummary(
                            quiz_id=mod.id,
                            title=detail.title,
                            course=course.title,
                            course_id=course.moodle_id,
                            url=mod.url,
                            opens_at=detail.opens_at,
                            closes_at=detail.closes_at,
                            time_limit=detail.time_limit,
                            attempts_allowed=detail.attempts_allowed,
                            attempts_used=len(detail.attempts),
                            best_grade=_select_best_grade(grades),
                            review_state=detail.review_state,
                            review_available_at=detail.review_available_at,
                        )
                    )
                except ParseError as exc:
                    logger.warning("Failed to fetch quiz detail %d: %s", mod.id, exc)
            return summaries

        tasks = [asyncio.create_task(_course_quizzes(c)) for c in targets]
        try:
            results = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        all_quizzes: list[QuizSummary] = []
        for subset in results:
            all_quizzes.extend(subset)
        return all_quizzes

    async def get_quiz_review(
        self, quiz_id: int, attempt_id: int | None = None
    ) -> QuizReviewResult:
        """Read quiz attempt review strictly when permitted by Moodle review gate."""
        detail = await self.get_quiz_detail(quiz_id, use_cache=False)

        target_attempt: QuizAttempt | None = None
        if attempt_id is not None:
            for att in detail.attempts:
                if att.attempt_id == attempt_id:
                    target_attempt = att
                    break
        elif detail.attempts:
            target_attempt = detail.attempts[-1]

        if target_attempt is None:
            return QuizReviewResult(
                quiz_id=quiz_id,
                attempt_id=attempt_id,
                review_state="none",
                reason="No matching quiz attempt found.",
            )

        if target_attempt.review_state != "available" or not target_attempt.review_url:
            reason = (
                f"Review is pending until {target_attempt.review_available_at}."
                if target_attempt.review_state == "pending"
                and target_attempt.review_available_at
                else "Review is not permitted by lecturer settings."
            )
            return QuizReviewResult(
                quiz_id=quiz_id,
                attempt_id=target_attempt.attempt_id,
                review_state=target_attempt.review_state,
                review_available_at=target_attempt.review_available_at,
                reason=reason,
            )

        try:
            resp = await self.client.get(target_attempt.review_url)
            resp.raise_for_status()
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise ParseError(
                f"Failed to fetch quiz review for quiz {quiz_id}: {exc}"
            ) from exc

        if is_moodle_login_response(resp):
            raise SessionExpiredError(
                "Moodle session expired during quiz review fetch."
            )

        final_path = urlparse(str(resp.url)).path.rstrip("/")
        if not final_path.endswith("/mod/quiz/review.php"):
            if self._quiz_cache is not None:
                self._quiz_cache.invalidate(str(quiz_id))
            return QuizReviewResult(
                quiz_id=quiz_id,
                attempt_id=target_attempt.attempt_id,
                review_state="blocked",
                reason="Review is not permitted by lecturer settings.",
            )

        soup = BeautifulSoup(resp.text, "html.parser")
        questions: list[QuizQuestionReview] = []
        for idx, q_div in enumerate(soup.select("div.que"), start=1):
            classes = set(q_div.get("class") or [])
            q_state = "unknown"
            for candidate in (
                "correct",
                "incorrect",
                "partiallycorrect",
                "notanswered",
            ):
                if candidate in classes:
                    q_state = candidate
                    break

            qno_el = q_div.select_one(".qno")
            q_num = qno_el.get_text(" ", strip=True) if qno_el else str(idx)
            grade_el = q_div.select_one(".info .grade")
            q_marks = grade_el.get_text(" ", strip=True) if grade_el else None
            qtext_el = q_div.select_one(".qtext")
            q_text = qtext_el.get_text(separator="\n", strip=True) if qtext_el else ""

            checked = q_div.select_one("input[checked]")
            student_answer: str | None = None
            if checked is not None and checked.parent is not None:
                student_answer = checked.parent.get_text(" ", strip=True) or None

            feedback_parts: list[str] = []
            for sel in (".specificfeedback", ".generalfeedback"):
                fb = q_div.select_one(sel)
                if fb is not None:
                    txt = fb.get_text(" ", strip=True)
                    if txt:
                        feedback_parts.append(txt)

            right_el = q_div.select_one(".rightanswer")
            correct_answer = (
                right_el.get_text(" ", strip=True) if right_el is not None else None
            )

            questions.append(
                QuizQuestionReview(
                    question_number=q_num,
                    question_text=q_text,
                    student_answer=student_answer,
                    state=q_state,
                    marks=q_marks,
                    feedback=" ".join(feedback_parts),
                    correct_answer=correct_answer,
                )
            )

        return QuizReviewResult(
            quiz_id=quiz_id,
            attempt_id=target_attempt.attempt_id,
            review_state="available",
            questions=questions,
        )

    @staticmethod
    def _validate_moodle_material_url(url: str) -> str:
        normalized = url.strip()
        if not settings.is_valid_moodle_url(normalized):
            raise ValueError(
                f"Material URL must be a valid Moodle HTTPS origin, got {url!r}."
            )
        raw_path = urlparse(normalized).path
        norm_path = posixpath.normpath(raw_path)
        if ".." in raw_path.split("/") or not any(
            norm_path.startswith(prefix.rstrip("/"))
            for prefix in _MATERIAL_PATH_PREFIXES
        ):
            raise ValueError(
                f"Material URL path is not an allowed Moodle resource path: "
                f"{raw_path!r}."
            )
        return normalized

    async def download_material(
        self, url: str, dest_dir: Path | None = None
    ) -> DownloadedMaterial:
        """Stream an original Moodle file to private 0o600 local storage."""
        current_url = self._validate_moodle_material_url(url)
        use_cache_namespace = dest_dir is None
        if dest_dir is not None and not str(dest_dir).strip():
            raise ValueError("Destination directory cannot be empty or whitespace.")
        base_dir = (
            dest_dir
            if dest_dir is not None
            else (settings.cache_dir or (settings.session_dir / "cache"))
        ).expanduser()
        ensure_private_dir(base_dir)

        max_bytes = (
            settings.max_download_mb * 1024 * 1024
            if settings.max_download_mb > 0
            else None
        )

        visited: set[str] = set()
        html_hops = 0

        for _ in range(_MAX_REDIRECT_HOPS + _MAX_HTML_WRAPPER_HOPS + 1):
            if current_url in visited:
                raise ParseError(f"Detected redirect/wrapper loop at {current_url!r}.")
            visited.add(current_url)

            next_nested_url: str | None = None
            try:
                async with self.client.stream(
                    "GET", current_url, follow_redirects=False
                ) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        location = resp.headers.get("location", "").strip()
                        if not location:
                            raise ParseError(
                                "Redirect without Location header from "
                                f"{current_url!r}."
                            )
                        next_url = str(resp.url.join(location))
                        if not settings.is_valid_moodle_url(next_url):
                            raise ValueError(
                                f"Blocked redirect outside Moodle HTTPS origin: "
                                f"{next_url!r}."
                            )
                        current_url = next_url
                        continue

                    final_url = str(resp.url)
                    if not settings.is_valid_moodle_url(final_url):
                        raise ValueError(
                            f"Redirected outside Moodle HTTPS origin: {final_url!r}."
                        )
                    resp.raise_for_status()

                    content_type = (
                        resp.headers.get("content-type", "application/octet-stream")
                        .split(";", 1)[0]
                        .strip()
                        .lower()
                    )
                    if content_type == "text/html":
                        html_hops += 1
                        if html_hops > _MAX_HTML_WRAPPER_HOPS:
                            raise ParseError(
                                f"Too many HTML wrapper redirects for {url!r}."
                            )
                        buf = bytearray()
                        async for chunk in resp.aiter_bytes():
                            if len(buf) + len(chunk) > _MAX_HTML_WRAPPER_BYTES:
                                raise ValueError(
                                    "HTML wrapper response exceeds 2 MB safety limit."
                                )
                            buf.extend(chunk)
                        raw_html = buf.decode("utf-8", errors="replace")
                        if _is_login_html(final_url, raw_html):
                            raise SessionExpiredError(
                                "Moodle session expired during material download."
                            )
                        soup = BeautifulSoup(raw_html, "html.parser")
                        scope = (
                            soup.select_one("#region-main")
                            or soup.select_one('[role="main"]')
                            or soup
                        )
                        plug = scope.select_one('a[href*="pluginfile.php"]')
                        if plug and isinstance(plug.get("href"), str):
                            nested = str(plug["href"]).strip()
                            if (
                                settings.is_valid_moodle_url(nested)
                                and "/pluginfile.php/" in urlparse(nested).path
                            ):
                                next_nested_url = nested
                        if next_nested_url is None:
                            raise ParseError(
                                f"Material URL {current_url} returned HTML without "
                                "a file link."
                            )
                    else:
                        filename = _extract_filename(resp.headers, final_url)
                        if use_cache_namespace:
                            url_hash = hashlib.sha256(
                                final_url.encode("utf-8")
                            ).hexdigest()[:12]
                            out_dir = base_dir / url_hash
                            ensure_private_dir(out_dir)
                        else:
                            out_dir = base_dir

                        dest_path = out_dir / filename
                        if dest_path.is_symlink():
                            raise OSError(f"Refusing to overwrite symlink: {dest_path}")

                        fd, tmp_name = tempfile.mkstemp(
                            dir=out_dir, prefix=f".{filename}.", suffix=".tmp"
                        )
                        tmp_path = Path(tmp_name)
                        total = 0
                        try:
                            with os.fdopen(fd, "wb") as handle:
                                if os.name == "posix":
                                    os.fchmod(handle.fileno(), 0o600)
                                async for chunk in resp.aiter_bytes():
                                    total += len(chunk)
                                    if max_bytes is not None and total > max_bytes:
                                        raise ValueError(
                                            "Download exceeds "
                                            "LMS_POLINEMA_MAX_DOWNLOAD_MB "
                                            f"({settings.max_download_mb} MB)."
                                        )
                                    handle.write(chunk)
                                handle.flush()
                                os.fsync(handle.fileno())
                            os.replace(tmp_path, dest_path)
                        except BaseException:
                            with contextlib.suppress(OSError):
                                tmp_path.unlink()
                            raise

                        return DownloadedMaterial(
                            filename=filename,
                            local_path=str(dest_path.resolve()),
                            content_type=content_type,
                            size_bytes=total,
                            url=final_url,
                        )
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                raise ParseError(
                    f"Failed to download material {current_url}: {exc}"
                ) from exc

            if next_nested_url is not None:
                current_url = next_nested_url
                continue

        raise ParseError(f"Too many redirects while downloading {url!r}.")

    async def read_material(self, url: str, max_chars: int = 20000) -> MaterialContent:
        """Read text from mod/page, mod/folder, or text/*; download binary files."""
        target_url = self._validate_moodle_material_url(url)
        if isinstance(max_chars, bool) or max_chars <= 0 or max_chars > _MAX_READ_CHARS:
            raise ValueError(
                f"max_chars must be between 1 and {_MAX_READ_CHARS}, got {max_chars}."
            )

        norm_path = posixpath.normpath(urlparse(target_url).path)
        if norm_path.startswith("/mod/page/") or norm_path.startswith("/mod/folder/"):
            try:
                current = target_url
                resp: httpx.Response | None = None
                for _ in range(_MAX_REDIRECT_HOPS + 1):
                    r = await self.client.get(current, follow_redirects=False)
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location", "").strip()
                        if not loc:
                            raise ParseError("Redirect without Location header.")
                        nxt = str(r.url.join(loc))
                        if not settings.is_valid_moodle_url(nxt):
                            raise ValueError(
                                f"Blocked redirect outside Moodle HTTPS origin: "
                                f"{nxt!r}."
                            )
                        current = nxt
                        continue
                    r.raise_for_status()
                    resp = r
                    break
                if resp is None:
                    raise ParseError(f"Too many redirects fetching {target_url!r}.")
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                raise ParseError(
                    f"Failed to fetch material page {target_url}: {exc}"
                ) from exc

            if is_moodle_login_response(resp):
                raise SessionExpiredError(
                    "Moodle session expired during material read."
                )

            soup = BeautifulSoup(resp.text, "html.parser")
            title_el = (
                soup.select_one("#region-main h2")
                or soup.select_one('[role="main"] h2')
                or soup.find("h2")
            )
            title = title_el.get_text(" ", strip=True) if title_el else ""

            if norm_path.startswith("/mod/folder/"):
                files: list[FolderFileItem] = []
                seen: set[str] = set()
                scope = (
                    soup.select_one("#region-main")
                    or soup.select_one('[role="main"]')
                    or soup
                )
                for link in scope.select('a[href*="pluginfile.php"]'):
                    raw_href = link.get("href")
                    if not isinstance(raw_href, str):
                        continue
                    href = raw_href.strip()
                    if (
                        not settings.is_valid_moodle_url(href)
                        or "/pluginfile.php/" not in urlparse(href).path
                        or href in seen
                    ):
                        continue
                    seen.add(href)
                    fname = link.get_text(" ", strip=True) or _sanitize_filename(
                        Path(urlparse(href).path).name
                    )
                    files.append(FolderFileItem(filename=fname, url=href))
                return MaterialContent(
                    url=target_url, title=title, kind="folder", files=files
                )

            main = (
                soup.select_one("#region-main .box.generalbox")
                or soup.select_one("#region-main")
                or soup.body
            )
            full_text = main.get_text(separator="\n", strip=True) if main else ""
            truncated = len(full_text) > max_chars
            return MaterialContent(
                url=target_url,
                title=title,
                kind="page",
                text=full_text[:max_chars],
                truncated=truncated,
            )

        downloaded = await self.download_material(target_url)
        if downloaded.content_type.startswith("text/") or downloaded.content_type in (
            "application/json",
            "application/xml",
        ):
            with Path(downloaded.local_path).open(
                "r", encoding="utf-8", errors="replace"
            ) as handle:
                chunk = handle.read(max_chars + 1)
            truncated = len(chunk) > max_chars
            return MaterialContent(
                url=downloaded.url,
                title=downloaded.filename,
                kind="text",
                text=chunk[:max_chars],
                truncated=truncated,
                downloaded=downloaded,
            )

        return MaterialContent(
            url=downloaded.url,
            title=downloaded.filename,
            kind="binary",
            downloaded=downloaded,
        )
