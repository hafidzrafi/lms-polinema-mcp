"""Unit tests for material download/read security, streaming limits, and caching."""

import json
import os
import stat
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from lms_polinema_mcp import cli, server
from lms_polinema_mcp.cache import TTLCache
from lms_polinema_mcp.config import Settings, settings
from lms_polinema_mcp.models.assignment import AssignmentDetail
from lms_polinema_mcp.models.material import (
    DownloadedMaterial,
    MaterialContent,
)
from lms_polinema_mcp.models.quiz import QuizDetail
from lms_polinema_mcp.services.moodle import MoodleScraper

_PAGE_HTML = """
<html><body>
<div id="region-main">
  <h2>Week 04 Notes</h2>
  <div class="box generalbox">
    <p>REST API design principles and status codes.</p>
  </div>
</div>
</body></html>
"""

_FOLDER_HTML = """
<html><body>
<div id="region-main">
  <h2>Slide Pack</h2>
  <a href="https://lmsslc.polinema.ac.id/pluginfile.php/12/mod_folder/content/0/week1.pdf">
    week1.pdf
  </a>
  <a href="https://lmsslc.polinema.ac.id/pluginfile.php/12/mod_folder/content/0/week2.pptx">
    week2.pptx
  </a>
</div>
</body></html>
"""

_ASSIGN_HTML = """
<html><body>
<div id="region-main">
  <h2>Jobsheet 1</h2>
  <div class="submissionstatustable">
    <table class="generaltable">
      <tr><th>Submission status</th><td>No attempt</td></tr>
      <tr><th>Due date</th><td>Fri, 25 Sep 2026</td></tr>
    </table>
  </div>
</div>
</body></html>
"""


class _FakeStreamResponse:
    def __init__(
        self,
        url: str,
        chunks: list[bytes],
        headers: dict[str, str],
        status_code: int = 200,
    ) -> None:
        self.url = httpx.URL(url)
        self._chunks = chunks
        self.headers = httpx.Headers(headers)
        self.status_code = status_code
        self.text = b"".join(chunks).decode("utf-8", errors="replace")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "err",
                request=httpx.Request("GET", str(self.url)),
                response=httpx.Response(self.status_code),
            )

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk

    async def __aenter__(self) -> "_FakeStreamResponse":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


def test_config_material_and_detail_cache_defaults(tmp_path: Path):
    cfg = Settings(session_dir=tmp_path)
    assert cfg.detail_cache_ttl_seconds == 120
    assert cfg.max_download_mb == 50
    assert cfg.cache_dir == tmp_path / "cache"

    cfg_empty = Settings(session_dir=tmp_path, cache_dir="")  # type: ignore[arg-type]
    assert cfg_empty.cache_dir == tmp_path / "cache"


@pytest.mark.asyncio
async def test_download_and_read_reject_non_moodle_urls_and_disallowed_paths():
    client = AsyncMock(spec=httpx.AsyncClient)
    scraper = MoodleScraper(client)
    with pytest.raises(ValueError, match="Moodle HTTPS"):
        await scraper.download_material("https://evil.example.com/secret.pdf")
    with pytest.raises(ValueError, match="Moodle HTTPS"):
        await scraper.read_material(
            "http://lmsslc.polinema.ac.id/mod/page/view.php?id=1"
        )
    with pytest.raises(ValueError, match="allowed Moodle resource path"):
        await scraper.download_material(
            "https://lmsslc.polinema.ac.id/mod/url/view.php?id=99&redirect=1"
        )
    with pytest.raises(ValueError, match="allowed Moodle resource path"):
        await scraper.read_material(
            "https://lmsslc.polinema.ac.id/mod/quiz/review.php?attempt=1"
        )
    client.get.assert_not_called()


@pytest.mark.asyncio
async def test_download_material_sanitizes_filename_sets_0600_and_enforces_limit(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(settings, "cache_dir", tmp_path / "cache")
    monkeypatch.setattr(settings, "max_download_mb", 1)

    url = "https://lmsslc.polinema.ac.id/pluginfile.php/10/mod_resource/content/1/file.pdf"
    pdf_bytes = b"%PDF-1.4\nhello world"

    client = AsyncMock(spec=httpx.AsyncClient)
    client.stream = lambda method, target_url, **kw: _FakeStreamResponse(
        url=target_url,
        chunks=[pdf_bytes[:5], pdf_bytes[5:]],
        headers={
            "content-type": "application/pdf",
            "content-disposition": 'attachment; filename="../../etc/passwd.pdf"',
        },
    )

    result = await MoodleScraper(client).download_material(url)
    saved = Path(result.local_path)
    assert saved.parent.parent == (tmp_path / "cache").resolve()
    assert saved.name == "passwd.pdf"
    assert saved.read_bytes() == pdf_bytes
    assert result.size_bytes == len(pdf_bytes)
    if os.name == "posix":
        assert stat.S_IMODE(saved.stat().st_mode) == 0o600

    # Cross-origin redirect blocked BEFORE following
    client.stream = lambda method, target_url, **kw: _FakeStreamResponse(
        url=target_url,
        chunks=[],
        headers={"location": "http://169.254.169.254/latest/meta-data/"},
        status_code=302,
    )
    with pytest.raises(ValueError, match="Blocked redirect"):
        await MoodleScraper(client).download_material(url)

    # Symlink target refusal on explicit dest_dir
    out_dir = tmp_path / "explicit"
    out_dir.mkdir()
    real_target = tmp_path / "other.pdf"
    real_target.write_bytes(b"keep")
    (out_dir / "file.pdf").symlink_to(real_target)
    client.stream = lambda method, target_url, **kw: _FakeStreamResponse(
        url=target_url,
        chunks=[pdf_bytes],
        headers={"content-type": "application/pdf"},
    )
    with pytest.raises(OSError, match="symlink"):
        await MoodleScraper(client).download_material(url, dest_dir=out_dir)

    # HTML wrapper cycle detection (A -> B -> A)
    url_a = "https://lmsslc.polinema.ac.id/mod/resource/view.php?id=1"
    url_b = (
        "https://lmsslc.polinema.ac.id/pluginfile.php/1/mod_resource/content/0/a.html"
    )

    def cycle_stream(method, target_url, **kw):
        nxt = url_b if target_url == url_a else url_a
        body = f'<div id="region-main"><a href="{nxt}">next</a></div>'.encode()
        return _FakeStreamResponse(
            url=target_url, chunks=[body], headers={"content-type": "text/html"}
        )

    client.stream = cycle_stream
    from lms_polinema_mcp.exceptions import ParseError

    with pytest.raises(ParseError):
        await MoodleScraper(client).download_material(url_a)

    # Exceeding max_download_mb aborts streaming and leaves no partial/tmp file
    big_chunk = b"x" * (600 * 1024)
    client.stream = lambda method, target_url, **kw: _FakeStreamResponse(
        url=target_url,
        chunks=[big_chunk, big_chunk],
        headers={"content-type": "application/pdf"},
    )
    with pytest.raises(ValueError, match="exceeds"):
        await MoodleScraper(client).download_material(
            "https://lmsslc.polinema.ac.id/pluginfile.php/10/mod_resource/content/1/huge.pdf"
        )
    assert list((tmp_path / "cache").rglob("*.tmp")) == []


@pytest.mark.asyncio
async def test_read_material_handles_page_folder_text_and_binary(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(settings, "cache_dir", tmp_path / "cache")
    client = AsyncMock(spec=httpx.AsyncClient)

    # 1. mod/page with truncation
    page_url = "https://lmsslc.polinema.ac.id/mod/page/view.php?id=44"
    client.get.return_value = httpx.Response(
        200, text=_PAGE_HTML, request=httpx.Request("GET", page_url)
    )
    page_res = await MoodleScraper(client).read_material(page_url, max_chars=20)
    assert page_res.kind == "page"
    assert page_res.truncated is True
    assert len(page_res.text) == 20

    # 2. mod/folder listing
    folder_url = "https://lmsslc.polinema.ac.id/mod/folder/view.php?id=45"
    client.get.return_value = httpx.Response(
        200, text=_FOLDER_HTML, request=httpx.Request("GET", folder_url)
    )
    folder_res = await MoodleScraper(client).read_material(folder_url)
    assert folder_res.kind == "folder"
    assert [f.filename for f in folder_res.files] == ["week1.pdf", "week2.pptx"]

    # 3. text/plain resource -> truncated text read
    txt_url = "https://lmsslc.polinema.ac.id/pluginfile.php/1/mod_resource/content/0/notes.txt"
    client.stream = lambda method, target_url, **kw: _FakeStreamResponse(
        url=target_url,
        chunks=[b"0123456789abcdefghij"],
        headers={"content-type": "text/plain; charset=utf-8"},
    )
    txt_res = await MoodleScraper(client).read_material(txt_url, max_chars=10)
    assert txt_res.kind == "text"
    assert txt_res.text == "0123456789"
    assert txt_res.truncated is True

    # 4. Binary PDF -> downloads original file and returns local_path
    pdf_url = "https://lmsslc.polinema.ac.id/pluginfile.php/1/mod_resource/content/0/slide.pdf"
    client.stream = lambda method, target_url, **kw: _FakeStreamResponse(
        url=target_url,
        chunks=[b"%PDF-1.7\ncontent"],
        headers={"content-type": "application/pdf"},
    )
    bin_res = await MoodleScraper(client).read_material(pdf_url)
    assert bin_res.kind == "binary"
    assert bin_res.downloaded is not None
    assert Path(bin_res.downloaded.local_path).read_bytes() == b"%PDF-1.7\ncontent"

    with pytest.raises(ValueError, match="max_chars"):
        await MoodleScraper(client).read_material(txt_url, max_chars=0)
    with pytest.raises(ValueError, match="max_chars"):
        await MoodleScraper(client).read_material(txt_url, max_chars=500_000)


@pytest.mark.asyncio
async def test_detail_cache_avoids_duplicate_http_requests():
    client = AsyncMock(spec=httpx.AsyncClient)
    url = "https://lmsslc.polinema.ac.id/mod/assign/view.php?id=101"
    client.get.return_value = httpx.Response(
        200, text=_ASSIGN_HTML, request=httpx.Request("GET", url)
    )
    assign_cache: TTLCache[AssignmentDetail] = TTLCache(ttl_seconds=120)
    quiz_cache: TTLCache[QuizDetail] = TTLCache(ttl_seconds=120)
    scraper = MoodleScraper(
        client, assignment_cache=assign_cache, quiz_cache=quiz_cache
    )

    first = await scraper.get_assignment_detail(101)
    second = await scraper.get_assignment_detail(101)
    assert first == second
    assert client.get.await_count == 1

    quiz_url = "https://lmsslc.polinema.ac.id/mod/quiz/view.php?id=179366"
    client.get.reset_mock()
    client.get.return_value = httpx.Response(
        200,
        text='<div id="region-main"><h2>Quiz 1</h2></div>',
        request=httpx.Request("GET", quiz_url),
    )
    q1 = await scraper.get_quiz_detail(179366)
    q2 = await scraper.get_quiz_detail(179366)
    assert q1 == q2
    assert client.get.await_count == 1


def test_cli_download_and_read_commands(capsys):
    dl = DownloadedMaterial(
        filename="slide.pdf",
        local_path="/tmp/slide.pdf",
        content_type="application/pdf",
        size_bytes=1024,
        url="https://lmsslc.polinema.ac.id/pluginfile.php/1/slide.pdf",
    )
    mat = MaterialContent(
        url="https://lmsslc.polinema.ac.id/mod/page/view.php?id=1",
        title="Week 1",
        kind="page",
        text="Hello world",
        truncated=False,
    )
    with patch.object(
        server, "download_material_to", new_callable=AsyncMock, return_value=dl
    ):
        cli.main(["download", dl.url, "--json"])
        assert json.loads(capsys.readouterr().out)["filename"] == "slide.pdf"
        cli.main(["download", dl.url])
        assert "/tmp/slide.pdf" in capsys.readouterr().out

    with patch.object(
        server, "lms_read_material", new_callable=AsyncMock, return_value=mat
    ):
        cli.main(["read", mat.url, "--json"])
        assert json.loads(capsys.readouterr().out)["text"] == "Hello world"
        cli.main(["read", mat.url])
        assert "Hello world" in capsys.readouterr().out
