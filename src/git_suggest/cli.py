"""Command-line entry point wiring scan/draft/render together (ADR 0003, 0006).

Each subcommand reads stdin/writes stdout by default, overridable with
--input/--output-path (-o), or --output-repo-path (-R) to write inside the
repo's git directory (ADR 0019). The bare command chains scan -> draft ->
render.
"""

from __future__ import annotations

import logging
import os
import posixpath
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import click
from rich.console import Console
from rich.panel import Panel

from git_suggest.backends import BackendError, get_backend_runner
from git_suggest.changelog import update_changelog
from git_suggest.clues import (
    Clue,
    add_clue,
    clear_clues,
    delete_used_clues,
    list_clues,
    load_draft_clues,
    open_store,
    record_clues_used,
    remove_clues,
)
from git_suggest.config import Config, clue_store_path, get_config
from git_suggest.draft import run_draft, staged_files_in_report
from git_suggest.logging_utils import (
    log_output_context,
    select_output_mode,
    set_level,
    verbosity_to_level,
)
from git_suggest.model import DraftDocument
from git_suggest.release import stamp_release
from git_suggest.render import render_changelog_only, render_commit_message
from git_suggest.scan import absolute_git_dir, build_scan_report, current_branch, repo_toplevel
from git_suggest.scan_ref import build_ref_scan_report
from git_suggest.version import bump_version

logger = logging.getLogger(__name__)

_INPUT_OPTION = click.option(
    "--input",
    "input_path",
    type=click.Path(path_type=Path),
    help="Read input from FILE, or '-' (or omit) for stdin.",
)
_OUTPUT_OPTION = click.option(
    "-o",
    "--output-path",
    "output_path",
    type=click.Path(path_type=Path),
    help="Write output to FILE, or '-' (or omit) for stdout.",
)
_OUTPUT_REPO_PATH_OPTION = click.option(
    "-R",
    "--output-repo-path",
    "output_repo_path",
    default=None,
    help=(
        "Write output to PATH resolved inside the repo's git directory "
        "(.git/, .git/modules/<submodule>/, or .git/worktrees/<name>/, "
        "whichever applies), e.g. --output-repo-path=LAZYGIT_PENDING_COMMIT. "
        "PATH must be relative and may not escape that directory. "
        "Mutually exclusive with -o/--output-path."
    ),
)
_APPEND_OPTION = click.option(
    "-a",
    "--append",
    "append",
    is_flag=True,
    help="Append to --output-path's file instead of truncating (ignored when writing to stdout).",
)
_REFERENCE_OPTION = click.option(
    "-r",
    "--reference",
    "reference",
    default=None,
    help="Prefix the commit subject with '<reference>: '.",
)
_BRANCH_REFERENCE_OPTION = click.option(
    "-b",
    "--branch-reference",
    "branch_reference",
    is_flag=True,
    help="Like --reference, using the current branch name verbatim.",
)

_CONFIG_EPILOG = """
\b
Key settings in ~/.config/git-suggest/config.toml (all defaults shown are
overridable there):
  backend_order                 AI backend priority, e.g. ["copilot", "claude"]
  backend_commands               per-backend executable name overrides
  context_include_readme         include README in AI context (default: true)
  context_include_file_listing   include tracked-file listing (default: true)
  context_log_line_count         recent commits included as context (default: 20)
  context_file_listing_max_chars cap on the tracked-file listing in context;
                                 0 = unlimited (default: 20000)
  scan_max_chars                 opt-in cap on full diff hunks in the scan
                                 report; later files become "diff omitted"
                                 stubs. 0 = unlimited (default: 0)
  output_style                   "auto" | "always" | "never" rich styling (default: "auto")
  subject_max_length             hard cap on the rendered subject line (default: 72)
  subject_preferred_length       preferred cap on the rendered subject line (default: 50)
  subject_retry_attempts        retries for an over-long AI-drafted subject (default: 3)
  body_wrap_width               column width for wrapping body text (default: 72)
  changelog_entry_indent         fixed indent for a changelog entry's statement,
                                 under its own bullet label line (default: 4)
  changelog_grounding_enabled    drop changelog entries whose affected_file
                                 wasn't actually staged (default: true)
  clue_db_path                   SQLite clue store location
                                 (default: ~/.local/share/git-suggest/clues.db)
  narrative_enabled              ask the AI backend for a commit narrative
                                 (default: true)
  bump_commit_message_template
                                 commit message used by `bump` (default:
                                 "chore(release): bump version to {version}")
  changelog_commit_message_template
                                 commit message used by `changelog` (default:
                                 "docs(changelog): log {description}")
  release_commit_message_template
                                 commit message used by `release` (default:
                                 "docs(changelog): release {version}")
"""


_NO_STAGED_CHANGES_MESSAGE = "No staged changes found; stage something first (`git add`)."
_CLUE_DEFAULT_HELP = """clue add -m TEXT   leave a clue for the next commit message (writes)
clue list          show this repo's clues (read-only)
Try: git-suggest clue --help"""


def _normalize_dash(path: Path | None) -> Path | None:
    """Treat the literal path '-' the same as not passing --input/--output-path at all."""
    return None if path is not None and str(path) == "-" else path


def read_input(input_path: Path | None) -> str:
    """Read text from --input FILE, or stdin otherwise ('-' also means stdin)."""
    input_path = _normalize_dash(input_path)
    return input_path.read_text() if input_path else sys.stdin.read()


def write_output(text: str, output_path: Path | None, append: bool = False) -> None:
    """Write text to --output-path FILE, or stdout otherwise ('-' also means stdout).

    --append is ignored when writing to stdout; there's no file to append to.
    """
    output_path = _normalize_dash(output_path)
    if output_path is None:
        click.echo(text)
        return
    with output_path.open("a" if append else "w") as handle:
        handle.write(text)


def resolve_repo_output_path(value: str, cwd: Path | None = None) -> Path:
    """Resolve --output-repo-path/-R's value against the repo's discovered git-dir.

    Raises click.UsageError if the value is an absolute path, or if it
    would escape the git-dir (e.g. via '..' segments) -- the whole point
    of this flag is to land the file inside .git/ (or the equivalent
    submodule/worktree git-dir), never outside it (ADR 0019). Raises
    click.ClickException if cwd isn't inside a git repository at all.
    """
    candidate = Path(value)
    if candidate.is_absolute():
        raise click.UsageError(f"--output-repo-path must be a relative path, got {value!r}.")
    try:
        git_dir = absolute_git_dir(cwd=cwd)
    except subprocess.CalledProcessError as exc:
        raise click.ClickException(
            "--output-repo-path requires running inside a git repository."
        ) from exc
    resolved = Path(os.path.normpath(git_dir / candidate))
    try:
        resolved.relative_to(git_dir)
    except ValueError:
        raise click.UsageError(
            f"--output-repo-path {value!r} escapes the git directory ({git_dir})."
        ) from None
    return resolved


def resolve_output_target(
    output_path: Path | None,
    output_repo_path: str | None,
    cwd: Path | None = None,
) -> Path | None:
    """Resolve -o/--output-path and -R/--output-repo-path into one target (or None for stdout).

    Raises click.UsageError if both are given -- mutually exclusive, same
    pattern as -r/--reference vs -b/--branch-reference.
    """
    if output_path is not None and output_repo_path is not None:
        raise click.UsageError("--output-path and --output-repo-path are mutually exclusive.")
    if output_repo_path is not None:
        return resolve_repo_output_path(output_repo_path, cwd=cwd)
    return output_path


def resolve_reference(
    reference: str | None, branch_reference: bool, cwd: Path | None = None
) -> str | None:
    """Resolve -r/--reference and -b/--branch-reference into one prefix string, or None.

    Raises a click.UsageError if both are given (ADR-recorded as mutually
    exclusive: ambiguous intent shouldn't be silently resolved).
    """
    if reference and branch_reference:
        raise click.UsageError("--reference and --branch-reference are mutually exclusive.")
    if branch_reference:
        return current_branch(cwd=cwd)
    return reference


def require_backend_runner(config: Config) -> Callable[[str], str]:
    """Return the configured backend runner, or raise a click error if none is available."""
    runner = get_backend_runner(config)
    if runner is None:
        raise click.ClickException(
            "No configured AI backend (claude/copilot/opencode) found on PATH."
        )
    return as_click_errors(runner)


def as_click_errors(runner: Callable[[str], str]) -> Callable[[str], str]:
    """Wrap a backend runner so BackendError surfaces as a readable ClickException."""

    def run(prompt: str) -> str:
        try:
            return runner(prompt)
        except BackendError as exc:
            raise click.ClickException(str(exc)) from exc

    return run


def draft_with_clues(scan_report: str, config: Config) -> tuple[DraftDocument, list[Clue]]:
    """Run draft's pipeline with this repo's clues (ADR 0029); also return the clues it used.

    The one-shot clues used are stamped with HEAD only after the backend
    succeeded, so a failed draft doesn't consume them.
    """
    db_path = clue_store_path(config)
    clues = load_draft_clues(db_path, sorted(staged_files_in_report(scan_report)))
    doc = run_draft(scan_report, require_backend_runner(config), config, clues=clues)
    record_clues_used(db_path, clues)
    return doc, clues


def draft_document_from_scan(scan_report: str, config: Config) -> DraftDocument:
    """Run draft's context+prompt+backend pipeline for a given scan report."""
    return draft_with_clues(scan_report, config)[0]


def chain_scan_draft_render(
    config: Config, reference: str | None = None
) -> tuple[str, list[Clue]] | None:
    """Run scan -> draft -> render in-process; return the rendered message and the clues used.

    Returns None (without ever calling the AI backend) when there are no
    staged changes to describe. Progress is reported purely via logging,
    which log_output_context turns into either log lines or spinner text.
    `reference` (from -r/-b) sizes scan's subject-budget hint and is
    stitched onto the final header by render.
    """
    logger.info("Entering scan")
    scan_report = build_scan_report(reference=reference)
    logger.info("Leaving scan")
    if not scan_report.strip():
        return None
    logger.info("Entering draft")
    doc, clues = draft_with_clues(scan_report, config)
    logger.info("Leaving draft")
    logger.info("Entering render")
    message = render_commit_message(
        doc,
        reference=reference,
        width=config.body_wrap_width,
        indent=config.changelog_entry_indent,
    )
    logger.info("Leaving render")
    return message, clues


def print_message(message: str, style: str) -> None:
    """Print message, styled via rich when TTY/style calls for it, else plain."""
    should_style = {"always": True, "never": False}.get(style, sys.stdout.isatty())
    if should_style:
        Console().print(Panel(message, title="git-suggest"))
    else:
        click.echo(message)


def commit_with_message(message: str, edit: bool) -> None:
    """Run `git commit -F -`, adding -e when edit is True, feeding message via stdin."""
    args = ["git", "commit", "-e", "-F", "-"] if edit else ["git", "commit", "-F", "-"]
    subprocess.run(args, input=message, text=True, check=True)


@click.group(invoke_without_command=True, epilog=_CONFIG_EPILOG)
@click.option("--edit", is_flag=True, help="Open the message in `git commit -e -F -`.")
@click.option(
    "--commit", "do_commit", is_flag=True, help="Run `git commit -F -` non-interactively."
)
@_OUTPUT_OPTION
@_OUTPUT_REPO_PATH_OPTION
@_APPEND_OPTION
@_REFERENCE_OPTION
@_BRANCH_REFERENCE_OPTION
@click.option("-v", "--verbose", count=True, help="Increase log verbosity (repeatable: -v, -vv).")
@click.option(
    "-q", "--quiet", count=True, help="Decrease log verbosity (repeatable: -q, -qq); cancels -v."
)
@click.option(
    "--log", "want_log", is_flag=True, help="Print log lines instead of showing a spinner."
)
@click.pass_context
def main(
    ctx: click.Context,
    edit: bool,
    do_commit: bool,
    output_path: Path | None,
    output_repo_path: str | None,
    append: bool,
    reference: str | None,
    branch_reference: bool,
    verbose: int,
    quiet: int,
    want_log: bool,
) -> None:
    """Draft a conventional-commit message with a Keep a Changelog body, from staged changes.

    \b
    Default flow (running `git-suggest` with no subcommand):
      1. scan   - summarize `git diff --cached` (full diffs for text files,
                  filenames only for binary files)
      2. draft  - ask an AI backend (claude, copilot, or opencode) to turn
                  that summary into a structured draft document
      3. render - format the draft into the final commit message

    The result is printed to stdout by default, so `git-suggest` also works
    as a custom command inside tools like lazygit. Pass --edit to open it in
    `git commit -e -F -`, or --commit to commit it non-interactively. Pass
    -o/--output-path to write it to a file instead (use '-', or omit, for
    stdout), or -R/--output-repo-path to write it inside the repo's git
    directory (e.g. -R LAZYGIT_PENDING_COMMIT); -a/--append appends rather
    than truncates either target. Pass -r/--reference (or -b/--branch-reference
    for the current branch name) to prefix the subject with "<reference>: ".

    Each of scan/draft/render can also be run and composed on its own, e.g.
    `git-suggest scan | git-suggest draft | git-suggest render`.

    Use `git-suggest clue add -m TEXT` to leave a note about why a change was
    made, for the next commit message (see `git-suggest clue --help`).
    """
    level = verbosity_to_level(verbose, quiet)
    set_level(level)
    mode = select_output_mode(sys.stdout.isatty(), want_log, level)
    ctx.obj = mode
    if ctx.invoked_subcommand is not None:
        return
    config = get_config()
    resolved_reference = resolve_reference(reference, branch_reference)
    resolved_output = resolve_output_target(output_path, output_repo_path)
    with log_output_context(mode):
        drafted = chain_scan_draft_render(config, reference=resolved_reference)
    if drafted is None:
        click.echo(_NO_STAGED_CHANGES_MESSAGE, err=True)
        return
    message, used_clues = drafted
    if edit or do_commit:
        commit_with_message(message, edit=edit)
        delete_used_clues(clue_store_path(config), used_clues)
    elif resolved_output is not None:
        write_output(message, resolved_output, append)
    else:
        print_message(message, config.output_style)


@main.command("scan")
@_OUTPUT_OPTION
@_OUTPUT_REPO_PATH_OPTION
@_APPEND_OPTION
@_REFERENCE_OPTION
@_BRANCH_REFERENCE_OPTION
@click.pass_obj
def scan_command(
    mode: str,
    output_path: Path | None,
    output_repo_path: str | None,
    append: bool,
    reference: str | None,
    branch_reference: bool,
) -> None:
    """Print a concise report of staged changes (full diffs for text, filenames for binary).

    -r/--reference and -b/--branch-reference only affect the embedded
    subject-length budget hint here; they don't change the diff content.
    """
    resolved_reference = resolve_reference(reference, branch_reference)
    resolved_output = resolve_output_target(output_path, output_repo_path)
    with log_output_context(mode):
        report = build_scan_report(reference=resolved_reference)
    write_output(report, resolved_output, append)


@main.command("draft")
@_INPUT_OPTION
@_OUTPUT_OPTION
@_OUTPUT_REPO_PATH_OPTION
@_APPEND_OPTION
@click.pass_obj
def draft_command(
    mode: str,
    input_path: Path | None,
    output_path: Path | None,
    output_repo_path: str | None,
    append: bool,
) -> None:
    """Turn a scan report (stdin, or --input) into a structured draft JSON document."""
    config = get_config()
    resolved_output = resolve_output_target(output_path, output_repo_path)
    scan_report = read_input(input_path)
    if not scan_report.strip():
        click.echo(_NO_STAGED_CHANGES_MESSAGE, err=True)
        return
    with log_output_context(mode):
        doc = draft_document_from_scan(scan_report, config)
    write_output(doc.model_dump_json(indent=2), resolved_output, append)


@main.command("render")
@_INPUT_OPTION
@_OUTPUT_OPTION
@_OUTPUT_REPO_PATH_OPTION
@_APPEND_OPTION
@_REFERENCE_OPTION
@_BRANCH_REFERENCE_OPTION
@click.option("--changelog-only", is_flag=True, help="Render only the Keep a Changelog body.")
@click.pass_obj
def render_command(
    mode: str,
    input_path: Path | None,
    output_path: Path | None,
    output_repo_path: str | None,
    append: bool,
    reference: str | None,
    branch_reference: bool,
    changelog_only: bool,
) -> None:
    """Render a draft JSON document (stdin, or --input) into a commit message.

    -r/--reference and -b/--branch-reference prefix the subject with
    "<reference>: "; they have no effect with --changelog-only, since that
    output has no subject line.
    """
    config = get_config()
    resolved_reference = resolve_reference(reference, branch_reference)
    resolved_output = resolve_output_target(output_path, output_repo_path)
    doc = DraftDocument.model_validate_json(read_input(input_path))
    with log_output_context(mode):
        if changelog_only:
            text = render_changelog_only(
                doc, width=config.body_wrap_width, indent=config.changelog_entry_indent
            )
        else:
            text = render_commit_message(
                doc,
                reference=resolved_reference,
                width=config.body_wrap_width,
                indent=config.changelog_entry_indent,
            )
    write_output(text, resolved_output, append)


@main.group("clue", invoke_without_command=True)
@click.pass_context
def clue_group(ctx: click.Context) -> None:
    """Leave, list and remove clues: short notes on why a change was made (ADR 0029).

    \b
    One-shot clues (default) expire after a commit uses them; --durable ones
    stay until removed. Clues are scoped to the current repo (each worktree
    separately), optionally narrowed with --path to a repo-relative prefix.
    They shape wording and commit type, never which files are credited.
    Run with no subcommand for a short, read-only summary.
    """
    if ctx.invoked_subcommand is None:
        click.echo(_CLUE_DEFAULT_HELP)


def clue_repo_key() -> str:
    """Return the current working tree's root as the clue repo key, or a clean click error."""
    try:
        return str(repo_toplevel())
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        raise click.ClickException("clue commands must run inside a git repository.") from exc


@contextmanager
def existing_clue_store() -> Iterator[sqlite3.Connection | None]:
    """Yield the clue store's connection, or None (creating nothing) if there is no store yet."""
    db_path = clue_store_path(get_config())
    if not db_path.is_file():
        yield None
        return
    with closing(open_store(db_path)) as conn:
        yield conn


def resolve_clue_text(message: str | None, file_path: Path | None) -> str:
    """Pick the clue text from -m, --file or stdin (in that exclusive order); reject blank text."""
    if message is not None and file_path is not None:
        raise click.UsageError("--message and --file are mutually exclusive.")
    if message is not None:
        text = message
    elif file_path is not None:
        text = file_path.read_text()
    else:
        text = sys.stdin.read()
    if not text.strip():
        raise click.UsageError("Clue text is empty.")
    return text.strip()


def normalize_clue_path(value: str | None) -> str | None:
    """Normalise --path into a clean repo-relative path ('.' or None means the whole repo).

    Raises click.UsageError for an absolute path or one that escapes the repo.
    """
    if value is None:
        return None
    normalized = posixpath.normpath(value)
    if posixpath.isabs(normalized) or normalized == ".." or normalized.startswith("../"):
        raise click.UsageError(
            f"--path must be a repo-relative path inside the repo, got {value!r}."
        )
    return None if normalized == "." else normalized


@clue_group.command("add")
@click.option("-m", "--message", "message", default=None, help="Clue text.")
@click.option(
    "--file",
    "file_path",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    help="Read the clue text from FILE (default: stdin when -m is absent).",
)
@click.option("--path", "clue_path", default=None, help="Scope to a repo-relative path prefix.")
@click.option("--durable", is_flag=True, help="Keep the clue until removed (default: one-shot).")
@click.option("--source", default=None, help="Free-text author tag, e.g. an agent name.")
def clue_add_command(
    message: str | None,
    file_path: Path | None,
    clue_path: str | None,
    durable: bool,
    source: str | None,
) -> None:
    """Add a clue for the current repo."""
    text = resolve_clue_text(message, file_path)
    scope = normalize_clue_path(clue_path)
    repo = clue_repo_key()
    with closing(open_store(clue_store_path(get_config()))) as conn:
        clue_id = add_clue(conn, repo, text, path=scope, durable=durable, source=source)
    click.echo(f"Added clue {clue_id}.")


def format_clue(clue: Clue) -> str:
    """Render one clue as a header line (id, lifetime, scope, source) plus its indented body."""
    tags = [f"[{'durable' if clue.durable else 'one-shot'}]"]
    if clue.path:
        tags.append(f"path={clue.path}")
    if clue.source:
        tags.append(f"source={clue.source}")
    body = "\n".join(f"    {line}" for line in clue.body.splitlines())
    return f"{clue.id} {' '.join(tags)}\n{body}"


@clue_group.command("list")
def clue_list_command() -> None:
    """List the current repo's clues."""
    repo = clue_repo_key()
    with existing_clue_store() as conn:
        clues = [] if conn is None else list_clues(conn, repo)
    if not clues:
        click.echo("No clues for this repo.")
    for clue in clues:
        click.echo(format_clue(clue))


@clue_group.command("rm")
@click.argument("ids", type=int, nargs=-1, required=True)
def clue_rm_command(ids: tuple[int, ...]) -> None:
    """Remove clues by id (only ones belonging to the current repo)."""
    repo = clue_repo_key()
    with existing_clue_store() as conn:
        known = set() if conn is None else {clue.id for clue in list_clues(conn, repo)}
        unknown = [clue_id for clue_id in ids if clue_id not in known]
        if unknown:
            listed = ", ".join(str(clue_id) for clue_id in unknown)
            raise click.ClickException(
                f"No clue(s) with id {listed} in this repo; nothing removed."
            )
        remove_clues(conn, ids)
    click.echo(f"Removed {len(set(ids))} clue(s).")


@clue_group.command("clear")
def clue_clear_command() -> None:
    """Remove every clue for the current repo."""
    repo = clue_repo_key()
    count = 0
    with existing_clue_store() as conn:
        if conn is not None:
            count = len(list_clues(conn, repo))
            clear_clues(conn, repo)
    click.echo(f"Cleared {count} clue(s).")


@main.command("bump")
@click.option(
    "--project-path",
    "project_path",
    type=click.Path(path_type=Path),
    default=Path("pyproject.toml"),
    show_default=True,
    help="Path to the pyproject.toml to bump.",
)
@click.pass_obj
def bump_command(mode: str, project_path: Path) -> None:
    """Compute, write, and commit this project's next CalVer version (ADR 0021).

    Reads the current `version = "YY.MM.patch"` from --project-path,
    computes the next one from today's date (patch resets to 0 when the
    month changes), rewrites the file, and commits the change. This
    command knows nothing about git push, branches, or remotes -- that
    policy lives in `.githooks/pre-push`, which calls this.
    """
    config = get_config()
    with log_output_context(mode):
        new_version = bump_version(project_path, config)
    click.echo(new_version)


@main.command("scan-ref")
@click.argument("refspec")
@_OUTPUT_OPTION
@_OUTPUT_REPO_PATH_OPTION
@_APPEND_OPTION
@_REFERENCE_OPTION
@_BRANCH_REFERENCE_OPTION
@click.pass_obj
def scan_ref_command(
    mode: str,
    refspec: str,
    output_path: Path | None,
    output_repo_path: str | None,
    append: bool,
    reference: str | None,
    branch_reference: bool,
) -> None:
    """Print a scan report for REFSPEC (a single ref, or a range) instead of staged changes.

    A bare single ref (e.g. HEAD~2) means "what that commit changed
    relative to its parent"; a range (A..B or A...B) is passed straight
    through to `git diff` as one flattened report (ADR 0024).
    """
    resolved_reference = resolve_reference(reference, branch_reference)
    resolved_output = resolve_output_target(output_path, output_repo_path)
    with log_output_context(mode):
        report = build_ref_scan_report(refspec, reference=resolved_reference)
    write_output(report, resolved_output, append)


@main.command("changelog")
@_INPUT_OPTION
@click.option(
    "--changelog-path",
    "changelog_path",
    type=click.Path(path_type=Path),
    default=Path("CHANGELOG.md"),
    show_default=True,
    help="Path to the changelog file to update.",
)
@click.pass_obj
def changelog_command(mode: str, input_path: Path | None, changelog_path: Path) -> None:
    """Append a draft document's (stdin, or --input) entries into Unreleased.

    Composes the same way as `render`: `git-suggest scan | git-suggest
    draft | git-suggest changelog`. Commits the changelog update itself,
    in its own dedicated commit (ADR 0022).
    """
    config = get_config()
    doc = DraftDocument.model_validate_json(read_input(input_path))
    with log_output_context(mode):
        update_changelog(changelog_path, doc, config)


@main.command("release")
@click.option(
    "--changelog-path",
    "changelog_path",
    type=click.Path(path_type=Path),
    default=Path("CHANGELOG.md"),
    show_default=True,
    help="Path to the changelog file to stamp.",
)
@click.option(
    "--project-path",
    "project_path",
    type=click.Path(path_type=Path),
    default=Path("pyproject.toml"),
    show_default=True,
    help="Path to the pyproject.toml to read the current version from.",
)
@click.pass_obj
def release_command(mode: str, changelog_path: Path, project_path: Path) -> None:
    """Stamp the changelog's Unreleased section as a dated release (ADR 0023).

    Reads the current (already-bumped) version from --project-path,
    renames the Unreleased header into a dated version header, inserts a
    fresh empty Unreleased above it, rewrites the footer's compare links
    (preferring a release tag when one exists, falling back to a commit
    SHA), and commits the change. Deliberately decoupled from `bump`: run
    this only when you choose to.
    """
    config = get_config()
    with log_output_context(mode):
        new_version = stamp_release(changelog_path, project_path, config)
    click.echo(new_version)
