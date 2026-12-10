"""Tests for the CLI wiring: scan/draft/render subcommands and the bare chain."""

import json
import subprocess
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from git_suggest.cli import commit_with_message, main
from git_suggest.config import Config
from git_suggest.model import ChangelogEntry, ChangelogSections, CommitType, DraftDocument


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


@pytest.fixture
def staged_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git repo, made cwd, with one staged text-file change."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "existing.txt").write_text("line one\n")
    _git(tmp_path, "add", "existing.txt")
    _git(tmp_path, "commit", "-q", "-m", "initial")
    (tmp_path / "existing.txt").write_text("line one\nline two\n")
    _git(tmp_path, "add", "existing.txt")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _sample_draft_json() -> str:
    doc = DraftDocument(
        type=CommitType.FEAT,
        scope="cli",
        description="wire up subcommands",
        changelog=ChangelogSections(added=[]),
    )
    return doc.model_dump_json()


def test_scan_command_reports_staged_diff(staged_repo: Path) -> None:
    """`git-suggest scan` prints a report including the staged diff."""
    result = CliRunner().invoke(main, ["scan"])
    assert result.exit_code == 0
    assert "existing.txt" in result.output
    assert "+line two" in result.output


def test_scan_command_writes_to_output_path(staged_repo: Path) -> None:
    """`-o/--output-path` writes the report to a file instead of stdout."""
    out_file = staged_repo / "out.txt"
    result = CliRunner().invoke(main, ["scan", "-o", str(out_file)])
    assert result.exit_code == 0
    assert "existing.txt" not in result.output
    assert "existing.txt" in out_file.read_text()


def test_scan_command_output_path_dash_means_stdout(staged_repo: Path) -> None:
    """Passing '-' to --output-path prints to stdout, same as omitting the flag."""
    result = CliRunner().invoke(main, ["scan", "--output-path", "-"])
    assert result.exit_code == 0
    assert "existing.txt" in result.output


def test_scan_command_append_adds_to_existing_file(staged_repo: Path) -> None:
    """-a/--append appends to the target file instead of truncating it."""
    out_file = staged_repo / "out.txt"
    out_file.write_text("PRIOR\n")
    result = CliRunner().invoke(main, ["scan", "-o", str(out_file), "-a"])
    assert result.exit_code == 0
    content = out_file.read_text()
    assert content.startswith("PRIOR\n")
    assert "existing.txt" in content


def test_scan_command_append_without_output_path_is_ignored(staged_repo: Path) -> None:
    """-a/--append with no --output-path (stdout target) is silently ignored, not an error."""
    result = CliRunner().invoke(main, ["scan", "-a"])
    assert result.exit_code == 0
    assert "existing.txt" in result.output


def test_scan_command_writes_to_output_repo_path(staged_repo: Path) -> None:
    """-R/--output-repo-path writes inside the repo's .git/ directory."""
    result = CliRunner().invoke(main, ["scan", "-R", "LAZYGIT_PENDING_COMMIT"])
    assert result.exit_code == 0
    assert "existing.txt" not in result.output
    target = staged_repo / ".git" / "LAZYGIT_PENDING_COMMIT"
    assert "existing.txt" in target.read_text()


def test_scan_command_writes_to_output_repo_path_long_form(staged_repo: Path) -> None:
    """--output-repo-path (long form) behaves the same as -R."""
    result = CliRunner().invoke(main, ["scan", "--output-repo-path", "LAZYGIT_PENDING_COMMIT"])
    assert result.exit_code == 0
    target = staged_repo / ".git" / "LAZYGIT_PENDING_COMMIT"
    assert "existing.txt" in target.read_text()


def test_scan_command_output_repo_path_appends(staged_repo: Path) -> None:
    """-a/--append also applies to -R/--output-repo-path's resolved target."""
    target = staged_repo / ".git" / "LAZYGIT_PENDING_COMMIT"
    target.write_text("PRIOR\n")
    result = CliRunner().invoke(main, ["scan", "-R", "LAZYGIT_PENDING_COMMIT", "-a"])
    assert result.exit_code == 0
    content = target.read_text()
    assert content.startswith("PRIOR\n")
    assert "existing.txt" in content


def test_scan_command_output_repo_path_resolves_inside_submodule(
    staged_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From a submodule's working dir, -R resolves to .git/modules/<name>/, not a nested .git."""
    sub_origin = staged_repo.parent / "sub-origin"
    sub_origin.mkdir()
    _git(sub_origin, "init", "-q")
    _git(sub_origin, "config", "user.email", "test@example.com")
    _git(sub_origin, "config", "user.name", "Test")
    (sub_origin / "a.txt").write_text("a\n")
    _git(sub_origin, "add", "a.txt")
    _git(sub_origin, "commit", "-q", "-m", "initial")
    _git(staged_repo, "add", "existing.txt")
    _git(staged_repo, "commit", "-q", "-m", "second")
    _git(
        staged_repo,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        "-q",
        str(sub_origin),
        "sub",
    )
    submodule_dir = staged_repo / "sub"
    (submodule_dir / "a.txt").write_text("a\nb\n")
    _git(submodule_dir, "add", "a.txt")
    monkeypatch.chdir(submodule_dir)

    result = CliRunner().invoke(main, ["scan", "-R", "LAZYGIT_PENDING_COMMIT"])
    assert result.exit_code == 0
    target = staged_repo / ".git" / "modules" / "sub" / "LAZYGIT_PENDING_COMMIT"
    assert target.is_file()
    assert "a.txt" in target.read_text()


def test_output_path_and_output_repo_path_conflict(staged_repo: Path) -> None:
    """-o and -R together are a hard error (mutually exclusive)."""
    result = CliRunner().invoke(main, ["scan", "-o", "out.txt", "-R", "LAZYGIT_PENDING_COMMIT"])
    assert result.exit_code != 0
    assert "mutually exclusive" in result.output


def test_output_repo_path_rejects_absolute_path(staged_repo: Path) -> None:
    """An absolute --output-repo-path value is rejected, not silently joined."""
    result = CliRunner().invoke(main, ["scan", "-R", "/etc/passwd"])
    assert result.exit_code != 0
    assert "relative path" in result.output


def test_output_repo_path_rejects_traversal_outside_git_dir(staged_repo: Path) -> None:
    """A --output-repo-path value that '..'s its way out of the git-dir is rejected."""
    result = CliRunner().invoke(main, ["scan", "-R", "../../etc/passwd"])
    assert result.exit_code != 0
    assert "escapes the git directory" in result.output


def test_output_repo_path_requires_git_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--output-repo-path outside a git repository fails with a clear error, not a stack trace."""
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(
        main, ["render", "-R", "LAZYGIT_PENDING_COMMIT"], input=_sample_draft_json()
    )
    assert result.exit_code != 0
    assert "git repository" in result.output


def test_render_command_input_dash_means_stdin() -> None:
    """Passing '-' to --input reads from stdin explicitly, same as omitting the flag."""
    result = CliRunner().invoke(main, ["render", "--input", "-"], input=_sample_draft_json())
    assert result.exit_code == 0
    assert result.stdout.strip() == "feat(cli): wire up subcommands"


def test_scan_command_reference_reduces_embedded_budget(staged_repo: Path) -> None:
    """-r/--reference embeds a subject-budget line reduced by the reference's length."""
    result = CliRunner().invoke(main, ["scan", "-r", "AMCC-12202"])
    assert result.exit_code == 0
    assert "# subject-budget: max=60 preferred=38" in result.output


def test_scan_command_branch_reference_uses_current_branch(staged_repo: Path) -> None:
    """-b/--branch-reference reduces the budget using the current branch name's length."""
    subprocess.run(["git", "checkout", "-q", "-b", "feature-x"], cwd=staged_repo, check=True)
    result = CliRunner().invoke(main, ["scan", "-b"])
    assert result.exit_code == 0
    # "feature-x: " is 11 characters.
    assert "# subject-budget: max=61 preferred=39" in result.output


def test_scan_command_reference_and_branch_reference_conflict(staged_repo: Path) -> None:
    """Passing both -r and -b is a hard error (mutually exclusive)."""
    result = CliRunner().invoke(main, ["scan", "-r", "AMCC-12202", "-b"])
    assert result.exit_code != 0
    assert "mutually exclusive" in result.output


def test_render_command_prints_commit_message() -> None:
    """`git-suggest render` turns draft JSON on stdin into a commit message."""
    result = CliRunner().invoke(main, ["render"], input=_sample_draft_json())
    assert result.exit_code == 0
    assert result.stdout.strip() == "feat(cli): wire up subcommands"


def test_render_command_reference_prefixes_the_header() -> None:
    """`git-suggest render -r AMCC-12202` prefixes the subject line."""
    result = CliRunner().invoke(main, ["render", "-r", "AMCC-12202"], input=_sample_draft_json())
    assert result.exit_code == 0
    assert result.stdout.strip() == "AMCC-12202: feat(cli): wire up subcommands"


def test_render_command_reference_and_branch_reference_conflict() -> None:
    """Passing both -r and -b to render is a hard error."""
    result = CliRunner().invoke(
        main, ["render", "-r", "AMCC-12202", "-b"], input=_sample_draft_json()
    )
    assert result.exit_code != 0
    assert "mutually exclusive" in result.output


def test_render_command_writes_to_output_repo_path(staged_repo: Path) -> None:
    """`render -R` writes the rendered message inside the repo's .git/ directory."""
    result = CliRunner().invoke(
        main, ["render", "-R", "LAZYGIT_PENDING_COMMIT"], input=_sample_draft_json()
    )
    assert result.exit_code == 0
    target = staged_repo / ".git" / "LAZYGIT_PENDING_COMMIT"
    assert target.read_text().strip() == "feat(cli): wire up subcommands"


def test_render_command_changelog_only(staged_repo: Path) -> None:
    """`git-suggest render --changelog-only` omits the commit header."""
    doc = DraftDocument(
        type=CommitType.FIX,
        description="fix bug",
        changelog=ChangelogSections(
            fixed=[
                {
                    "affected_file": "a.py",
                    "project_context": "x",
                    "change_statement": "Fix the bug.",
                }
            ]
        ),
    )
    result = CliRunner().invoke(main, ["render", "--changelog-only"], input=doc.model_dump_json())
    assert result.exit_code == 0
    assert "fix:" not in result.output
    assert "Fix the bug." in result.output


def test_draft_command_uses_backend_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    """`git-suggest draft` calls the resolved backend runner and prints valid JSON."""
    monkeypatch.setattr(
        "git_suggest.cli.require_backend_runner", lambda config: lambda prompt: _sample_draft_json()
    )
    result = CliRunner().invoke(main, ["draft"], input="## a.py\n+x")
    assert result.exit_code == 0
    parsed = json.loads(result.stdout)
    assert parsed["type"] == "feat"


def test_draft_command_writes_to_output_repo_path(
    staged_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`draft -R` writes the draft JSON document inside the repo's .git/ directory."""
    monkeypatch.setattr(
        "git_suggest.cli.require_backend_runner", lambda config: lambda prompt: _sample_draft_json()
    )
    result = CliRunner().invoke(main, ["draft", "-R", "DRAFT.json"], input="## a.py\n+x")
    assert result.exit_code == 0
    target = staged_repo / ".git" / "DRAFT.json"
    assert json.loads(target.read_text())["type"] == "feat"


def test_bare_command_prints_message_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bare `git-suggest` chains scan/draft/render and prints plain text (piped)."""
    monkeypatch.setattr("git_suggest.cli.build_scan_report", lambda **kwargs: "## a.py\n+x")
    monkeypatch.setattr(
        "git_suggest.cli.require_backend_runner", lambda config: lambda prompt: _sample_draft_json()
    )
    result = CliRunner().invoke(main, [])
    assert result.exit_code == 0
    assert result.stdout.strip() == "feat(cli): wire up subcommands"


def test_bare_command_writes_to_output_repo_path(
    staged_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bare `git-suggest -R ...` writes the final message inside the repo's .git/ directory."""
    monkeypatch.setattr("git_suggest.cli.build_scan_report", lambda **kwargs: "## a.py\n+x")
    monkeypatch.setattr(
        "git_suggest.cli.require_backend_runner", lambda config: lambda prompt: _sample_draft_json()
    )
    result = CliRunner().invoke(main, ["-R", "LAZYGIT_PENDING_COMMIT"])
    assert result.exit_code == 0
    target = staged_repo / ".git" / "LAZYGIT_PENDING_COMMIT"
    assert target.read_text().strip() == "feat(cli): wire up subcommands"


def test_commit_with_message_builds_expected_args(monkeypatch: pytest.MonkeyPatch) -> None:
    """commit_with_message runs `git commit -F -` (or with -e) fed the message via stdin."""
    captured = {}

    def fake_run(args: list[str], **kwargs: object) -> None:
        captured["args"] = args
        captured["input"] = kwargs.get("input")

    monkeypatch.setattr("git_suggest.cli.subprocess.run", fake_run)
    commit_with_message("feat: x", edit=True)
    assert captured["args"] == ["git", "commit", "-e", "-F", "-"]
    assert captured["input"] == "feat: x"


def test_bare_command_commit_flag_invokes_git_commit(
    staged_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--commit runs `git commit -F -` fed with the rendered message."""
    monkeypatch.setattr(
        "git_suggest.cli.require_backend_runner", lambda config: lambda prompt: _sample_draft_json()
    )
    captured = {}

    def fake_commit_with_message(message: str, edit: bool) -> None:
        captured["message"] = message
        captured["edit"] = edit

    monkeypatch.setattr("git_suggest.cli.commit_with_message", fake_commit_with_message)
    result = CliRunner().invoke(main, ["--commit"])
    assert result.exit_code == 0
    assert captured["edit"] is False
    assert captured["message"] == "feat(cli): wire up subcommands"


def test_bare_command_uses_spinner_when_forced_on(
    staged_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When select_output_mode is forced to spinner mode, the chain still works."""
    monkeypatch.setattr(
        "git_suggest.cli.select_output_mode", lambda is_tty, want_log, level: "spinner"
    )
    monkeypatch.setattr(
        "git_suggest.cli.require_backend_runner", lambda config: lambda prompt: _sample_draft_json()
    )
    result = CliRunner().invoke(main, [])
    assert result.exit_code == 0
    assert "feat(cli): wire up subcommands" in result.output


def test_bare_command_uses_log_mode_when_requested(
    staged_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--log forces log mode, and the chain still produces the right message."""
    monkeypatch.setattr(
        "git_suggest.cli.require_backend_runner", lambda config: lambda prompt: _sample_draft_json()
    )
    result = CliRunner().invoke(main, ["--log"])
    assert result.exit_code == 0
    assert "feat(cli): wire up subcommands" in result.output


def test_bare_command_short_circuits_with_no_staged_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bare `git-suggest` exits without calling the backend when nothing is staged."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "a.txt").write_text("hello\n")
    _git(tmp_path, "add", "a.txt")
    _git(tmp_path, "commit", "-q", "-m", "initial")
    monkeypatch.chdir(tmp_path)

    called = {"backend": False}

    def fake_require_backend_runner(config: object) -> object:
        called["backend"] = True
        raise AssertionError("backend should not be invoked with nothing staged")

    monkeypatch.setattr("git_suggest.cli.require_backend_runner", fake_require_backend_runner)
    result = CliRunner().invoke(main, [])
    assert result.exit_code == 0
    assert called["backend"] is False
    assert "No staged changes" in result.output


def test_draft_command_short_circuits_with_empty_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """`git-suggest draft` exits without calling the backend when stdin is empty."""
    called = {"backend": False}

    def fake_require_backend_runner(config: object) -> object:
        called["backend"] = True
        raise AssertionError("backend should not be invoked with empty input")

    monkeypatch.setattr("git_suggest.cli.require_backend_runner", fake_require_backend_runner)
    result = CliRunner().invoke(main, ["draft"], input="   \n")
    assert result.exit_code == 0
    assert called["backend"] is False
    assert "No staged changes" in result.output


def test_backend_failure_is_a_clean_click_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A BackendError from the runner surfaces as a readable error, not a traceback."""
    from git_suggest.backends import BackendError
    from git_suggest.cli import require_backend_runner

    def failing(prompt: str) -> str:
        raise BackendError("backend 'copilot' failed: prompt budget exceeded")

    monkeypatch.setattr("git_suggest.cli.get_backend_runner", lambda config: failing)
    runner = require_backend_runner(Config())
    with pytest.raises(click.ClickException, match="prompt budget exceeded"):
        runner("p")


def test_bump_command_writes_commits_and_prints_new_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`git-suggest bump` rewrites pyproject.toml, commits, and prints the new version.

    Seeds a version far in the past so today's (year, month) always
    differs from it, making the expected result (patch reset to 0)
    independent of when this test actually runs.
    """
    from datetime import date

    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "00.01.0"\n')
    _git(tmp_path, "add", "pyproject.toml")
    _git(tmp_path, "commit", "-q", "-m", "initial")
    monkeypatch.chdir(tmp_path)

    today = date.today()
    expected = f"{today.year % 100:02d}.{today.month:02d}.0"
    result = CliRunner().invoke(main, ["bump"])
    assert result.exit_code == 0
    assert expected in result.output
    assert f'version = "{expected}"' in (tmp_path / "pyproject.toml").read_text()


def test_scan_ref_command_reports_a_single_commits_own_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`git-suggest scan-ref HEAD` reports what HEAD itself changed."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "a.txt").write_text("one\n")
    _git(tmp_path, "add", "a.txt")
    _git(tmp_path, "commit", "-q", "-m", "initial")
    (tmp_path / "a.txt").write_text("one\ntwo\n")
    _git(tmp_path, "add", "a.txt")
    _git(tmp_path, "commit", "-q", "-m", "second")
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(main, ["scan-ref", "HEAD"])
    assert result.exit_code == 0
    assert "a.txt" in result.output
    assert "+two" in result.output


def test_changelog_command_appends_entries_and_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`git-suggest changelog` appends a draft document's entries and commits CHANGELOG.md."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n")
    _git(tmp_path, "add", "CHANGELOG.md")
    _git(tmp_path, "commit", "-q", "-m", "initial")
    monkeypatch.chdir(tmp_path)

    doc = DraftDocument(
        type=CommitType.FEAT,
        description="add thing",
        changelog=ChangelogSections(
            added=[
                ChangelogEntry(
                    affected_file="src/x.py", project_context="x", change_statement="Added a thing."
                )
            ]
        ),
    )
    result = CliRunner().invoke(main, ["changelog"], input=doc.model_dump_json())
    assert result.exit_code == 0
    text = (tmp_path / "CHANGELOG.md").read_text()
    assert "### Added\n- **src/x.py**:\n    Added a thing." in text
    log = subprocess.run(
        ["git", "log", "-1", "--pretty=%s"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert log == "docs(changelog): log add thing"


def test_release_command_stamps_and_prints_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`git-suggest release` stamps Unreleased, commits, and prints the version."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "remote", "add", "origin", "git@github.com:tokuchan/git-suggest.git")
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "26.09.0"\n')
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "initial")
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(main, ["release"])
    assert result.exit_code == 0
    assert "26.09.0" in result.output
    text = (tmp_path / "CHANGELOG.md").read_text()
    assert "## [26.09.0] -" in text


def test_scan_command_degrades_diffs_when_scan_max_chars_is_configured(
    staged_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end: a configured scan_max_chars makes `scan` stub oversized diffs (ADR 0030)."""
    from git_suggest.config import Config

    monkeypatch.setattr("git_suggest.scan.get_config", lambda: Config(scan_max_chars=1))
    result = CliRunner().invoke(main, ["scan"])
    assert result.exit_code == 0
    assert "## existing.txt (diff omitted: 1 lines changed)" in result.output
    assert "+line two" not in result.output
