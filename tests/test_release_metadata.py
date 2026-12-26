"""Unit tests verifying release metadata and MCP Registry manifest parity."""

import json
import tomllib
from pathlib import Path

from lms_polinema_mcp import __version__

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_server_json_matches_package_metadata():
    pyproject = tomllib.loads(
        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    project = pyproject["project"]
    project_version = project["version"]
    assert __version__ == project_version

    manifest = json.loads((REPO_ROOT / "server.json").read_text(encoding="utf-8"))
    assert (
        manifest["$schema"]
        == "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
    )
    assert manifest["name"] == "io.github.hafidzrafi/lms-polinema-mcp"
    assert manifest["version"] == project_version
    assert isinstance(manifest["title"], str) and 0 < len(manifest["title"]) <= 100
    assert (
        isinstance(manifest["description"], str)
        and 0 < len(manifest["description"]) <= 100
    )
    assert manifest["repository"]["url"] == project["urls"]["Repository"]
    assert manifest["repository"]["source"] == "github"

    packages = manifest["packages"]
    assert len(packages) == 1
    pkg = packages[0]
    assert pkg["registryType"] == "pypi"
    assert pkg["registryBaseUrl"] == "https://pypi.org"
    assert pkg["identifier"] == project["name"]
    assert pkg["version"] == project_version
    assert pkg["runtimeHint"] == "uvx"
    assert pkg["transport"] == {"type": "stdio"}


def test_readme_and_changelog_match_release_metadata():
    pyproject = tomllib.loads(
        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    project_version = pyproject["project"]["version"]
    manifest = json.loads((REPO_ROOT / "server.json").read_text(encoding="utf-8"))

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert f"<!-- mcp-name: {manifest['name']} -->" in readme

    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{project_version}]" in changelog
