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
| `polms deadlines [--json]` | Show assignment deadlines across all enrolled courses |
| `polms serve` | Start the MCP stdio server explicitly |

Run `polms --help` or `polms <command> --help` for full options.

## MCP tools

| Tool | Parameters | Returns |
|---|---|---|
| `lms_list_courses` | none | Enrolled courses for the current semester |
| `lms_list_assignments` | `course_id` (`int`, optional) | Active assignment summaries, optionally filtered by Moodle course ID |
| `lms_get_assignment_detail` | `assignment_id` (`int`) | Instructions, attachment links, and submission status |
| `lms_list_materials` | `course_id` (`int`) | Course material links (`resource`, `folder`, `url`, `page`) |
| `lms_check_deadlines` | none | Deadline summary across all enrolled courses |

All five tools are annotated with `readOnlyHint: true`.

## Known limitations

- All data is retrieved via HTML scraping. Moodle rejects `/lib/ajax/service.php` with `servicenotavailable`, and `login/token.php` returns `invalidlogin` because student SSO accounts have no local Moodle password.
- All operations are read-only; assignment submission, grades, announcements, and quizzes are not yet implemented.
- `lms_list_materials` and `polms materials` return links and metadata only (not downloaded file contents).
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
