"""Command-line interface for polms (LMS Polinema CLI and MCP server)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import difflib
import getpass
import json
import logging
import os
import subprocess
import sys
from collections.abc import Sequence
from typing import NoReturn

import httpx

from lms_polinema_mcp import __version__, server
from lms_polinema_mcp.auth.credentials import CredentialStore
from lms_polinema_mcp.auth.refresh import SessionRefresher
from lms_polinema_mcp.auth.session import SessionManager
from lms_polinema_mcp.config import settings
from lms_polinema_mcp.doctor import has_failures, run_diagnostics
from lms_polinema_mcp.exceptions import AuthenticationError, LMSError
from lms_polinema_mcp.setup_clients import (
    SUPPORTED_CLIENTS,
    apply_client_update,
    build_manual_config_snippet,
    build_server_entry,
    detect_clients,
    find_durable_executable,
    plan_client_update,
)

SUBCOMMANDS: tuple[str, ...] = (
    "serve",
    "auth",
    "setup",
    "doctor",
    "courses",
    "assignments",
    "assignment",
    "materials",
    "deadlines",
    "grades",
    "announcements",
    "quizzes",
    "quiz",
    "quiz-review",
    "download",
    "read",
)


class _HelpfulArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that suggests close subcommand matches on typos."""

    def error(self, message: str) -> NoReturn:
        if "invalid choice:" in message:
            parts = message.split("invalid choice:", 1)[1].strip()
            token = parts.split("(", 1)[0].strip().strip("'\"")
            matches = difflib.get_close_matches(token, SUBCOMMANDS, n=1, cutoff=0.5)
            if matches:
                message = f"Unknown command '{token}'. Did you mean '{matches[0]}'?"
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\n")


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI argument parser with structured help."""
    parser = _HelpfulArgumentParser(
        prog="polms",
        description=(
            "CLI and MCP server for LMS State Polytechnic of Malang (Polinema). "
            "Running without a subcommand starts the MCP stdio server."
        ),
        epilog=(
            "Examples:\n"
            "  polms setup                 Interactive auth and MCP client setup\n"
            "  polms setup --dry-run       Preview MCP client config changes\n"
            "  polms doctor                Check creds, TLS, session, and clients\n"
            "  polms courses --json        List enrolled courses as JSON\n"
            "  polms deadlines             Show upcoming assignment deadlines\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"polms {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    subparsers.add_parser(
        "serve",
        help="Start the MCP server over stdio (default when no command is given).",
    )
    subparsers.add_parser(
        "auth",
        help="Prompt for NIM and password, verify SIAKAD login, and save credentials.",
    )

    setup_parser = subparsers.add_parser(
        "setup",
        help="Authenticate and register polms in detected MCP client configs.",
    )
    setup_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview target config paths and changes without writing files.",
    )
    setup_parser.add_argument(
        "--skip-auth",
        action="store_true",
        help="Skip interactive credential setup and configure MCP clients only.",
    )
    setup_parser.add_argument(
        "--client",
        choices=[*SUPPORTED_CLIENTS, "all"],
        default="all",
        help="Limit MCP registration to one client (default: all detected).",
    )

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Check permissions, credentials, SIAKAD TLS, sessions, and clients.",
    )
    doctor_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit diagnostic results as JSON.",
    )

    courses_parser = subparsers.add_parser(
        "courses",
        help="List enrolled courses for the current semester.",
    )
    courses_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    assignments_parser = subparsers.add_parser(
        "assignments",
        help="List active assignments across enrolled courses.",
    )
    assignments_parser.add_argument(
        "--course-id",
        type=int,
        default=None,
        help="Filter assignments to a specific Moodle course ID.",
    )
    assignments_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    assignment_parser = subparsers.add_parser(
        "assignment",
        help="Show instructions, attachments, and submission status for an assignment.",
    )
    assignment_parser.add_argument(
        "assignment_id",
        type=int,
        help="Moodle assignment ID.",
    )
    assignment_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    materials_parser = subparsers.add_parser(
        "materials",
        help="List course material links (resource, folder, url, page) for a course.",
    )
    materials_parser.add_argument(
        "course_id",
        type=int,
        help="Moodle course ID.",
    )
    materials_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    deadlines_parser = subparsers.add_parser(
        "deadlines",
        help="Show assignment deadlines across all enrolled courses.",
    )
    deadlines_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    grades_parser = subparsers.add_parser(
        "grades",
        help="Show grade report items for a specific Moodle course.",
    )
    grades_parser.add_argument(
        "course_id",
        type=int,
        help="Moodle course ID.",
    )
    grades_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    announcements_parser = subparsers.add_parser(
        "announcements",
        help="List course announcements from the Moodle course forum.",
    )
    announcements_parser.add_argument(
        "course_id",
        type=int,
        help="Moodle course ID.",
    )
    announcements_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    quizzes_parser = subparsers.add_parser(
        "quizzes",
        help="List quizzes across enrolled courses.",
    )
    quizzes_parser.add_argument(
        "--course-id",
        type=int,
        default=None,
        help="Filter quizzes to a specific Moodle course ID.",
    )
    quizzes_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    quiz_parser = subparsers.add_parser(
        "quiz",
        help="Show read-only metadata and attempt summary for a quiz.",
    )
    quiz_parser.add_argument("quiz_id", type=int, help="Moodle quiz ID.")
    quiz_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    quiz_review_parser = subparsers.add_parser(
        "quiz-review",
        help="Show quiz review questions when permitted by Moodle review settings.",
    )
    quiz_review_parser.add_argument("quiz_id", type=int, help="Moodle quiz ID.")
    quiz_review_parser.add_argument(
        "--attempt-id",
        type=int,
        default=None,
        help="Optional Moodle attempt ID (defaults to latest attempt).",
    )
    quiz_review_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    download_parser = subparsers.add_parser(
        "download",
        help="Download an original Moodle material file to local 0o600 cache.",
    )
    download_parser.add_argument("url", help="Moodle HTTPS material or file URL.")
    download_parser.add_argument(
        "--output",
        default=None,
        help="Optional target directory (defaults to ~/.lms_polinema/cache).",
    )
    download_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    read_parser = subparsers.add_parser(
        "read",
        help="Read text from a Moodle page/folder/text resource, or download binary.",
    )
    read_parser.add_argument("url", help="Moodle HTTPS material URL.")
    read_parser.add_argument(
        "--max-chars",
        type=int,
        default=20000,
        help="Maximum characters to return for text/page materials (default: 20000).",
    )
    read_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit output as JSON.",
    )

    return parser


def run_auth() -> int:
    """Interactively authenticate against SIAKAD and save credentials on success."""
    print(f"LMS {settings.institution_name} - Authentication Setup")

    store = CredentialStore()
    session_mgr = SessionManager()

    try:
        if store.exists():
            response = (
                input("Existing credentials found. Re-authenticate? [y/N]: ")
                .strip()
                .lower()
            )
            if response != "y":
                print("Operation canceled.")
                return 0

        nim = input("Enter SIAKAD NIM     : ").strip()
        if not nim:
            print("Error: NIM cannot be empty.", file=sys.stderr)
            return 1

        password = getpass.getpass("Enter SIAKAD Password: ")
        if not password:
            print("Error: Password cannot be empty.", file=sys.stderr)
            return 1
    except KeyboardInterrupt:
        print("\nOperation canceled.")
        return 130
    except EOFError:
        print("\nError: Input stream closed.", file=sys.stderr)
        return 1

    print("Authenticating with SIAKAD and Moodle...")

    refresher = SessionRefresher(store, session_mgr)
    try:
        refresher.refresh(credentials=(nim, password))
        store.save(nim, password)
        print(f"Authentication successful. Session saved to {settings.session_dir}")
        return 0
    except AuthenticationError as exc:
        print(f"Authentication failed: {exc}", file=sys.stderr)
        return 1
    except (LMSError, httpx.HTTPError, OSError) as exc:
        print(f"Error occurred during authentication: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nAuthentication canceled.")
        return 130


def _offer_global_install() -> int:
    """Offer to install polms onto PATH via 'uv tool install' when absent."""
    if find_durable_executable("polms") is not None:
        return 0
    uv_path = find_durable_executable("uv")
    if uv_path is None:
        return 0

    try:
        answer = (
            input(
                "\nInstall 'polms' onto PATH via 'uv tool install --upgrade polms' "
                "so you can run 'polms' without 'uvx'? [y/N]: "
            )
            .strip()
            .lower()
        )
    except KeyboardInterrupt:
        print("\nSetup canceled.")
        return 130
    except EOFError:
        print("\nError: Input stream closed.", file=sys.stderr)
        return 1

    if answer != "y":
        return 0

    try:
        result = subprocess.run(
            [uv_path, "tool", "install", "--upgrade", "polms"],
            check=False,
        )
    except KeyboardInterrupt:
        print("\nSetup canceled.")
        return 130
    except OSError as exc:
        print(
            f"Warning: failed to run 'uv tool install --upgrade polms': {exc}",
            file=sys.stderr,
        )
        return 0

    if result.returncode != 0:
        print(
            "Warning: 'uv tool install --upgrade polms' exited with status "
            f"{result.returncode}. You can run it manually later.",
            file=sys.stderr,
        )
    return 0


def run_setup(
    *,
    dry_run: bool = False,
    skip_auth: bool = False,
    client_filter: str = "all",
) -> int:
    """Run interactive authentication and MCP client registration wizard."""
    if not skip_auth and not dry_run:
        auth_code = run_auth()
        if auth_code != 0:
            return auth_code

    server_entry = build_server_entry()
    all_targets = detect_clients()

    if client_filter == "all":
        targets = [t for t in all_targets if t.detected]
    else:
        normalized_filter = "grok-build" if client_filter == "cursor" else client_filter
        targets = [t for t in all_targets if t.client_id == normalized_filter]

    if not targets:
        print("No supported MCP clients detected.")
        print("\nAdd this entry manually to your MCP client configuration:")
        print(build_manual_config_snippet(server_entry=server_entry))
        if not dry_run:
            return _offer_global_install()
        return 0

    plans = [plan_client_update(target, server_entry) for target in targets]

    print("\nPlanned MCP client configuration:")
    for plan in plans:
        print(
            f"  - {plan.target.display_name} ({plan.target.config_path}): {plan.status}"
        )
        if plan.error:
            print(f"    Error: {plan.error}")

    print("\nServer entry:")
    print(json.dumps({"lms-polinema": server_entry}, indent=2))

    if dry_run:
        print("\nDry run complete. No files were modified.")
        return 0

    actionable = [
        p for p in plans if p.status in ("create", "update", "foreign_conflict")
    ]
    if not actionable:
        if any(p.status == "error" for p in plans):
            return 1
        print("\nAll selected MCP clients are already up to date.")
        return _offer_global_install()

    try:
        answer = input("\nApply these configuration changes? [y/N]: ").strip().lower()
    except KeyboardInterrupt:
        print("\nSetup canceled.")
        return 130
    except EOFError:
        print("\nError: Input stream closed.", file=sys.stderr)
        return 1

    if answer != "y":
        print("Setup canceled. Manual JSON configuration:")
        print(build_manual_config_snippet(server_entry=server_entry))
        return 0

    had_error = False
    updated_count = 0
    for plan in actionable:
        if plan.status == "foreign_conflict":
            try:
                confirm_foreign = (
                    input(
                        f"Existing non-polms 'lms-polinema' entry found in "
                        f"{plan.target.config_path}. Overwrite? [y/N]: "
                    )
                    .strip()
                    .lower()
                )
            except KeyboardInterrupt:
                print("\nSetup canceled.")
                return 130
            except EOFError:
                print("\nError: Input stream closed.", file=sys.stderr)
                return 1
            if confirm_foreign != "y":
                print(f"Skipped {plan.target.display_name}.")
                continue

        try:
            backup = apply_client_update(plan)
            updated_count += 1
            msg = f"Updated {plan.target.display_name} ({plan.target.config_path})."
            if backup is not None:
                msg += f" Backup saved to {backup}."
            print(msg)
        except (OSError, ValueError) as exc:
            print(
                f"Failed to update {plan.target.display_name}: {exc}",
                file=sys.stderr,
            )
            had_error = True

    if any(p.status == "error" for p in plans):
        had_error = True

    if not had_error and updated_count > 0:
        print("\nRestart your MCP client to load the updated configuration.")
    if had_error:
        return 1
    return _offer_global_install()


async def _run_doctor_command(as_json: bool) -> int:
    results = await run_diagnostics()
    if as_json:
        print(json.dumps([item.to_dict() for item in results], indent=2))
    else:
        for item in results:
            label = item.status.upper().ljust(4)
            print(f"[{label}] {item.name}: {item.detail}")
            if item.hint:
                print(f"       Hint: {item.hint}")
    return 1 if has_failures(results) else 0


async def _run_read_command(args: argparse.Namespace) -> int:
    if args.command == "courses":
        courses = await server.lms_list_courses()
        if args.as_json:
            print(json.dumps([c.model_dump() for c in courses], indent=2))
        else:
            if not courses:
                print("No enrolled courses found.")
            for course in courses:
                mid = str(course.moodle_id) if course.moodle_id is not None else "-"
                print(f"{mid:>6}  {course.title}")
        return 0

    if args.command == "assignments":
        assignments = await server.lms_list_assignments(course_id=args.course_id)
        if args.as_json:
            print(json.dumps([a.model_dump() for a in assignments], indent=2))
        else:
            if not assignments:
                print("No assignments found.")
            for item in assignments:
                print(f"{item.assignment_id:>6}  [{item.course}] {item.title}")
        return 0

    if args.command == "assignment":
        detail = await server.lms_get_assignment_detail(args.assignment_id)
        if args.as_json:
            print(json.dumps(detail.model_dump(), indent=2))
        else:
            print(f"Title            : {detail.title}")
            print(f"Assignment ID    : {detail.assignment_id}")
            print(f"Submission Status: {detail.submission_status}")
            print(f"Grading Status   : {detail.grading_status}")
            if detail.due_date:
                print(f"Due Date         : {detail.due_date}")
            if detail.time_remaining:
                print(f"Time Remaining   : {detail.time_remaining}")
            print(f"URL              : {detail.url}")
            if detail.description:
                print("\nDescription:")
                print(detail.description)
            if detail.attachments:
                print("\nAttachments:")
                for att in detail.attachments:
                    print(f"  - {att.filename}: {att.url}")
        return 0

    if args.command == "materials":
        materials = await server.lms_list_materials(args.course_id)
        if args.as_json:
            print(json.dumps([m.model_dump() for m in materials], indent=2))
        else:
            if not materials:
                print("No course materials found.")
            for item in materials:
                print(f"[{item.type:<8}] {item.name}  {item.url}")
        return 0

    if args.command == "deadlines":
        deadlines = await server.lms_check_deadlines()
        if args.as_json:
            print(json.dumps([d.model_dump() for d in deadlines], indent=2))
        else:
            if not deadlines:
                print("No deadlines found.")
            for item in deadlines:
                due = item.due_date or "No due date"
                print(
                    f"[{item.submission_status}] {item.course} - {item.title} ({due})"
                )
        return 0

    if args.command == "grades":
        grades = await server.lms_get_course_grades(args.course_id)
        if args.as_json:
            print(json.dumps([g.model_dump() for g in grades], indent=2))
        else:
            if not grades:
                print("No grade items found.")
            for item in grades:
                prefix = "[TOTAL] " if item.is_total else ""
                print(
                    f"{prefix}{item.item_name}: {item.grade} "
                    f"({item.percentage}, range {item.range})"
                )
        return 0

    if args.command == "announcements":
        result = await server.lms_list_announcements(args.course_id)
        if args.as_json:
            print(json.dumps(result.model_dump(), indent=2))
        else:
            if result.status == "no_forum":
                print("No announcement forum found for this course (no_forum).")
            elif not result.announcements:
                print("No announcements found.")
            else:
                for item in result.announcements:
                    when = f" ({item.posted_at})" if item.posted_at else ""
                    print(f"- {item.title}{when}  {item.url}")
        return 0

    if args.command == "quizzes":
        quizzes = await server.lms_list_quizzes(course_id=args.course_id)
        if args.as_json:
            print(json.dumps([q.model_dump() for q in quizzes], indent=2))
        else:
            if not quizzes:
                print("No quizzes found.")
            for item in quizzes:
                closes = item.closes_at or "No close time"
                print(
                    f"{item.quiz_id:>6}  [{item.course}] {item.title} "
                    f"(closes: {closes}, review: {item.review_state})"
                )
        return 0

    if args.command == "quiz":
        detail = await server.lms_get_quiz_detail(args.quiz_id)
        if args.as_json:
            print(json.dumps(detail.model_dump(), indent=2))
        else:
            print(f"Title           : {detail.title}")
            print(f"Quiz ID         : {detail.quiz_id}")
            if detail.opens_at:
                print(f"Opens           : {detail.opens_at}")
            if detail.closes_at:
                print(f"Closes          : {detail.closes_at}")
            if detail.time_limit:
                print(f"Time Limit      : {detail.time_limit}")
            if detail.attempts_allowed:
                print(f"Attempts Allowed: {detail.attempts_allowed}")
            print(f"Review State    : {detail.review_state}")
            print(f"URL             : {detail.url}")
            if detail.attempts:
                print("\nAttempts:")
                for idx, att in enumerate(detail.attempts, start=1):
                    print(
                        f"  #{idx} {att.state} | grade={att.grade or '-'} "
                        f"| review={att.review_state}"
                    )
        return 0

    if args.command == "quiz-review":
        review = await server.lms_get_quiz_review(
            args.quiz_id, attempt_id=args.attempt_id
        )
        if args.as_json:
            print(json.dumps(review.model_dump(), indent=2))
        else:
            print(f"Quiz ID     : {review.quiz_id}")
            print(f"Review State: {review.review_state}")
            if review.reason:
                print(f"Reason      : {review.reason}")
            for q in review.questions:
                print(f"\nQ{q.question_number} [{q.state}] {q.question_text}")
                if q.correct_answer:
                    print(f"  Correct: {q.correct_answer}")
                if q.feedback:
                    print(f"  Feedback: {q.feedback}")
        return 0

    if args.command == "download":
        downloaded = await server.download_material_to(args.url, dest_dir=args.output)
        if args.as_json:
            print(json.dumps(downloaded.model_dump(), indent=2))
        else:
            print(
                f"Downloaded {downloaded.filename} ({downloaded.size_bytes} bytes, "
                f"{downloaded.content_type}) -> {downloaded.local_path}"
            )
        return 0

    if args.command == "read":
        content = await server.lms_read_material(args.url, max_chars=args.max_chars)
        if args.as_json:
            print(json.dumps(content.model_dump(), indent=2))
        else:
            if content.kind == "folder":
                for f in content.files:
                    print(f"- {f.filename}  {f.url}")
            elif content.kind == "binary" and content.downloaded is not None:
                print(
                    f"Binary file saved to {content.downloaded.local_path} "
                    f"({content.downloaded.content_type}, "
                    f"{content.downloaded.size_bytes} bytes)"
                )
            else:
                if content.title:
                    print(f"# {content.title}\n")
                print(content.text)
                if content.truncated:
                    print("\n[truncated]")
        return 0

    return 2


def _configure_cli_logging() -> None:
    """Suppress noisy INFO logs from httpx/internal loggers during CLI commands."""
    for name in ("httpx", "httpcore", "lms_polinema_mcp"):
        logging.getLogger(name).setLevel(logging.WARNING)


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint for polms and lms-polinema-mcp."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command is None or args.command == "serve":
            server.main()
            return
        _configure_cli_logging()
        if args.command == "auth":
            code = run_auth()
            if code != 0:
                sys.exit(code)
            return
        if args.command == "setup":
            code = run_setup(
                dry_run=args.dry_run,
                skip_auth=args.skip_auth,
                client_filter=args.client,
            )
            if code != 0:
                sys.exit(code)
            return
        if args.command == "doctor":
            code = asyncio.run(_run_doctor_command(args.as_json))
            if code != 0:
                sys.exit(code)
            return

        code = asyncio.run(_run_read_command(args))
        if code != 0:
            sys.exit(code)
    except BrokenPipeError:
        if sys.stdout is sys.__stdout__:
            devnull = os.open(os.devnull, os.O_WRONLY)
            try:
                with contextlib.suppress(OSError, ValueError):
                    os.dup2(devnull, sys.stdout.fileno())
            finally:
                os.close(devnull)
        sys.exit(141)
    except KeyboardInterrupt:
        sys.exit(130)
    except (LMSError, httpx.HTTPError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
