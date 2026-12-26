# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.4.0] - 2026-12-26

### Added
- Course grade report tool `lms_get_course_grades(course_id)` and CLI `polms grades <COURSE_ID>` parsing Moodle `table.user-grade`.
- Course announcements tool `lms_list_announcements(course_id)` and CLI `polms announcements <COURSE_ID>` with explicit `no_forum` state when a course has no forum.
- Read-only quiz tools (`lms_list_quizzes`, `lms_get_quiz_detail`, `lms_get_quiz_review`) and CLI subcommands (`quizzes`, `quiz`, `quiz-review`) strictly honoring Moodle's server-side review gate (`available`, `pending`, `blocked`).
- Streaming material download (`lms_download_material` / `polms download`) saving original files to private `0600` cache (`LMS_POLINEMA_MAX_DOWNLOAD_MB`, default `50` MB, `0` for unlimited) and material reader (`lms_read_material` / `polms read`) for `mod/page`, `mod/folder`, `text/*`, and binary fallback.
- Short-TTL in-memory detail caching (`LMS_POLINEMA_DETAIL_CACHE_TTL_SECONDS`, default `120`s) for assignment and quiz detail fetches.

### Changed
- Included quiz close windows in `lms_check_deadlines` (`DeadlineItem.item_type` defaults to `"assignment"` for backward compatibility).

### Fixed
- Enforced positive integer validation (`> 0`) on Moodle resource ID parameters across MCP tools.
- Tightened `is_owned_entry()` in `setup_clients.py` to match normalized executable basenames and argument tokens instead of loose substrings.

## [0.3.1] - 2026-12-26

### Changed
- Clarified interactive authentication prompts in `polms auth` and `polms setup` to explicitly ask for `SIAKAD NIM` and `SIAKAD Password`.
- Added an opt-in prompt at the end of `polms setup` to install `polms` onto `PATH` via `uv tool install --upgrade polms` when `uv` is available and `polms` is not yet installed globally.
- Added a deprecation warning to `stderr` in the legacy root `auth.py` wrapper directing users to `polms auth`.
- Configured `server.json` manifest and automated checksum-verified GitHub OIDC publishing to the Official MCP Registry (`registry.modelcontextprotocol.io`), plus added a redacted terminal demo GIF and `uv tool install` instructions to `README.md`.
- Upgraded locked `mcp` SDK to `2.4.1`, bumped `uv_build` constraint to `>=0.14.0,<0.15`, and enabled `slots=True` on internal frozen dataclasses.

### Fixed
- Declared explicit `destructive_hint=False` and `idempotent_hint=True` on all read-only MCP tool annotations.
- Narrowed `.gitignore` by removing the overly broad `docs/` entry and aligned stale test module docstrings to `polms`.

## [0.3.0] - 2026-12-21

### Added
- Packaged CLI entrypoint `polms` (keeping `lms-polinema-mcp` as a backward-compatible alias) with structured `--help`, typo suggestions, and one-off subcommands (`courses`, `assignments`, `assignment`, `materials`, `deadlines` with `--json`).
- Interactive 1-command setup wizard (`polms setup`) with `--dry-run`, absolute `uvx`/`polms` launcher resolution, UTF-8 BOM tolerance, ownership checks preserving `"env"` overrides, timestamped `0600` `.bak` backups, and manual JSON fallback for Claude Desktop, Claude Code, Grok Build (Cursor), and Antigravity.
- Environment diagnostic command (`polms doctor`) verifying `~/.lms_polinema/` permissions, credentials health, live SIAKAD TLS handshake, Moodle/SPADA sessions, and MCP client registration.
- GitHub Actions PyPI OIDC Trusted Publishing workflow triggered on published GitHub Releases.

### Changed
- Renamed PyPI distribution package to `polms` while retaining the `lms_polinema_mcp` import module, `~/.lms_polinema/` storage path, and `LMS_POLINEMA_*` environment variable prefix.
- Moved interactive authentication into `polms auth` and kept root `auth.py` as a thin backward-compatible wrapper.
- Aligned author and license attribution to `Mohammad Hafidz Rafi' Rabbani`.

### Fixed
- Restricted `lms_list_materials` to actual material module types (`resource`, `folder`, `url`, `page`), excluding `quiz` and `forum`.
- Raised `ParseError` in `MoodleScraper.get_course_modules` on HTTP/network errors instead of returning `[]`, while keeping per-course isolation in `get_all_assignments`.
- Scoped assignment title extraction in `MoodleScraper.get_assignment_detail` to `#region-main h2` / `[role="main"] h2` before generic heading fallbacks.

## [0.2.2] - 2026-12-21

### Fixed
- Verified credentials with SIAKAD in `auth.py` before overwriting `~/.lms_polinema/credentials.json`.
- Stopped caching empty SPADA course responses for 30 minutes on transient portal glitches.
- Normalized empty `LMS_POLINEMA_CA_BUNDLE` values, enforced positive timeout and non-negative TTL settings, and rejected userinfo/query/fragment components on base URLs.
- Rejected dangling symlinks cleanly in `CredentialStore.load()` and `exists()`.
- Scoped assignment submission table parsing to `.submissionstatustable` before falling back to generic tables.
- Populated `serverInfo.version` in MCP handshake metadata from package `__version__`.

## [0.2.1] - 2026-12-20

### Security
- Enabled TLS verification by default for `siakad.polinema.ac.id` with optional `LMS_POLINEMA_CA_BUNDLE` support across all hosts.
- Enforced HTTPS on configured base URLs, SLC gateway handshakes, and Moodle/attachment links with parsed host, port, and scheme checks.
- Scoped session cookies to exact HTTPS hostnames, restricted forwarded SSO cookies, refused symlinks, and made credential/session writes atomic (`fchmod` `0o600`).
- Stopped logging raw student NIM during authentication.

### Fixed
- Made Moodle session validation asynchronous with version-guarded caching and single-flight refresh locking.
- Added Moodle login-redirect detection with retry-once recovery and clean sibling task cancellation.
- Expanded `~` in `LMS_POLINEMA_SESSION_DIR`, used monotonic clocks for TTL caches, enforced UTF-8 reads, and removed import-time directory creation.

### Changed
- Annotated all five MCP tools with `readOnlyHint: true`.
- Upgraded locked dependencies (`mcp` 2.4.0, `httpx` 0.29.0, `pydantic` 2.14.4) and migrated dev tooling to PEP 735 `[dependency-groups]`.
- Updated `README.md` and `.env.example` to accurately document process-env configuration, TLS behavior, and known limitations.

### Removed
- Unused `lxml` dependency and dead `NetworkError` exception.

## [0.2.0] - 2026-09-24

### Changed
- Migrated authentication and session refresh from Playwright/Chromium to pure async HTTP (`httpx`).
- Narrowed exception handling across auth and scraper services.
- Used a cross-platform desktop browser `User-Agent` header for SIAKAD login requests.

### Removed
- `playwright` dependency and Chromium browser download requirement.

## [0.1.1] - 2026-09-17

### Changed
- Offloaded session refresh to a worker thread and bounded Moodle scraper concurrency.
- Derived HTTP client `User-Agent` version from package metadata.

### Fixed
- Improved headless SSO and Moodle session handshake reliability, including login alert visibility checks.

### Security
- Hardened credential and session file permissions (`0o600` / `0o700`) and enforced HTTPS for SIAKAD login.

## [0.1.0] - 2026-09-15

### Added
- Initial MCP server with five read-only tools: `lms_list_courses`, `lms_list_assignments`, `lms_get_assignment_detail`, `lms_list_materials`, and `lms_check_deadlines`.
- Automated Playwright-based session refresh across SIAKAD, SPADA, and Moodle, plus interactive `auth.py` setup.
- In-memory TTL caching and `LMS_POLINEMA_*` environment variable configuration.

[Unreleased]: https://github.com/hafidzrafi/lms-polinema-mcp/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/hafidzrafi/lms-polinema-mcp/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/hafidzrafi/lms-polinema-mcp/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/hafidzrafi/lms-polinema-mcp/compare/v0.2.2...v0.3.0
[0.2.2]: https://github.com/hafidzrafi/lms-polinema-mcp/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/hafidzrafi/lms-polinema-mcp/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/hafidzrafi/lms-polinema-mcp/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/hafidzrafi/lms-polinema-mcp/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/hafidzrafi/lms-polinema-mcp/releases/tag/v0.1.0
