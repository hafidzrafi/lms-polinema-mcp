"""HTML parser and scraper for Moodle LMS courses and assignments."""

import asyncio
import logging
import re
from urllib.parse import parse_qs, urlparse

import httpx
from bs4 import BeautifulSoup

from lms_polinema_mcp.auth.session import is_moodle_login_response
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import ParseError, SessionExpiredError
from lms_polinema_mcp.models.assignment import (
    AssignmentDetail,
    AssignmentSummary,
    Attachment,
    DeadlineItem,
)
from lms_polinema_mcp.models.course import Course
from lms_polinema_mcp.models.material import CourseMaterial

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


class MoodleScraper:
    """Scrapes module, assignment, and submission data from Moodle LMS pages."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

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

        return AssignmentDetail(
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
        """Concurrently fetch deadline items for assignments across all courses."""
        assignments = await self.get_all_assignments(courses)
        if not assignments:
            return []

        sem = asyncio.Semaphore(5)

        async def _fetch_deadline(summary: AssignmentSummary) -> DeadlineItem:
            try:
                async with sem:
                    detail = await self.get_assignment_detail(summary.assignment_id)
                return DeadlineItem(
                    course=summary.course,
                    title=summary.title,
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
                    due_date=None,
                    time_remaining=None,
                    submission_status="Unknown",
                    url=summary.url,
                )

        tasks = [asyncio.create_task(_fetch_deadline(a)) for a in assignments]
        try:
            deadlines = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return list(deadlines)
