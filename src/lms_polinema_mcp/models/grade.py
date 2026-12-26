"""Data models representing course grades in Moodle LMS."""

from pydantic import BaseModel


class GradeItem(BaseModel):
    """Single graded activity or summary row from Moodle user grade report."""

    item_name: str
    weight: str = ""
    grade: str = "-"
    range: str = ""
    percentage: str = "-"
    feedback: str = ""
    contribution: str = ""
    is_total: bool = False
