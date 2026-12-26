"""Data models representing course announcements from Moodle forums."""

from typing import Literal

from pydantic import BaseModel, Field


class AnnouncementItem(BaseModel):
    """Single announcement discussion post from a course forum."""

    discussion_id: int | None = None
    title: str
    author: str = ""
    posted_at: str | None = None
    url: str
    body: str = ""


class AnnouncementsResult(BaseModel):
    """Structured announcement lookup result distinguishing empty vs missing forum."""

    course_id: int
    status: Literal["ok", "no_forum"]
    announcements: list[AnnouncementItem] = Field(default_factory=list)
