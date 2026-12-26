"""Unit tests for course grades, announcements, and positive ID validation."""

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from lms_polinema_mcp import cli, server
from lms_polinema_mcp.exceptions import ParseError, SessionExpiredError
from lms_polinema_mcp.models.announcement import AnnouncementItem, AnnouncementsResult
from lms_polinema_mcp.models.grade import GradeItem
from lms_polinema_mcp.services.moodle import MoodleScraper

_GRADES_HTML = """
<html><body>
<table class="boxaligncenter generaltable user-grade">
  <thead>
    <tr>
      <th>Grade item</th><th>Calculated weight</th><th>Grade</th>
      <th>Range</th><th>Percentage</th><th>Feedback</th>
      <th>Contribution to course total</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td class="level1 column-leader"></td>
      <th class="level1 column-itemname">Pemrograman Berbasis Objek</th>
    </tr>
    <tr>
      <th class="level2 item column-itemname">Jobsheet 01 Submission</th>
      <td class="column-weight">10.00 %</td>
      <td class="column-grade">95.00</td>
      <td class="column-range">0-100</td>
      <td class="column-percentage">95.00 %</td>
      <td class="column-feedback">Good work</td>
      <td class="column-contributiontocoursetotal">9.50 %</td>
    </tr>
    <tr>
      <th class="level2 item column-itemname">Jobsheet 02 Submission</th>
      <td class="column-weight">0.00 % ( Empty )</td>
      <td class="column-grade">-</td>
      <td class="column-range">0-100</td>
      <td class="column-percentage">-</td>
      <td class="column-feedback"></td>
      <td class="column-contributiontocoursetotal">0.00 %</td>
    </tr>
    <tr>
      <th class="level1 baggt column-itemname">Course total</th>
      <td class="column-weight">-</td>
      <td class="column-grade">95.00</td>
      <td class="column-range">0-100</td>
      <td class="column-percentage">95.00 %</td>
      <td class="column-feedback"></td>
      <td class="column-contributiontocoursetotal">-</td>
    </tr>
  </tbody>
</table>
</body></html>
"""

_COURSE_NO_FORUM_HTML = """
<html><body>
  <a href="https://lmsslc.polinema.ac.id/mod/assign/view.php?id=10">
    <span class="instancename">Jobsheet 1 Assignment</span>
  </a>
</body></html>
"""

_COURSE_WITH_FORUM_HTML = """
<html><body>
  <a href="https://lmsslc.polinema.ac.id/mod/forum/view.php?id=54">
    <span class="instancename">Q&A Discussion Forum</span>
  </a>
  <a href="https://lmsslc.polinema.ac.id/mod/forum/view.php?id=55">
    <span class="instancename">Pengumuman Kuliah Forum</span>
  </a>
</body></html>
"""

_FORUM_LIST_HTML = """
<html><body>
<table class="forumheaderlist">
  <tbody>
    <tr class="discussion">
      <td class="topic starter">
        <a href="https://lmsslc.polinema.ac.id/mod/forum/discuss.php?d=901">
          UTS Schedule Update
        </a>
      </td>
      <td class="author"><a href="#">Dr. Lecturer</a></td>
      <td class="lastpost"><a href="#">Fri, 10 Oct 2026, 09:00</a></td>
    </tr>
  </tbody>
</table>
</body></html>
"""

_DISCUSS_HTML = """
<html><body>
<div class="forumpost">
  <div class="subject">UTS Schedule Update</div>
  <div class="author">
    by <a href="#">Dr. Lecturer</a> - <time>Fri, 10 Oct 2026, 09:00</time>
  </div>
  <div class="posting">UTS is moved to Room 7.1 at 08:00 WIB.</div>
</div>
</body></html>
"""


def _mock_response(html: str, url: str, status: int = 200) -> httpx.Response:
    req = httpx.Request("GET", url)
    return httpx.Response(status, text=html, request=req)


@pytest.mark.asyncio
async def test_get_course_grades_parses_user_grade_table():
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _mock_response(
        _GRADES_HTML,
        "https://lmsslc.polinema.ac.id/grade/report/user/index.php?id=13150",
    )
    items = await MoodleScraper(client).get_course_grades(13150)

    assert len(items) == 3
    assert items[0] == GradeItem(
        item_name="Jobsheet 01 Submission",
        weight="10.00 %",
        grade="95.00",
        range="0-100",
        percentage="95.00 %",
        feedback="Good work",
        contribution="9.50 %",
        is_total=False,
    )
    assert items[1].grade == "-"
    assert items[1].feedback == ""
    assert items[2].item_name == "Course total"
    assert items[2].is_total is True


@pytest.mark.asyncio
async def test_get_course_grades_raises_on_login_redirect_and_http_error():
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _mock_response(
        "<html><body>login</body></html>",
        "https://lmsslc.polinema.ac.id/login/index.php",
    )
    with pytest.raises(SessionExpiredError):
        await MoodleScraper(client).get_course_grades(13150)

    client.get.side_effect = httpx.ConnectError("down")
    with pytest.raises(ParseError):
        await MoodleScraper(client).get_course_grades(13150)


@pytest.mark.asyncio
async def test_get_course_announcements_no_forum_and_parsed_discussions():
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _mock_response(
        _COURSE_NO_FORUM_HTML,
        "https://lmsslc.polinema.ac.id/course/view.php?id=13150",
    )
    empty = await MoodleScraper(client).get_course_announcements(13150)
    assert empty == AnnouncementsResult(
        course_id=13150, status="no_forum", announcements=[]
    )

    async def fake_get(url: str, **kwargs):
        if "course/view.php" in url:
            return _mock_response(_COURSE_WITH_FORUM_HTML, url)
        if "mod/forum/view.php?id=55" in url:
            return _mock_response(_FORUM_LIST_HTML, url)
        if "mod/forum/discuss.php" in url:
            return _mock_response(_DISCUSS_HTML, url)
        raise AssertionError(f"Unexpected URL: {url}")

    client.get.side_effect = fake_get
    result = await MoodleScraper(client).get_course_announcements(13150)
    assert result.status == "ok"
    assert len(result.announcements) == 1
    item = result.announcements[0]
    assert item == AnnouncementItem(
        discussion_id=901,
        title="UTS Schedule Update",
        author="Dr. Lecturer",
        posted_at="Fri, 10 Oct 2026, 09:00",
        url="https://lmsslc.polinema.ac.id/mod/forum/discuss.php?d=901",
        body="UTS is moved to Room 7.1 at 08:00 WIB.",
    )


@pytest.mark.asyncio
async def test_server_tools_reject_non_positive_ids():
    with pytest.raises(ValueError, match="positive"):
        await server.lms_get_course_grades(0)
    with pytest.raises(ValueError, match="positive"):
        await server.lms_list_announcements(-5)
    with pytest.raises(ValueError, match="positive"):
        await server.lms_list_materials(0)
    with pytest.raises(ValueError, match="positive"):
        await server.lms_get_assignment_detail(0)
    with pytest.raises(ValueError, match="positive"):
        await server.lms_list_assignments(course_id=-1)


def test_cli_grades_and_announcements_json_and_text(capsys):
    grades = [
        GradeItem(
            item_name="Jobsheet 01",
            weight="10 %",
            grade="95.00",
            range="0-100",
            percentage="95.00 %",
            feedback="",
            contribution="9.5 %",
            is_total=False,
        )
    ]
    ann = AnnouncementsResult(
        course_id=13150,
        status="no_forum",
        announcements=[],
    )
    with patch.object(
        server, "lms_get_course_grades", new_callable=AsyncMock, return_value=grades
    ):
        cli.main(["grades", "13150", "--json"])
        assert json.loads(capsys.readouterr().out)[0]["grade"] == "95.00"
        cli.main(["grades", "13150"])
        assert "Jobsheet 01" in capsys.readouterr().out

    with patch.object(
        server, "lms_list_announcements", new_callable=AsyncMock, return_value=ann
    ):
        cli.main(["announcements", "13150", "--json"])
        assert json.loads(capsys.readouterr().out)["status"] == "no_forum"
        cli.main(["announcements", "13150"])
        ann_out = capsys.readouterr().out
        assert "no_forum" in ann_out.lower() or "No announcement" in ann_out
