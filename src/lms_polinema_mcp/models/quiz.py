"""Data models representing Moodle quizzes, attempts, and review responses."""

from typing import Literal

from pydantic import BaseModel, Field

ReviewState = Literal["available", "pending", "blocked", "none"]


class QuizAttempt(BaseModel):
    """Single recorded student attempt from Moodle quizattemptsummary table."""

    attempt_id: int | None = None
    state: str = "Unknown"
    marks: str | None = None
    grade: str | None = None
    review_state: ReviewState = "none"
    review_url: str | None = None
    review_available_at: str | None = None


class QuizSummary(BaseModel):
    """Compact quiz summary across enrolled courses."""

    quiz_id: int
    title: str
    course: str
    course_id: int
    url: str
    opens_at: str | None = None
    closes_at: str | None = None
    time_limit: str | None = None
    attempts_allowed: str | None = None
    attempts_used: int = 0
    best_grade: str | None = None
    review_state: ReviewState = "none"
    review_available_at: str | None = None


class QuizDetail(BaseModel):
    """Detailed quiz metadata and attempt history from mod/quiz/view.php."""

    quiz_id: int
    title: str
    url: str
    opens_at: str | None = None
    closes_at: str | None = None
    time_limit: str | None = None
    attempts_allowed: str | None = None
    review_state: ReviewState = "none"
    review_available_at: str | None = None
    attempts: list[QuizAttempt] = Field(default_factory=list)


class QuizQuestionReview(BaseModel):
    """Single reviewed question extracted from mod/quiz/review.php."""

    question_number: str
    question_text: str
    student_answer: str | None = None
    state: str = "unknown"
    marks: str | None = None
    feedback: str = ""
    correct_answer: str | None = None


class QuizReviewResult(BaseModel):
    """Quiz review result honoring Moodle server-side review gates."""

    quiz_id: int
    attempt_id: int | None = None
    review_state: ReviewState
    review_available_at: str | None = None
    reason: str | None = None
    questions: list[QuizQuestionReview] = Field(default_factory=list)
