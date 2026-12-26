"""Unit tests for read-only Moodle quiz parsing, review gates, and quiz deadlines."""

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from lms_polinema_mcp import cli, server
from lms_polinema_mcp.exceptions import SessionExpiredError
from lms_polinema_mcp.models.course import Course
from lms_polinema_mcp.models.quiz import (
    QuizAttempt,
    QuizDetail,
    QuizReviewResult,
    QuizSummary,
)
from lms_polinema_mcp.services.moodle import MoodleScraper

_QUIZ_BLOCKED_HTML = """
<html><body>
<div id="region-main">
  <h2>Quiz 1</h2>
  <div class="quizinfo">
    <p>Attempts allowed: 1</p>
    <p>This quiz closed on Thursday, 24 September 2026, 11:59 PM</p>
    <p>Time limit: 1 hour</p>
  </div>
  <table class="generaltable quizattemptsummary">
    <thead>
      <tr>
        <th>State</th><th>Marks / 32.00</th><th>Grade / 10.00</th><th>Review</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td>Finished<span class="statedetails">Submitted Wed, 23 Sep 2026</span></td>
        <td>31.00</td>
        <td>9.69</td>
        <td>Not permitted</td>
      </tr>
    </tbody>
  </table>
</div>
</body></html>
"""

_QUIZ_PENDING_HTML = """
<html><body>
<div id="region-main">
  <h2>Pre Test</h2>
  <div class="quizinfo">
    <p>Attempts allowed: 1</p>
    <p>This quiz opened at Thursday, 26 November 2026, 10:00 AM</p>
    <p>This quiz will close on Thursday, 26 November 2026, 11:43 PM</p>
    <p>Time limit: 30 mins</p>
  </div>
  <table class="generaltable quizattemptsummary">
    <thead>
      <tr><th>State</th><th>Grade / 10.00</th><th>Review</th></tr>
    </thead>
    <tbody>
      <tr>
        <td>Finished</td>
        <td>8.00</td>
        <td>Available Thursday, 26 November 2026, 11:43 PM</td>
      </tr>
    </tbody>
  </table>
</div>
</body></html>
"""

_QUIZ_AVAILABLE_HTML = """
<html><body>
<div id="region-main">
  <h2>Post Test</h2>
  <div class="quizinfo">
    <p>Attempts allowed: 2</p>
    <p>This quiz closed on Friday, 27 November 2026, 11:59 PM</p>
    <p>Time limit: 45 mins</p>
  </div>
  <table class="generaltable quizattemptsummary">
    <thead>
      <tr><th>State</th><th>Marks / 10.00</th><th>Grade / 10.00</th><th>Review</th></tr>
    </thead>
    <tbody>
      <tr>
        <td>Finished</td>
        <td>9.00</td>
        <td>9.00</td>
        <td>
          <a href="https://lmsslc.polinema.ac.id/mod/quiz/review.php?attempt=5501">
            Review
          </a>
        </td>
      </tr>
    </tbody>
  </table>
</div>
</body></html>
"""

_QUIZ_REVIEW_HTML = """
<html><body>
<div id="region-main">
  <div class="que multichoice deferredfeedback correct">
    <div class="info">
      <h3 class="no">Question <span class="qno">1</span></h3>
      <div class="grade">Mark 1.00 out of 1.00</div>
    </div>
    <div class="content">
      <div class="qtext">What is polymorphism in OOP?</div>
      <div class="answer">
        <div class="r0 correct">
          <input type="radio" checked="checked" />
          <label>Objects taking multiple forms</label>
        </div>
      </div>
      <div class="outcome">
        <div class="feedback">
          <div class="specificfeedback">Your answer is correct.</div>
          <div class="rightanswer">
            The correct answer is: Objects taking multiple forms
          </div>
        </div>
      </div>
    </div>
  </div>
</div>
</body></html>
"""

_COURSE_WITH_QUIZ_AND_ASSIGN = """
<html><body>
  <a href="https://lmsslc.polinema.ac.id/mod/assign/view.php?id=101">
    <span class="instancename">Jobsheet 1 Assignment</span>
  </a>
  <a href="https://lmsslc.polinema.ac.id/mod/quiz/view.php?id=179366">
    <span class="instancename">Quiz 1 Quiz</span>
  </a>
</body></html>
"""

_ASSIGN_DETAIL_HTML = """
<html><body>
<div id="region-main">
  <h2>Jobsheet 1</h2>
  <div class="submissionstatustable">
    <table class="generaltable">
      <tr><th>Submission status</th><td>No attempt</td></tr>
      <tr><th>Due date</th><td>Friday, 25 September 2026, 11:59 PM</td></tr>
    </table>
  </div>
</div>
</body></html>
"""


def _resp(html: str, url: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, text=html, request=httpx.Request("GET", url))


@pytest.mark.asyncio
async def test_get_quiz_detail_parses_blocked_and_pending_states():
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(
        _QUIZ_BLOCKED_HTML, "https://lmsslc.polinema.ac.id/mod/quiz/view.php?id=179366"
    )
    blocked = await MoodleScraper(client).get_quiz_detail(179366)
    assert blocked.quiz_id == 179366
    assert blocked.title == "Quiz 1"
    assert blocked.attempts_allowed == "1"
    assert blocked.closes_at == "Thursday, 24 September 2026, 11:59 PM"
    assert blocked.time_limit == "1 hour"
    assert blocked.review_state == "blocked"
    assert len(blocked.attempts) == 1
    assert blocked.attempts[0].grade == "9.69"
    assert blocked.attempts[0].review_url is None

    client.get.return_value = _resp(
        _QUIZ_PENDING_HTML, "https://lmsslc.polinema.ac.id/mod/quiz/view.php?id=183773"
    )
    pending = await MoodleScraper(client).get_quiz_detail(183773)
    assert pending.review_state == "pending"
    assert pending.review_available_at == "Thursday, 26 November 2026, 11:43 PM"
    assert pending.opens_at == "Thursday, 26 November 2026, 10:00 AM"


@pytest.mark.asyncio
async def test_get_quiz_review_enforces_review_gate_and_parses_when_available():
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(
        _QUIZ_BLOCKED_HTML, "https://lmsslc.polinema.ac.id/mod/quiz/view.php?id=179366"
    )
    blocked_rev = await MoodleScraper(client).get_quiz_review(179366)
    assert blocked_rev.review_state == "blocked"
    assert blocked_rev.questions == []
    assert blocked_rev.reason is not None
    # Must NOT fetch review.php when blocked
    assert client.get.await_count == 1

    async def fake_get(url: str, **kwargs):
        if "mod/quiz/view.php" in url:
            return _resp(_QUIZ_AVAILABLE_HTML, url)
        if "mod/quiz/review.php" in url:
            return _resp(_QUIZ_REVIEW_HTML, url)
        raise AssertionError(f"Unexpected URL: {url}")

    client.get.reset_mock()
    client.get.side_effect = fake_get
    rev = await MoodleScraper(client).get_quiz_review(183774)
    assert rev.review_state == "available"
    assert rev.attempt_id == 5501
    assert len(rev.questions) == 1
    q = rev.questions[0]
    assert q.question_number == "1"
    assert "polymorphism" in q.question_text.lower()
    assert q.state == "correct"
    assert "Objects taking multiple forms" in (q.correct_answer or "")
    assert "Your answer is correct" in q.feedback


@pytest.mark.asyncio
async def test_get_quiz_detail_raises_on_login_redirect():
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(
        "<html>login</html>", "https://lmsslc.polinema.ac.id/login/index.php"
    )
    with pytest.raises(SessionExpiredError):
        await MoodleScraper(client).get_quiz_detail(179366)


@pytest.mark.asyncio
async def test_get_deadlines_includes_both_assignments_and_quizzes():
    client = AsyncMock(spec=httpx.AsyncClient)

    async def fake_get(url: str, **kwargs):
        if "course/view.php" in url:
            return _resp(_COURSE_WITH_QUIZ_AND_ASSIGN, url)
        if "mod/assign/view.php" in url:
            return _resp(_ASSIGN_DETAIL_HTML, url)
        if "mod/quiz/view.php" in url:
            return _resp(_QUIZ_BLOCKED_HTML, url)
        raise AssertionError(f"Unexpected URL: {url}")

    client.get.side_effect = fake_get
    courses = [Course(title="PBO", moodle_id=13150)]
    deadlines = await MoodleScraper(client).get_deadlines(courses)

    by_type = {d.item_type: d for d in deadlines}
    assert set(by_type) == {"assignment", "quiz"}
    assert by_type["assignment"].title == "Jobsheet 1"
    assert by_type["quiz"].title == "Quiz 1"
    assert by_type["quiz"].due_date == "Thursday, 24 September 2026, 11:59 PM"
    assert by_type["quiz"].time_remaining is None


@pytest.mark.asyncio
async def test_quiz_review_pending_no_attempt_redirect_and_best_grade():
    client = AsyncMock(spec=httpx.AsyncClient)

    # Pending review gate must not fetch review.php
    client.get.return_value = _resp(
        _QUIZ_PENDING_HTML, "https://lmsslc.polinema.ac.id/mod/quiz/view.php?id=183773"
    )
    pending_rev = await MoodleScraper(client).get_quiz_review(183773)
    assert pending_rev.review_state == "pending"
    assert pending_rev.questions == []
    assert pending_rev.review_available_at == "Thursday, 26 November 2026, 11:43 PM"
    assert client.get.await_count == 1

    # review.php redirecting back to view.php returns blocked
    async def redirected_get(url: str, **kwargs):
        if "mod/quiz/view.php" in url:
            return _resp(_QUIZ_AVAILABLE_HTML, url)
        return _resp(
            _QUIZ_BLOCKED_HTML,
            "https://lmsslc.polinema.ac.id/mod/quiz/view.php?id=183774",
        )

    client.get.side_effect = redirected_get
    revoked = await MoodleScraper(client).get_quiz_review(183774)
    assert revoked.review_state == "blocked"
    assert revoked.questions == []

    # best_grade picks numeric maximum (9.50 > 6.00) and "opened on " parses
    multi_attempt_html = """
    <html><body><div id="region-main"><h2>Multi Quiz</h2>
      <div class="quizinfo">
        <p>This quiz opened on Monday, 1 September 2026, 08:00 AM</p>
      </div>
      <table class="generaltable quizattemptsummary">
        <thead><tr><th>State</th><th>Grade / 10.00</th><th>Review</th></tr></thead>
        <tbody>
          <tr><td>Finished</td><td>9.50</td><td>Not permitted</td></tr>
          <tr><td>Finished</td><td>6.00</td><td>Not permitted</td></tr>
        </tbody>
      </table>
    </div></body></html>
    """

    async def all_quizzes_get(url: str, **kwargs):
        if "course/view.php" in url:
            return _resp(_COURSE_WITH_QUIZ_AND_ASSIGN, url)
        return _resp(multi_attempt_html, url)

    client.get.side_effect = all_quizzes_get
    summaries = await MoodleScraper(client).get_all_quizzes(
        [Course(title="PBO", moodle_id=13150)]
    )
    assert len(summaries) == 1
    assert summaries[0].best_grade == "9.50"
    assert summaries[0].opens_at == "Monday, 1 September 2026, 08:00 AM"
    assert summaries[0].attempts_used == 2


@pytest.mark.asyncio
async def test_server_quiz_tools_reject_non_positive_ids():
    with pytest.raises(ValueError, match="positive"):
        await server.lms_list_quizzes(course_id=0)
    with pytest.raises(ValueError, match="positive"):
        await server.lms_get_quiz_detail(0)
    with pytest.raises(ValueError, match="positive"):
        await server.lms_get_quiz_review(-2)
    with pytest.raises(ValueError, match="positive"):
        await server.lms_get_quiz_review(1, attempt_id=0)
    with pytest.raises(ValueError, match="positive"):
        await server.lms_get_quiz_detail(True)  # type: ignore[arg-type]


def test_cli_quiz_subcommands_json_and_text(capsys):
    summaries = [
        QuizSummary(
            quiz_id=179366,
            title="Quiz 1",
            course="PBO",
            course_id=13150,
            url="https://lmsslc.polinema.ac.id/mod/quiz/view.php?id=179366",
            closes_at="Thursday, 24 September 2026, 11:59 PM",
            review_state="blocked",
        )
    ]
    detail = QuizDetail(
        quiz_id=179366,
        title="Quiz 1",
        url="https://lmsslc.polinema.ac.id/mod/quiz/view.php?id=179366",
        attempts_allowed="1",
        closes_at="Thursday, 24 September 2026, 11:59 PM",
        time_limit="1 hour",
        review_state="blocked",
        attempts=[QuizAttempt(state="Finished", grade="9.69", review_state="blocked")],
    )
    review = QuizReviewResult(
        quiz_id=179366,
        review_state="blocked",
        reason="Review is not permitted by lecturer settings.",
    )

    with patch.object(
        server, "lms_list_quizzes", new_callable=AsyncMock, return_value=summaries
    ):
        cli.main(["quizzes", "--course-id", "13150", "--json"])
        assert json.loads(capsys.readouterr().out)[0]["quiz_id"] == 179366
        cli.main(["quizzes"])
        assert "Quiz 1" in capsys.readouterr().out

    with patch.object(
        server, "lms_get_quiz_detail", new_callable=AsyncMock, return_value=detail
    ):
        cli.main(["quiz", "179366", "--json"])
        assert json.loads(capsys.readouterr().out)["time_limit"] == "1 hour"
        cli.main(["quiz", "179366"])
        assert "Quiz 1" in capsys.readouterr().out

    with patch.object(
        server, "lms_get_quiz_review", new_callable=AsyncMock, return_value=review
    ):
        cli.main(["quiz-review", "179366", "--json"])
        assert json.loads(capsys.readouterr().out)["review_state"] == "blocked"
        cli.main(["quiz-review", "179366"])
        assert "blocked" in capsys.readouterr().out.lower()
