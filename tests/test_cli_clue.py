"""Tests for the `clue` subcommand group (ADR 0020), driven through the CLI."""

import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from git_suggest.cli import main
from git_suggest.clues import add_clue, list_clues, open_store
from git_suggest.config import Config


@pytest.fixture
def clue_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git repo (made cwd) whose clue store lives under tmp_path, never the real one."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    monkeypatch.chdir(repo)
    config = Config(clue_db_path=tmp_path / "data" / "clues.db")
    monkeypatch.setattr("git_suggest.cli.get_config", lambda: config)
    return repo


def test_clue_add_then_list_shows_the_clue(clue_repo: Path) -> None:
    """A clue added with -m shows up, body included, in `clue list`."""
    added = CliRunner().invoke(main, ["clue", "add", "-m", "Formatting revert only."])
    assert added.exit_code == 0
    listed = CliRunner().invoke(main, ["clue", "list"])
    assert listed.exit_code == 0
    assert "Formatting revert only." in listed.output


def test_clue_add_reads_text_from_stdin(clue_repo: Path) -> None:
    """With no -m/--file, `clue add` takes the clue text from stdin."""
    added = CliRunner().invoke(main, ["clue", "add"], input="From stdin.\n")
    assert added.exit_code == 0
    assert "From stdin." in CliRunner().invoke(main, ["clue", "list"]).output


def test_clue_add_reads_text_from_file(clue_repo: Path, tmp_path: Path) -> None:
    """`clue add --file F` takes the clue text from F."""
    note = tmp_path / "note.txt"
    note.write_text("From a file.\n")
    added = CliRunner().invoke(main, ["clue", "add", "--file", str(note)])
    assert added.exit_code == 0
    assert "From a file." in CliRunner().invoke(main, ["clue", "list"]).output


def test_clue_add_rejects_message_with_file(clue_repo: Path, tmp_path: Path) -> None:
    """-m and --file together are ambiguous, so a hard error."""
    note = tmp_path / "note.txt"
    note.write_text("x")
    result = CliRunner().invoke(main, ["clue", "add", "-m", "y", "--file", str(note)])
    assert result.exit_code != 0
    assert "mutually exclusive" in result.output


def test_clue_add_rejects_empty_text(clue_repo: Path) -> None:
    """A blank clue is an error, and nothing is stored."""
    result = CliRunner().invoke(main, ["clue", "add"], input="  \n")
    assert result.exit_code != 0
    assert "empty" in result.output
    assert "No clues" in CliRunner().invoke(main, ["clue", "list"]).output


def test_clue_add_options_show_in_list(clue_repo: Path) -> None:
    """--path/--durable/--source are stored and visible in `clue list`."""
    added = CliRunner().invoke(
        main,
        ["clue", "add", "-m", "Scoped.", "--path", "src/a", "--durable", "--source", "agent-x"],
    )
    assert added.exit_code == 0
    output = CliRunner().invoke(main, ["clue", "list"]).output
    assert "[durable]" in output
    assert "path=src/a" in output
    assert "source=agent-x" in output


def test_clue_list_labels_default_clue_one_shot(clue_repo: Path) -> None:
    """A clue added without --durable is labelled one-shot."""
    CliRunner().invoke(main, ["clue", "add", "-m", "Once."])
    assert "[one-shot]" in CliRunner().invoke(main, ["clue", "list"]).output


@pytest.mark.parametrize(
    ("given", "shown"),
    [("src//a/", "path=src/a"), ("src/x/../a", "path=src/a"), ("./src/a", "path=src/a")],
)
def test_clue_add_normalises_path(clue_repo: Path, given: str, shown: str) -> None:
    """--path is normalised to a clean repo-relative path before storing."""
    CliRunner().invoke(main, ["clue", "add", "-m", "x", "--path", given])
    assert shown in CliRunner().invoke(main, ["clue", "list"]).output


def test_clue_add_dot_path_means_whole_repo(clue_repo: Path) -> None:
    """--path . is the whole repo, stored as no path."""
    CliRunner().invoke(main, ["clue", "add", "-m", "x", "--path", "."])
    assert "path=" not in CliRunner().invoke(main, ["clue", "list"]).output


@pytest.mark.parametrize("bad", ["/etc", "../outside", "src/../../outside"])
def test_clue_add_rejects_path_outside_repo(clue_repo: Path, bad: str) -> None:
    """Absolute paths and paths escaping the repo are rejected, storing nothing."""
    result = CliRunner().invoke(main, ["clue", "add", "-m", "x", "--path", bad])
    assert result.exit_code != 0
    assert "repo-relative" in result.output
    assert "No clues" in CliRunner().invoke(main, ["clue", "list"]).output


def _clue_ids(output: str) -> list[str]:
    """The leading id of each clue header line in `clue list` output."""
    return [line.split()[0] for line in output.splitlines() if line and not line.startswith(" ")]


def test_clue_rm_removes_only_the_named_clues(clue_repo: Path) -> None:
    """`clue rm ID...` deletes just those clues."""
    for text in ("a", "b", "c"):
        CliRunner().invoke(main, ["clue", "add", "-m", text])
    result = CliRunner().invoke(main, ["clue", "rm", "1", "3"])
    assert result.exit_code == 0
    assert _clue_ids(CliRunner().invoke(main, ["clue", "list"]).output) == ["2"]


def test_clue_rm_unknown_id_is_an_error_and_deletes_nothing(clue_repo: Path) -> None:
    """If any id is unknown, `clue rm` fails without deleting the valid ones."""
    CliRunner().invoke(main, ["clue", "add", "-m", "a"])
    result = CliRunner().invoke(main, ["clue", "rm", "1", "99"])
    assert result.exit_code != 0
    assert "99" in result.output
    assert _clue_ids(CliRunner().invoke(main, ["clue", "list"]).output) == ["1"]


def test_clue_rm_refuses_another_repos_clue(clue_repo: Path) -> None:
    """A clue id that belongs to a different repo is treated as unknown here."""
    with closing(open_store(clue_repo.parent / "data" / "clues.db")) as conn:
        other_id = add_clue(conn, "/somewhere/else", "Not yours.")
    result = CliRunner().invoke(main, ["clue", "rm", str(other_id)])
    assert result.exit_code != 0
    with closing(open_store(clue_repo.parent / "data" / "clues.db")) as conn:
        assert len(list_clues(conn, "/somewhere/else")) == 1


def test_clue_clear_removes_this_repos_clues_only(clue_repo: Path) -> None:
    """`clue clear` wipes the current repo's clues but not another repo's."""
    CliRunner().invoke(main, ["clue", "add", "-m", "mine"])
    with closing(open_store(clue_repo.parent / "data" / "clues.db")) as conn:
        add_clue(conn, "/somewhere/else", "Theirs.")
    result = CliRunner().invoke(main, ["clue", "clear"])
    assert result.exit_code == 0
    assert "No clues" in CliRunner().invoke(main, ["clue", "list"]).output
    with closing(open_store(clue_repo.parent / "data" / "clues.db")) as conn:
        assert len(list_clues(conn, "/somewhere/else")) == 1


def test_bare_clue_prints_help_and_creates_no_store(clue_repo: Path) -> None:
    """`git-suggest clue` with no subcommand is read-only: help only, no store file."""
    result = CliRunner().invoke(main, ["clue"])
    assert result.exit_code == 0
    assert "clue add" in result.output
    assert not (clue_repo.parent / "data").exists()


@pytest.mark.parametrize("args", [["list"], ["rm", "1"], ["clear"]])
def test_clue_read_and_delete_commands_do_not_create_a_missing_store(
    clue_repo: Path, args: list[str]
) -> None:
    """With no store yet, list/rm/clear treat it as empty and never create the file."""
    CliRunner().invoke(main, ["clue", *args])
    assert not (clue_repo.parent / "data").exists()


def test_clue_list_with_no_store_reports_no_clues(clue_repo: Path) -> None:
    """A missing store simply means no clues."""
    result = CliRunner().invoke(main, ["clue", "list"])
    assert result.exit_code == 0
    assert "No clues" in result.output


def test_clue_commands_outside_a_repo_fail_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside a git repository, clue commands give a clear error, not a traceback."""
    outside = tmp_path / "plain"
    outside.mkdir()
    monkeypatch.chdir(outside)
    monkeypatch.setattr(
        "git_suggest.cli.get_config", lambda: Config(clue_db_path=tmp_path / "clues.db")
    )
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    result = CliRunner().invoke(main, ["clue", "list"])
    assert result.exit_code != 0
    assert "git repository" in result.output
