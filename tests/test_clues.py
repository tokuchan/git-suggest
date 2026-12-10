"""Tests for the SQLite-backed clue store (ADR 0029)."""

import sqlite3
import string
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from git_suggest.clues import (
    add_clue,
    clear_clues,
    delete_used_clues,
    expire_stale,
    list_clues,
    load_draft_clues,
    mark_used,
    open_store,
    record_clues_used,
    remove_clues,
    select_clues,
)


def test_open_store_creates_parent_dirs_and_table(tmp_path: Path) -> None:
    """open_store creates missing parent directories and the clues table."""
    db_path = tmp_path / "nested" / "clues.db"
    conn = open_store(db_path)
    try:
        assert db_path.parent.is_dir()
        cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='clues'")
        assert cursor.fetchone() is not None
    finally:
        conn.close()


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    """A clue store opened on a fresh file under tmp_path; never the real store."""
    store = open_store(tmp_path / "clues.db")
    yield store
    store.close()


def test_add_clue_then_list_clues_round_trips_with_defaults(conn: sqlite3.Connection) -> None:
    """A clue added with only required fields lists back with its defaults applied."""
    clue_id = add_clue(conn, repo="/repo", body="Reverts formatting only, no logic change.")
    clues = list_clues(conn, repo="/repo")
    assert len(clues) == 1
    clue = clues[0]
    assert clue.id == clue_id
    assert clue.repo == "/repo"
    assert clue.path is None
    assert clue.body == "Reverts formatting only, no logic change."
    assert clue.source is None
    assert clue.durable is False
    assert clue.used_at_head is None
    assert clue.created_at  # non-empty, format not asserted here


def test_add_clue_stores_path_durable_and_source(conn: sqlite3.Connection) -> None:
    """Optional add_clue fields (path/durable/source) round-trip unchanged."""
    add_clue(
        conn,
        repo="/repo",
        body="Keep this around.",
        path="src/a",
        durable=True,
        source="agent-x",
    )
    clue = list_clues(conn, repo="/repo")[0]
    assert clue.path == "src/a"
    assert clue.durable is True
    assert clue.source == "agent-x"


def test_list_clues_is_scoped_to_repo(conn: sqlite3.Connection) -> None:
    """A clue added for one repo never shows up when listing a different repo."""
    add_clue(conn, repo="/repo-a", body="For repo A.")
    add_clue(conn, repo="/repo-b", body="For repo B.")
    clues_a = list_clues(conn, repo="/repo-a")
    assert [clue.body for clue in clues_a] == ["For repo A."]


def test_remove_clues_deletes_only_the_given_ids(conn: sqlite3.Connection) -> None:
    """remove_clues deletes the named ids, leaving every other clue intact."""
    keep_id = add_clue(conn, repo="/repo", body="Keep.")
    drop_id = add_clue(conn, repo="/repo", body="Drop.")
    remove_clues(conn, [drop_id])
    remaining = list_clues(conn, repo="/repo")
    assert [clue.id for clue in remaining] == [keep_id]


def test_clear_clues_removes_all_for_repo_but_not_other_repos(conn: sqlite3.Connection) -> None:
    """clear_clues wipes every clue for one repo, leaving other repos untouched."""
    add_clue(conn, repo="/repo-a", body="One.")
    add_clue(conn, repo="/repo-a", body="Two.")
    add_clue(conn, repo="/repo-b", body="Elsewhere.")
    clear_clues(conn, repo="/repo-a")
    assert list_clues(conn, repo="/repo-a") == []
    assert [clue.body for clue in list_clues(conn, repo="/repo-b")] == ["Elsewhere."]


def test_select_clues_includes_repo_wide_clue_regardless_of_staged_paths(
    conn: sqlite3.Connection,
) -> None:
    """A clue with no path (repo-wide) is selected even with unrelated staged paths."""
    add_clue(conn, repo="/repo", body="Whole-repo intent.")
    selected = select_clues(conn, repo="/repo", staged_paths=["unrelated/file.py"])
    assert [clue.body for clue in selected] == ["Whole-repo intent."]


def test_select_clues_includes_clue_matching_staged_file_exactly(
    conn: sqlite3.Connection,
) -> None:
    """A clue scoped to a path exactly equal to a staged file is selected."""
    add_clue(conn, repo="/repo", body="About this file.", path="src/a.py")
    selected = select_clues(conn, repo="/repo", staged_paths=["src/a.py"])
    assert [clue.body for clue in selected] == ["About this file."]


def test_select_clues_includes_clue_whose_path_is_a_directory_prefix(
    conn: sqlite3.Connection,
) -> None:
    """A clue scoped to a directory is selected when a staged file is inside it."""
    add_clue(conn, repo="/repo", body="About this directory.", path="src/a")
    selected = select_clues(conn, repo="/repo", staged_paths=["src/a/b.py"])
    assert [clue.body for clue in selected] == ["About this directory."]


def test_select_clues_excludes_clue_whose_path_only_partially_matches_a_segment(
    conn: sqlite3.Connection,
) -> None:
    """Prefix matching is by path segment, not raw string: 'src/a' must not match 'src/ab/x'."""
    add_clue(conn, repo="/repo", body="Should not apply.", path="src/a")
    selected = select_clues(conn, repo="/repo", staged_paths=["src/ab/x"])
    assert selected == []


def test_select_clues_excludes_clue_with_no_matching_staged_path(
    conn: sqlite3.Connection,
) -> None:
    """A path-scoped clue is excluded when no staged file falls under its path."""
    add_clue(conn, repo="/repo", body="Unrelated.", path="src/a")
    selected = select_clues(conn, repo="/repo", staged_paths=["other/file.py"])
    assert selected == []


def test_select_clues_excludes_clues_from_other_repos(conn: sqlite3.Connection) -> None:
    """A clue for a different repo is never selected, even with matching staged paths."""
    add_clue(conn, repo="/other-repo", body="Elsewhere.")
    selected = select_clues(conn, repo="/repo", staged_paths=["src/a.py"])
    assert selected == []


_PATH_SEGMENT = st.text(alphabet=string.ascii_lowercase + string.digits, min_size=1, max_size=5)
_PATH_SEGMENTS = st.lists(_PATH_SEGMENT, min_size=1, max_size=4)


@given(clue_segments=_PATH_SEGMENTS, staged_segments=_PATH_SEGMENTS)
def test_select_clues_property_matches_by_segment_not_raw_string(
    clue_segments: list[str], staged_segments: list[str]
) -> None:
    """A path-scoped clue is selected iff its segments are a leading prefix of the staged
    path's segments -- the property ADR 0009 calls out, catching raw-string false matches
    (e.g. 'src/a' vs 'src/ab/x') across many generated paths, not just the one example above.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        store = open_store(Path(tmp_dir) / "clues.db")
        try:
            clue_path = "/".join(clue_segments)
            staged_path = "/".join(staged_segments)
            add_clue(store, repo="/repo", body="x", path=clue_path)
            selected = select_clues(store, repo="/repo", staged_paths=[staged_path])
            expected_match = staged_segments[: len(clue_segments)] == clue_segments
            assert bool(selected) == expected_match
        finally:
            store.close()


def test_mark_used_sets_used_at_head_only_for_the_given_ids(conn: sqlite3.Connection) -> None:
    """mark_used stamps used_at_head on the named ids, leaving other clues untouched."""
    marked_id = add_clue(conn, repo="/repo", body="One-shot.")
    untouched_id = add_clue(conn, repo="/repo", body="Another.")
    mark_used(conn, [marked_id], head="abc123")
    clues = {clue.id: clue for clue in list_clues(conn, repo="/repo")}
    assert clues[marked_id].used_at_head == "abc123"
    assert clues[untouched_id].used_at_head is None


def test_expire_stale_deletes_one_shot_clue_once_head_has_moved_on(
    conn: sqlite3.Connection,
) -> None:
    """A one-shot clue used at an older HEAD is deleted once HEAD has advanced."""
    clue_id = add_clue(conn, repo="/repo", body="Used already.")
    mark_used(conn, [clue_id], head="old-sha")
    expire_stale(conn, repo="/repo", head="new-sha")
    assert list_clues(conn, repo="/repo") == []


def test_expire_stale_keeps_one_shot_clue_never_used(conn: sqlite3.Connection) -> None:
    """A one-shot clue that was never used (used_at_head still NULL) is kept."""
    add_clue(conn, repo="/repo", body="Not used yet.")
    expire_stale(conn, repo="/repo", head="any-sha")
    assert len(list_clues(conn, repo="/repo")) == 1


def test_expire_stale_keeps_one_shot_clue_used_at_current_head(
    conn: sqlite3.Connection,
) -> None:
    """A one-shot clue used_at_head == the current head is kept: HEAD hasn't moved on yet."""
    clue_id = add_clue(conn, repo="/repo", body="Used just now.")
    mark_used(conn, [clue_id], head="same-sha")
    expire_stale(conn, repo="/repo", head="same-sha")
    assert len(list_clues(conn, repo="/repo")) == 1


def test_expire_stale_never_deletes_durable_clues(conn: sqlite3.Connection) -> None:
    """A durable clue is kept even once used and HEAD has moved on."""
    clue_id = add_clue(conn, repo="/repo", body="Stays forever.", durable=True)
    mark_used(conn, [clue_id], head="old-sha")
    expire_stale(conn, repo="/repo", head="new-sha")
    assert len(list_clues(conn, repo="/repo")) == 1


def test_expire_stale_is_scoped_to_repo(conn: sqlite3.Connection) -> None:
    """expire_stale only touches clues for the given repo, never another repo's."""
    other_id = add_clue(conn, repo="/other-repo", body="Elsewhere, also stale.")
    mark_used(conn, [other_id], head="old-sha")
    expire_stale(conn, repo="/repo", head="new-sha")
    assert len(list_clues(conn, repo="/other-repo")) == 1


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return result.stdout.strip()


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A real git repo with one commit, so it has a HEAD; its clue store is db_path(git_repo)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.txt").write_text("a\n")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "initial")
    return repo


def db_path(repo: Path) -> Path:
    """Where the tests keep the clue store for `repo`: beside it, never the real store."""
    return repo.parent / "clues.db"


def _add(repo: Path, body: str, **kwargs: object) -> int:
    with closing(open_store(db_path(repo))) as store:
        return add_clue(store, str(repo.resolve()), body, **kwargs)


def _all(repo: Path) -> list:
    with closing(open_store(db_path(repo))) as store:
        return list_clues(store, str(repo.resolve()))


def test_load_draft_clues_with_no_store_returns_nothing_and_creates_no_file(
    git_repo: Path,
) -> None:
    """A missing store means no clues, and merely looking must not create it."""
    assert load_draft_clues(db_path(git_repo), ["a.txt"], cwd=git_repo) == []
    assert not db_path(git_repo).exists()


def test_load_draft_clues_selects_repo_wide_and_matching_path_clues(git_repo: Path) -> None:
    """Repo-wide clues and clues whose path prefixes a staged file are loaded; others aren't."""
    _add(git_repo, "wide")
    _add(git_repo, "matching", path="src")
    _add(git_repo, "unrelated", path="docs")
    clues = load_draft_clues(db_path(git_repo), ["src/x.py"], cwd=git_repo)
    assert sorted(clue.body for clue in clues) == ["matching", "wide"]


def test_load_draft_clues_expires_one_shot_clues_used_at_an_older_head(git_repo: Path) -> None:
    """A one-shot clue used at a previous HEAD is expired before selection (lazy HEAD check)."""
    stale_id = _add(git_repo, "stale")
    with closing(open_store(db_path(git_repo))) as store:
        mark_used(store, [stale_id], "0" * 40)  # not the current HEAD
    assert load_draft_clues(db_path(git_repo), ["a.txt"], cwd=git_repo) == []
    assert _all(git_repo) == []


def test_load_draft_clues_outside_a_repo_returns_nothing(tmp_path: Path) -> None:
    """With no git repository there is no repo key, so there are simply no clues."""
    plain = tmp_path / "plain"
    plain.mkdir()
    with closing(open_store(tmp_path / "clues.db")) as store:
        add_clue(store, "/anything", "x")
    assert load_draft_clues(tmp_path / "clues.db", ["a.txt"], cwd=plain) == []


def test_record_clues_used_stamps_one_shot_clues_with_head_and_skips_durable(
    git_repo: Path,
) -> None:
    """Using one-shot clues records HEAD on them; durable clues are left untouched."""
    one_shot_id = _add(git_repo, "once")
    durable_id = _add(git_repo, "forever", durable=True)
    used = load_draft_clues(db_path(git_repo), ["a.txt"], cwd=git_repo)
    record_clues_used(db_path(git_repo), used, cwd=git_repo)
    by_id = {clue.id: clue for clue in _all(git_repo)}
    assert by_id[one_shot_id].used_at_head == _git(git_repo, "rev-parse", "HEAD")
    assert by_id[durable_id].used_at_head is None


def test_record_clues_used_with_nothing_used_creates_no_store(git_repo: Path) -> None:
    """Recording an empty selection must not create the store file."""
    record_clues_used(db_path(git_repo), [], cwd=git_repo)
    assert not db_path(git_repo).exists()


def test_delete_used_clues_removes_one_shot_but_keeps_durable(git_repo: Path) -> None:
    """After a successful commit the used one-shot clues go; durable ones stay."""
    _add(git_repo, "once")
    durable_id = _add(git_repo, "forever", durable=True)
    used = load_draft_clues(db_path(git_repo), ["a.txt"], cwd=git_repo)
    delete_used_clues(db_path(git_repo), used)
    assert [clue.id for clue in _all(git_repo)] == [durable_id]
