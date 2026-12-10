"""Tests for the scan report builder, using a real temporary git repository."""

import subprocess
from pathlib import Path

import pytest

from git_suggest.config import Config
from git_suggest.scan import (
    absolute_git_dir,
    apply_scan_budget,
    build_scan_report,
    current_branch,
    current_head,
    diff_files,
    format_binary_entry,
    format_subject_budget_line,
    has_staged_changes,
    parse_numstat_line,
    repo_toplevel,
    subject_budget,
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repo with one committed file, ready for staged changes."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "existing.txt").write_text("line one\n")
    _git(tmp_path, "add", "existing.txt")
    _git(tmp_path, "commit", "-q", "-m", "initial")
    return tmp_path


def test_parse_numstat_line_text_file() -> None:
    """A text-file numstat line reports added/deleted counts and is not binary."""
    assert parse_numstat_line("1\t0\tfoo.py") == ("foo.py", False)


def test_parse_numstat_line_binary_file() -> None:
    """A binary-file numstat line uses '-' counts and is flagged binary."""
    assert parse_numstat_line("-\t-\timage.png") == ("image.png", True)


def test_staged_files_lists_modified_text_file(repo: Path) -> None:
    """A staged text-file modification is reported as non-binary."""
    (repo / "existing.txt").write_text("line one\nline two\n")
    _git(repo, "add", "existing.txt")
    assert diff_files(["--cached"], cwd=repo) == [("existing.txt", False)]


def test_staged_files_lists_binary_file(repo: Path) -> None:
    """A staged binary file (containing a NUL byte) is reported as binary."""
    (repo / "blob.bin").write_bytes(b"\x00\x01\x02")
    _git(repo, "add", "blob.bin")
    assert diff_files(["--cached"], cwd=repo) == [("blob.bin", True)]


def test_build_scan_report_includes_full_text_diff(repo: Path) -> None:
    """The report includes the full diff hunk for a staged text-file change."""
    (repo / "existing.txt").write_text("line one\nline two\n")
    _git(repo, "add", "existing.txt")
    report = build_scan_report(cwd=repo)
    assert "existing.txt" in report
    assert "+line two" in report


def test_build_scan_report_omits_binary_content(repo: Path) -> None:
    """The report lists a binary file by name only, without its content."""
    (repo / "blob.bin").write_bytes(b"\x00\x01\x02\x03")
    _git(repo, "add", "blob.bin")
    report = build_scan_report(cwd=repo)
    assert report.startswith("# subject-budget: max=72 preferred=50\n\n")
    assert report.endswith(format_binary_entry("blob.bin"))


def test_has_staged_changes_false_with_nothing_staged(repo: Path) -> None:
    """has_staged_changes is False right after a clean commit."""
    assert has_staged_changes(cwd=repo) is False


def test_has_staged_changes_true_with_a_staged_change(repo: Path) -> None:
    """has_staged_changes is True once a change is staged."""
    (repo / "existing.txt").write_text("line one\nline two\n")
    _git(repo, "add", "existing.txt")
    assert has_staged_changes(cwd=repo) is True


def test_build_scan_report_is_empty_with_nothing_staged(repo: Path) -> None:
    """build_scan_report short-circuits to an empty string with nothing staged."""
    assert build_scan_report(cwd=repo) == ""


def test_subject_budget_with_no_reference_uses_config_defaults() -> None:
    """With no reference, the budget is exactly the configured max/preferred."""
    assert subject_budget(None, Config()) == (72, 50)


def test_subject_budget_reduced_by_reference_prefix_length() -> None:
    """A reference prefix's length (plus ': ') is subtracted from both budgets."""
    # "AMCC-12202: " is 12 characters.
    assert subject_budget("AMCC-12202", Config()) == (72 - 12, 50 - 12)


def test_subject_budget_preferred_floors_at_zero_for_a_long_reference() -> None:
    """preferred never goes negative even if the reference alone exceeds it."""
    long_reference = "X" * 60
    max_len, preferred_len = subject_budget(long_reference, Config())
    assert preferred_len == 0
    assert max_len == 72 - len(long_reference) - 2


def test_format_subject_budget_line() -> None:
    """The budget line has the expected machine-readable shape."""
    assert format_subject_budget_line(65, 43) == "# subject-budget: max=65 preferred=43"


def test_build_scan_report_embeds_subject_budget_line(repo: Path) -> None:
    """The report always starts with a subject-budget line, reference or not."""
    (repo / "existing.txt").write_text("line one\nline two\n")
    _git(repo, "add", "existing.txt")
    report = build_scan_report(cwd=repo, reference="AMCC-12202")
    assert report.startswith("# subject-budget: max=60 preferred=38\n\n")


def test_current_branch_returns_branch_name(repo: Path) -> None:
    """current_branch reports the checked-out branch name verbatim."""
    _git(repo, "checkout", "-q", "-b", "feature/AMCC-12202")
    assert current_branch(cwd=repo) == "feature/AMCC-12202"


def test_absolute_git_dir_returns_dot_git_for_a_plain_repo(repo: Path) -> None:
    """A plain repo's git-dir is its own .git/ directory, as an absolute path."""
    assert absolute_git_dir(cwd=repo) == (repo / ".git").resolve()


def test_absolute_git_dir_resolves_submodule_to_modules_subdir(tmp_path: Path) -> None:
    """A submodule's git-dir is the superproject's .git/modules/<name>/, not its own .git."""
    sub_origin = tmp_path / "sub-origin"
    sub_origin.mkdir()
    _git(sub_origin, "init", "-q")
    _git(sub_origin, "config", "user.email", "test@example.com")
    _git(sub_origin, "config", "user.name", "Test")
    (sub_origin / "a.txt").write_text("a\n")
    _git(sub_origin, "add", "a.txt")
    _git(sub_origin, "commit", "-q", "-m", "initial")

    superproject = tmp_path / "superproject"
    superproject.mkdir()
    _git(superproject, "init", "-q")
    _git(superproject, "config", "user.email", "test@example.com")
    _git(superproject, "config", "user.name", "Test")
    _git(
        superproject,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        "-q",
        str(sub_origin),
        "sub",
    )

    submodule_dir = superproject / "sub"
    assert absolute_git_dir(cwd=submodule_dir) == (superproject / ".git" / "modules" / "sub")


def test_repo_toplevel_returns_the_realpath_of_the_working_tree(repo: Path) -> None:
    """repo_toplevel is the working tree root, even when asked from a subdirectory."""
    (repo / "sub").mkdir()
    assert repo_toplevel(cwd=repo / "sub") == repo.resolve()


def test_repo_toplevel_distinguishes_a_linked_worktree(repo: Path, tmp_path: Path) -> None:
    """A linked worktree's toplevel is its own directory, not the main checkout (ADR 0029)."""
    worktree = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", str(worktree), "-b", "other")
    assert repo_toplevel(cwd=worktree) == worktree.resolve()
    assert repo_toplevel(cwd=worktree) != repo_toplevel(cwd=repo)


def test_current_head_is_the_full_commit_sha(repo: Path) -> None:
    """current_head returns HEAD's full 40-character sha."""
    head = current_head(cwd=repo)
    assert head is not None and len(head) == 40
    assert (
        head
        == subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
        ).stdout.strip()
    )


def test_current_head_is_none_in_a_repo_with_no_commits(tmp_path: Path) -> None:
    """A freshly initialised repo has no HEAD yet, so current_head is None, not an error."""
    _git(tmp_path, "init", "-q")
    assert current_head(cwd=tmp_path) is None


def _golden_repo(tmp_path: Path) -> Path:
    """A fixed three-file staged change (two text, one binary) with deterministic blob hashes."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@e.com")
    _git(tmp_path, "config", "user.name", "T")
    (tmp_path / "a.txt").write_text("one\n")
    (tmp_path / "b.txt").write_text("alpha\nbeta\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "i")
    (tmp_path / "a.txt").write_text("one\ntwo\nthree\n")
    (tmp_path / "b.txt").write_text("alpha\n")
    (tmp_path / "c.bin").write_bytes(b"\x00\x01\x02")
    _git(tmp_path, "add", "-A")
    return tmp_path


_GOLDEN_REPORT = (
    "# subject-budget: max=72 preferred=50\n\n"
    "## a.txt\n\ndiff --git a/a.txt b/a.txt\nindex 5626abf..4cb29ea 100644\n"
    "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1,3 @@\n one\n+two\n+three\n\n\n"
    "## b.txt\n\ndiff --git a/b.txt b/b.txt\nindex fbbee86..4a58007 100644\n"
    "--- a/b.txt\n+++ b/b.txt\n@@ -1,2 +1 @@\n alpha\n-beta\n\n\n"
    "## c.bin (binary file, content omitted)"
)


def test_default_scan_report_is_byte_identical_to_the_pre_cap_output(tmp_path: Path) -> None:
    """Regression (ADR 0004/0030): scan_max_chars=0 leaves the report exactly as it always was."""
    repo = _golden_repo(tmp_path)
    assert build_scan_report(cwd=repo, config=Config()) == _GOLDEN_REPORT


def test_scan_report_unchanged_when_it_fits_within_a_cap(tmp_path: Path) -> None:
    """A generous scan_max_chars changes nothing: truncation only starts once it is exceeded."""
    repo = _golden_repo(tmp_path)
    assert build_scan_report(cwd=repo, config=Config(scan_max_chars=100_000)) == _GOLDEN_REPORT


def test_scan_report_degrades_files_past_the_budget_in_order(tmp_path: Path) -> None:
    """Over budget, files keep full hunks in order until it is spent; the rest become stubs."""
    repo = _golden_repo(tmp_path)
    first_entry = _GOLDEN_REPORT.split("\n\n## b.txt")[0].split("\n\n", 1)[1]
    report = build_scan_report(cwd=repo, config=Config(scan_max_chars=len(first_entry)))
    assert "+two" in report  # a.txt, first in order, kept in full
    assert "## b.txt (diff omitted: 1 lines changed)" in report  # b.txt: 0 added + 1 deleted
    assert "-beta" not in report
    assert "## c.bin (binary file, content omitted)" in report  # binary entries unchanged


# (path, is_binary, lines changed): the shape apply_scan_budget takes alongside the entries.
_FILES = [("a.py", False, 3), ("b.py", False, 4), ("c.png", True, 0), ("d.py", False, 5)]
_ENTRIES = [
    "## a.py\n\n" + "A" * 10,
    "## b.py\n\n" + "B" * 10,
    "## c.png (binary file, content omitted)",
    "## d.py\n\n" + "D" * 10,
]
_TEXT_LEN = len(_ENTRIES[0]) + len(_ENTRIES[1]) + len(_ENTRIES[3])


def test_apply_scan_budget_zero_means_unlimited() -> None:
    """A cap of 0 (the default) returns the entries untouched."""
    assert apply_scan_budget(_FILES, _ENTRIES, 0) == _ENTRIES


def test_apply_scan_budget_exactly_at_the_cap_is_unchanged() -> None:
    """Text entries totalling exactly the cap still fit, so nothing is degraded."""
    assert apply_scan_budget(_FILES, _ENTRIES, _TEXT_LEN) == _ENTRIES


def test_apply_scan_budget_one_char_over_degrades_only_the_tail() -> None:
    """One character over the cap degrades the last text file but keeps earlier ones whole."""
    result = apply_scan_budget(_FILES, _ENTRIES, _TEXT_LEN - 1)
    assert result[:3] == _ENTRIES[:3]
    assert result[3] == "## d.py (diff omitted: 5 lines changed)"


def test_apply_scan_budget_degrades_every_text_file_after_the_first_that_does_not_fit() -> None:
    """Once the budget is spent, all later text files degrade, even ones small enough to fit."""
    small_then_big_then_small = ["## a\n\nAAAAA", "## b\n\n" + "B" * 50, "## c\n\nC"]
    files = [("a", False, 1), ("b", False, 2), ("c", False, 3)]
    result = apply_scan_budget(files, small_then_big_then_small, 20)
    assert result == [
        "## a\n\nAAAAA",
        "## b (diff omitted: 2 lines changed)",
        "## c (diff omitted: 3 lines changed)",
    ]


def test_apply_scan_budget_a_first_file_over_budget_degrades_everything_but_binaries() -> None:
    """If even the first text file exceeds the cap, all text files become stubs."""
    result = apply_scan_budget(_FILES, _ENTRIES, 1)
    assert result == [
        "## a.py (diff omitted: 3 lines changed)",
        "## b.py (diff omitted: 4 lines changed)",
        _ENTRIES[2],
        "## d.py (diff omitted: 5 lines changed)",
    ]


def test_apply_scan_budget_warns_naming_each_degraded_file(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A warning names every file whose diff was dropped, so the user can see what was lost."""
    with caplog.at_level("WARNING"):
        apply_scan_budget(_FILES, _ENTRIES, 1)
    warning = " ".join(record.message for record in caplog.records if record.levelname == "WARNING")
    for path in ("a.py", "b.py", "d.py"):
        assert path in warning
    assert "c.png" not in warning


def test_apply_scan_budget_a_file_that_exactly_fills_the_budget_is_kept() -> None:
    """A text file whose entry equals the remaining budget is kept; only the next one degrades."""
    result = apply_scan_budget(_FILES, _ENTRIES, len(_ENTRIES[0]))
    assert result[0] == _ENTRIES[0]
    assert result[1] == "## b.py (diff omitted: 4 lines changed)"
