# lms-polinema-mcp

MCP server for LMS Polinema that exposes enrolled courses, assignments, deadlines, and course modules to MCP clients over stdio. It authenticates through Polinema's institutional single sign-on chain (SIAKAD, SLC/SPADA, and LMSSLC Moodle) using pure HTTP requests and HTML scraping.

## Requirements

- Python `>= 3.11`
- [uv](https://docs.astral.sh/uv/)

## Setup

```bash
git clone https://github.com/hafidzrafi/lms-polinema-mcp.git
cd lms-polinema-mcp
uv sync
```

Run the interactive setup script once to save credentials and capture initial session cookies:

```bash
uv run auth.py
```

Credentials are stored as plaintext JSON at `~/.lms_polinema/credentials.json` with POSIX `0600` permissions (directory `0700`).

## Configuration

Add the server to your MCP client configuration:

```json
{
  "mcpServers": {
    "lms-polinema": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/lms-polinema-mcp", "lms-polinema-mcp"]
    }
  }
}
```

Or invoke the virtualenv Python directly:

- macOS / Linux: `.venv/bin/python -m lms_polinema_mcp.server`
- Windows: `.venv\Scripts\python.exe -m lms_polinema_mcp.server`

Settings are configured via process environment variables (for example under `"env"` in your MCP client config). Working-directory `.env` files are intentionally not auto-loaded so launching from an untrusted repo cannot override base URLs or TLS checks. See [`.env.example`](.env.example) for a template.

| Variable | Default | Description |
|---|---|---|
| `LMS_POLINEMA_SIAKAD_BASE_URL` | `https://siakad.polinema.ac.id` | SIAKAD login portal URL (`https://` required) |
| `LMS_POLINEMA_SPADA_BASE_URL` | `https://slc.polinema.ac.id/spada` | SPADA course portal URL (`https://` required) |
| `LMS_POLINEMA_MOODLE_BASE_URL` | `https://lmsslc.polinema.ac.id` | Moodle LMS URL (`https://` required) |
| `LMS_POLINEMA_SESSION_DIR` | `~/.lms_polinema` | Directory for credentials and session JSON files |
| `LMS_POLINEMA_HTTP_TIMEOUT` | `20.0` | HTTP request timeout in seconds |
| `LMS_POLINEMA_CA_BUNDLE` | unset (`None`) | Optional PEM CA bundle path; enables TLS verification for all hosts when set |
| `LMS_POLINEMA_HTTP_VERIFY_SSL` | unset (`None`) | Global TLS override; when unset, TLS is verified for every host outside `INSECURE_SSL_HOSTS` |
| `LMS_POLINEMA_INSECURE_SSL_HOSTS` | `["lmsslc.polinema.ac.id","slc.polinema.ac.id"]` | Hosts permitted to skip TLS verification due to missing intermediate CAs |
| `LMS_POLINEMA_COURSE_CACHE_TTL_SECONDS` | `1800` | In-memory course list cache lifetime in seconds |
| `LMS_POLINEMA_SESSION_CACHE_TTL_SECONDS` | `300` | In-memory session validation cache lifetime in seconds |

## Usage

| Tool | Parameters | Returns |
|---|---|---|
| `lms_list_courses` | none | Enrolled courses for the current semester |
| `lms_list_assignments` | `course_id` (`int`, optional) | Active assignment summaries, optionally filtered by Moodle course ID |
| `lms_get_assignment_detail` | `assignment_id` (`int`) | Instructions, attachment links, and submission status |
| `lms_list_materials` | `course_id` (`int`) | Non-assignment module links and metadata |
| `lms_check_deadlines` | none | Deadline summary across all enrolled courses |

All five tools are annotated with `readOnlyHint: true`.

## Known limitations

- All data is retrieved via HTML scraping. Moodle rejects `/lib/ajax/service.php` with `servicenotavailable`, and `login/token.php` returns `invalidlogin` because student SSO accounts have no local Moodle password.
- All operations are read-only; assignment submission, grades, announcements, and quizzes are not yet implemented.
- `lms_list_materials` returns links and metadata only (not downloaded file contents), and currently includes all non-assignment modules (including `quiz` and `forum`).
- Courses without an active Moodle bridge link configured by the lecturer return `moodle_id: null`.
- Sessions expire after inactivity and re-authenticate automatically using stored credentials.
- TLS verification is enabled for `siakad.polinema.ac.id` and skipped by default only for `slc.polinema.ac.id` and `lmsslc.polinema.ac.id` because their certificate chains miss an intermediate CA in default trust stores. Set `LMS_POLINEMA_CA_BUNDLE` to enforce full verification across all hosts.
- POSIX `0600`/`0700` file permissions do not restrict Windows ACLs; protect `~/.lms_polinema/` manually on Windows hosts.
- Upstream `httpx` through `0.29.0` has known decompression advisories (`CVE-2026-142228`, `CVE-2026-142229`); upgrade once a patched release is published.

## Development

```bash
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
