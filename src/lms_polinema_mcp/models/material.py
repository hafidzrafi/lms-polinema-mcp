"""Data models representing course materials, files, and resources in LMS Polinema."""

from typing import Literal

from pydantic import BaseModel, Field


class ModuleType:
    """Standard module activity type identifiers in Moodle."""

    RESOURCE = "resource"
    FOLDER = "folder"
    URL = "url"
    PAGE = "page"
    FORUM = "forum"
    QUIZ = "quiz"
    ASSIGN = "assign"

    MATERIAL_TYPES: frozenset[str] = frozenset({RESOURCE, FOLDER, URL, PAGE})


class CourseMaterial(BaseModel):
    """Educational material or non-assignment activity item within a course."""

    id: int | None = None
    name: str
    type: str
    url: str


class FolderFileItem(BaseModel):
    """Downloadable file entry listed inside a Moodle mod/folder page."""

    filename: str
    url: str


class DownloadedMaterial(BaseModel):
    """Metadata for an original material file downloaded to local 0o600 storage."""

    filename: str
    local_path: str
    content_type: str
    size_bytes: int
    url: str


class MaterialContent(BaseModel):
    """Structured content returned by lms_read_material."""

    url: str
    title: str = ""
    kind: Literal["page", "folder", "text", "binary"]
    text: str = ""
    truncated: bool = False
    files: list[FolderFileItem] = Field(default_factory=list)
    downloaded: DownloadedMaterial | None = None
