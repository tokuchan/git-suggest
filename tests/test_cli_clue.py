"""Tests for the `clue` subcommand group (ADR 0029), driven through the CLI."""

import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from git_suggest.cli import main
from git_suggest.clues import add_clue, list_clues, open_store
from git_suggest.config import Config
from git_suggest.model import ChangelogSections, CommitType, DraftDocument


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


@pytest.fixture
def drafting_repo(clue_repo: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """clue_repo plus a commit, a staged change, and a stub backend that records its prompts."""
    for args in (
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "Test"],
    ):
        subprocess.run(["git", *args], cwd=clue_repo, check=True)
    (clue_repo / "existing.txt").write_text("one\n")
    subprocess.run(["git", "add", "existing.txt"], cwd=clue_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=clue_repo, check=True)
    (clue_repo / "existing.txt").write_text("one\ntwo\n")
    subprocess.run(["git", "add", "existing.txt"], cwd=clue_repo, check=True)

    prompts: list[str] = []
    draft_json = DraftDocument(
        type=CommitType.FEAT, scope="cli", description="x", changelog=ChangelogSections()
    ).model_dump_json()

    def runner(prompt: str) -> str:
        prompts.append(prompt)
        return draft_json

    monkeypatch.setattr("git_suggest.cli.require_backend_runner", lambda config: runner)
    return {"repo": clue_repo, "prompts": prompts, "db": clue_repo.parent / "data" / "clues.db"}


def _head(repo: Path) -> str:
    out = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


def _stored(drafting_repo: dict) -> list:
    with closing(open_store(drafting_repo["db"])) as conn:
        return list_clues(conn, str(drafting_repo["repo"].resolve()))


def test_draft_subcommand_puts_clues_in_the_prompt_and_marks_one_shot_used(
    drafting_repo: dict,
) -> None:
    """`draft` sends the repo's clues to the backend and stamps the one-shot ones with HEAD."""
    CliRunner().invoke(main, ["clue", "add", "-m", "Because of the retry bug."])
    result = CliRunner().invoke(main, ["draft"], input="## existing.txt\n+two")
    assert result.exit_code == 0
    assert "Because of the retry bug." in drafting_repo["prompts"][0]
    assert _stored(drafting_repo)[0].used_at_head == _head(drafting_repo["repo"])


def test_draft_subcommand_creates_no_store_when_there_are_no_clues(drafting_repo: dict) -> None:
    """Running `draft` with no clue store never creates one just by looking."""
    result = CliRunner().invoke(main, ["draft"], input="## existing.txt\n+two")
    assert result.exit_code == 0
    assert not drafting_repo["db"].exists()
    assert "Clues" not in drafting_repo["prompts"][0]


def test_bare_command_only_includes_clues_whose_path_matches_a_staged_file(
    drafting_repo: dict,
) -> None:
    """The bare command scopes clues by the really-staged paths (existing.txt here)."""
    CliRunner().invoke(
        main, ["clue", "add", "-m", "About the staged file.", "--path", "existing.txt"]
    )
    CliRunner().invoke(main, ["clue", "add", "-m", "About something else.", "--path", "other"])
    result = CliRunner().invoke(main, [])
    assert result.exit_code == 0
    assert "About the staged file." in drafting_repo["prompts"][0]
    assert "About something else." not in drafting_repo["prompts"][0]


def test_bare_command_printing_a_suggestion_keeps_the_clue_but_marks_it_used(
    drafting_repo: dict,
) -> None:
    """The print-only (lazygit) flow can't see a commit happen, so the clue stays, marked used."""
    CliRunner().invoke(main, ["clue", "add", "-m", "Keep me for now."])
    CliRunner().invoke(main, [])
    (clue,) = _stored(drafting_repo)
    assert clue.used_at_head == _head(drafting_repo["repo"])


def test_bare_commit_deletes_used_one_shot_clues_but_keeps_durable_ones(
    drafting_repo: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After `--commit` succeeds the used one-shot clue is gone; a durable clue stays."""
    CliRunner().invoke(main, ["clue", "add", "-m", "Once only."])
    CliRunner().invoke(main, ["clue", "add", "-m", "Always true.", "--durable"])
    monkeypatch.setattr("git_suggest.cli.commit_with_message", lambda message, edit: None)
    result = CliRunner().invoke(main, ["--commit"])
    assert result.exit_code == 0
    assert [clue.body for clue in _stored(drafting_repo)] == ["Always true."]


def test_bare_commit_that_fails_keeps_the_clues(
    drafting_repo: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the commit fails (or the editor is aborted) no clue is deleted."""

    def failing_commit(message: str, edit: bool) -> None:
        raise subprocess.CalledProcessError(1, ["git", "commit"])

    CliRunner().invoke(main, ["clue", "add", "-m", "Do not lose me."])
    monkeypatch.setattr("git_suggest.cli.commit_with_message", failing_commit)
    result = CliRunner().invoke(main, ["--commit"])
    assert result.exit_code != 0
    assert [clue.body for clue in _stored(drafting_repo)] == ["Do not lose me."]
