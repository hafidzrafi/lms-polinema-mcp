"""Data models representing assignments, submissions, and deadlines."""

from typing import Literal

from pydantic import BaseModel, Field


class Attachment(BaseModel):
    """File attachment referenced in assignment instructions."""

    filename: str
    url: str


class AssignmentSummary(BaseModel):
    """Compact assignment summary for listings across courses."""

    assignment_id: int
    title: str
    course: str
    course_id: int
    url: str


class AssignmentDetail(BaseModel):
    """Detailed assignment record including submission status and instructions."""

    assignment_id: int
    title: str
    url: str
    description: str
    attachments: list[Attachment] = Field(default_factory=list)
    submission_status: str = "Unknown"
    grading_status: str = "Unknown"
    due_date: str | None = None
    time_remaining: str | None = None
    last_modified: str | None = None


class DeadlineItem(BaseModel):
    """Summary item for active assignment or quiz deadlines."""

    course: str
    title: str
    item_type: Literal["assignment", "quiz"] = "assignment"
    due_date: str | None = None
    time_remaining: str | None = None
    submission_status: str = "Unknown"
    url: str
