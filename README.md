<!-- mcp-name: io.github.hafidzrafi/lms-polinema-mcp -->

# polms (lms-polinema-mcp)

CLI and MCP server for LMS Polinema that exposes enrolled courses, assignments, deadlines, and course materials over both command-line output and MCP stdio. It authenticates through Polinema's institutional single sign-on chain (SIAKAD, SLC/SPADA, and LMSSLC Moodle) using pure HTTP requests and HTML scraping.

![polms CLI demo](https://raw.githubusercontent.com/hafidzrafi/lms-polinema-mcp/main/assets/demo.gif)

## Requirements

- Python `>= 3.11`
- [uv](https://docs.astral.sh/uv/) (or `pipx` / `pip`)

## Setup

Run the interactive setup wizard to verify your SIAKAD login, save credentials (`0600` JSON at `~/.lms_polinema/credentials.json`), register the MCP server in detected clients (Claude Desktop, Claude Code, Grok Build / Cursor, Antigravity), and optionally install `polms` onto your `PATH`:

```bash
uvx polms@latest setup
```

To install or upgrade the `polms` CLI directly on your `PATH` (so you can run `polms courses` or `polms deadlines` without `uvx`), run `uv tool install polms` (and later `uv tool upgrade polms`). Pass `--dry-run` to `polms setup` to preview changes without modifying client configs, or run `polms doctor` afterward to verify permissions, TLS, sessions, and client registration. Without `uv`, install via `pipx install polms` (or `pip install polms`) and run `polms setup`.

## Manual MCP configuration

For clients not auto-detected by `polms setup`, add this entry to your MCP client configuration (replace `uvx` with the absolute path from `which uvx` if your desktop app does not inherit your shell `PATH`):

```json
{
  "mcpServers": {
    "lms-polinema": {
      "command": "uvx",
      "args": ["polms"]
    }
  }
}
```

All environment overrides are optional and read from process environment variables (for example under `"env"` in your MCP client config; working-directory `.env` files are intentionally not auto-loaded). See [`.env.example`](.env.example) for the full list, including `LMS_POLINEMA_CA_BUNDLE` to enforce TLS verification across all hosts.

## CLI usage

Invoking `polms` (or the backward-compatible `lms-polinema-mcp` alias) without arguments starts the MCP stdio server. Pass a subcommand for one-off queries or diagnostics:

| Command | Description |
|---|---|
| `polms setup [--dry-run] [--skip-auth] [--client NAME]` | Authenticate and register `polms` in MCP client configs |
| `polms auth` | Authenticate against SIAKAD and update stored credentials |
| `polms doctor [--json]` | Check permissions, credentials, SIAKAD TLS, sessions, and clients |
| `polms courses [--json]` | List enrolled courses for the current semester |
| `polms assignments [--course-id ID] [--json]` | List active assignments, optionally filtered by Moodle course ID |
| `polms assignment <ID> [--json]` | Show assignment instructions, attachments, and submission status |
| `polms materials <COURSE_ID> [--json]` | List course material links (`resource`, `folder`, `url`, `page`) |
| `polms deadlines [--json]` | Show assignment and quiz deadlines across all enrolled courses |
| `polms grades <COURSE_ID> [--json]` | Show grade report rows for a Moodle course |
| `polms announcements <COURSE_ID> [--json]` | List course forum announcements (`no_forum` if absent) |
| `polms quizzes [--course-id ID] [--json]` | List quizzes with open/close windows and review status |
| `polms quiz <QUIZ_ID> [--json]` | Show read-only quiz metadata and attempt summary |
| `polms quiz-review <QUIZ_ID> [--attempt-id ID] [--json]` | Read quiz review questions when permitted by Moodle |
| `polms download <URL> [--output DIR] [--json]` | Download an original Moodle file to private `0600` storage |
| `polms read <URL> [--max-chars N] [--json]` | Read Moodle page/folder/text content or download binary files |
| `polms serve` | Start the MCP stdio server explicitly |

Run `polms --help` or `polms <command> --help` for full options.

## MCP tools

| Tool | Parameters | Returns |
|---|---|---|
| `lms_list_courses` | none | Enrolled courses for the current semester |
| `lms_list_assignments` | `course_id` (`int`, optional) | Active assignment summaries, optionally filtered by Moodle course ID |
| `lms_get_assignment_detail` | `assignment_id` (`int`) | Instructions, attachment links, and submission status |
| `lms_list_materials` | `course_id` (`int`) | Course material links (`resource`, `folder`, `url`, `page`) |
| `lms_check_deadlines` | none | Assignment and quiz deadline summary across enrolled courses |
| `lms_get_course_grades` | `course_id` (`int`) | Course grade report rows (`table.user-grade`) |
| `lms_list_announcements` | `course_id` (`int`) | Course forum announcements (`no_forum` when absent) |
| `lms_list_quizzes` | `course_id` (`int`, optional) | Read-only quiz summaries, windows, and review states |
| `lms_get_quiz_detail` | `quiz_id` (`int`) | Quiz metadata and student attempt history (`view.php`) |
| `lms_get_quiz_review` | `quiz_id` (`int`), `attempt_id` (`int`, optional) | Quiz review questions/feedback when Moodle review gate allows |
| `lms_download_material` | `url` (`str`) | Downloads original Moodle file to private `0600` cache and returns local path |
| `lms_read_material` | `url` (`str`), `max_chars` (`int`, optional) | Extracts text from page/folder/text resources or downloads binary files to cache |

All ten pure query tools are annotated with `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, and `openWorldHint: true`; `lms_download_material` and `lms_read_material` use `readOnlyHint: false, destructiveHint: false` because they write downloaded files into the local `~/.lms_polinema/cache/` directory.

## Known limitations

- All data is retrieved via HTML scraping. Moodle rejects `/lib/ajax/service.php` with `servicenotavailable`, and `login/token.php` returns `invalidlogin` because student SSO accounts have no local Moodle password.
- All operations are read-only; assignment submission and quiz attempt writes are not yet implemented.
- `lms_read_material` extracts text from `mod/page`, `mod/folder`, and `text/*` resources; binary files (PDF, PPTX, DOCX) are downloaded verbatim to `~/.lms_polinema/cache/` (`0600`) and returned as a local path for the host client to read natively.
- `lms_get_quiz_review` strictly honors Moodle's server-side review gate (`available`, `pending`, `blocked`) and never attempts to bypass lecturer restrictions.
- Courses without an active Moodle bridge link configured by the lecturer return `moodle_id: null`.
- Sessions expire after inactivity and re-authenticate automatically using stored credentials.
- TLS verification is enabled for `siakad.polinema.ac.id` and skipped by default only for `slc.polinema.ac.id` and `lmsslc.polinema.ac.id` because their certificate chains miss an intermediate CA in default trust stores. Set `LMS_POLINEMA_CA_BUNDLE` to enforce full verification across all hosts.
- POSIX `0600`/`0700` file permissions do not restrict Windows ACLs; protect `~/.lms_polinema/` manually on Windows hosts.
- Upstream `httpx` through `0.29.0` has known decompression advisories (`CVE-2026-142228`, `CVE-2026-142229`); upgrade once a patched release is published.

## Development

```bash
git clone https://github.com/hafidzrafi/lms-polinema-mcp.git
cd lms-polinema-mcp
uv sync
uv run ruff check --select E,F,I,UP,B,SIM,RUF .
uv run ruff format --check .
uv run ty check
uv run pytest
uv build
```

## Disclaimer

This project is an independent utility and is not affiliated with or endorsed by State Polytechnic of Malang (Polinema).

## License

MIT. See [LICENSE](LICENSE).
