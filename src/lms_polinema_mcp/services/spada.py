"""HTML parser and scraper for the SPADA course discovery portal."""

import logging
from urllib.parse import parse_qs, urlparse

import httpx
from bs4 import BeautifulSoup

from lms_polinema_mcp.config import settings
from lms_polinema_mcp.exceptions import ParseError, SessionExpiredError
from lms_polinema_mcp.models.course import Course

logger = logging.getLogger(__name__)


class SpadaScraper:
    """Scrapes enrolled academic courses from the SPADA student portal."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def get_enrolled_courses(self) -> list[Course]:
        """Fetch and parse the enrolled course list from SPADA.

        Raises:
            SessionExpiredError: If SPADA session is invalid or unauthenticated.
            ParseError: If fetching the course page fails.
        """
        url = f"{settings.spada_base_url}/?mod=matakuliah"
        try:
            resp = await self.client.get(url)
            resp.raise_for_status()
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            raise ParseError(f"Failed to fetch SPADA course page: {exc}") from exc

        text = resp.text

        # Parentheses preserve intent because `and` binds tighter than `or`.
        if "IDXPG='GES'" in text or (
            "gsi_btn" in text and "gallery_grid_item" not in text
        ):
            raise SessionExpiredError("SPADA session is expired or unauthenticated.")

        soup = BeautifulSoup(text, "html.parser")
        cards = soup.find_all("div", class_="gallery_grid_item")
        if not cards:
            logger.info("Zero course cards found on SPADA matakuliah page.")
            return []

        courses: list[Course] = []
        for card in cards:
            raw_title = card.get("title")
            title = raw_title.strip() if isinstance(raw_title, str) else ""
            if not title:
                caption = card.find(class_="gallery_image_title")
                title = caption.text.strip() if caption else "Unknown Course"

            a_tag = card.find("a")
            raw_href = a_tag.get("href") if a_tag else None
            href = raw_href.strip() if isinstance(raw_href, str) else None

            moodle_id: int | None = None
            moodle_url: str | None = None

            if href and settings.is_valid_moodle_url(href):
                moodle_url = href
                id_values = parse_qs(urlparse(href).query).get("id")
                if id_values and id_values[0].isdigit():
                    moodle_id = int(id_values[0])

            courses.append(
                Course(
                    title=title,
                    moodle_id=moodle_id,
                    moodle_url=moodle_url,
                )
            )

        logger.info("Successfully parsed %d courses from SPADA.", len(courses))
        return courses
