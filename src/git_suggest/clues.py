"""SQLite-backed store for agent-supplied clues (ADR 0029).

Clues are short, free-text notes an agent or person leaves for `draft` to
fold into its prompt as author-supplied intent (see CONTEXT.md, "Clue").
Standard-library `sqlite3` only; no new dependency.
"""

from __future__ import annotations

import logging
import sqlite3
import subprocess
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from git_suggest.scan import current_head, repo_toplevel

logger = logging.getLogger(__name__)

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS clues (
    id INTEGER PRIMARY KEY,
    repo TEXT NOT NULL,
    path TEXT,
    body TEXT NOT NULL,
    source TEXT,
    durable INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    used_at_head TEXT
)
"""


def open_store(path: Path) -> sqlite3.Connection:
    """Open (creating if absent) the clue store at `path`, with its table ready.

    Creates `path`'s parent directories if missing.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(_CREATE_TABLE)
    conn.commit()
    return conn


class Clue(BaseModel):
    """One stored clue row (see CONTEXT.md, "Clue")."""

    model_config = ConfigDict(frozen=True)

    id: int
    repo: str
    path: str | None
    body: str
    source: str | None
    durable: bool
    created_at: str
    used_at_head: str | None


def _clue_from_row(row: sqlite3.Row) -> Clue:
    """Build a Clue from one `clues` table row."""
    return Clue(
        id=row["id"],
        repo=row["repo"],
        path=row["path"],
        body=row["body"],
        source=row["source"],
        durable=bool(row["durable"]),
        created_at=row["created_at"],
        used_at_head=row["used_at_head"],
    )


def add_clue(
    conn: sqlite3.Connection,
    repo: str,
    body: str,
    *,
    path: str | None = None,
    durable: bool = False,
    source: str | None = None,
) -> int:
    """Insert a new clue and return its id."""
    created_at = datetime.now(UTC).isoformat()
    cursor = conn.execute(
        "INSERT INTO clues (repo, path, body, source, durable, created_at, used_at_head) "
        "VALUES (?, ?, ?, ?, ?, ?, NULL)",
        (repo, path, body, source, int(durable), created_at),
    )
    conn.commit()
    return cursor.lastrowid


def list_clues(conn: sqlite3.Connection, repo: str) -> list[Clue]:
    """Return every clue stored for `repo`, in insertion order."""
    rows = conn.execute("SELECT * FROM clues WHERE repo = ? ORDER BY id", (repo,)).fetchall()
    return [_clue_from_row(row) for row in rows]


def remove_clues(conn: sqlite3.Connection, ids: Sequence[int]) -> None:
    """Delete the clues with the given ids. Unknown ids are silently ignored."""
    if not ids:
        return
    placeholders = ", ".join("?" for _ in ids)
    conn.execute(f"DELETE FROM clues WHERE id IN ({placeholders})", tuple(ids))
    conn.commit()


def clear_clues(conn: sqlite3.Connection, repo: str) -> None:
    """Delete every clue stored for `repo`."""
    conn.execute("DELETE FROM clues WHERE repo = ?", (repo,))
    conn.commit()


def select_clues(conn: sqlite3.Connection, repo: str, staged_paths: Sequence[str]) -> list[Clue]:
    """Return repo-wide clues plus those whose path prefixes a staged file (ADR 0029).

    Matching is by path *segment*, not raw string: a clue scoped to "src/a"
    matches a staged "src/a/b.py" or "src/a" itself, but never "src/ab/x".
    """
    staged_segments = [path.split("/") for path in staged_paths]
    return [
        clue
        for clue in list_clues(conn, repo)
        if clue.path is None or _is_path_prefix(clue.path, staged_segments)
    ]


def _is_path_prefix(clue_path: str, staged_segments: list[list[str]]) -> bool:
    """True if `clue_path`'s segments are a leading prefix of any staged path's segments."""
    clue_segments = clue_path.split("/")
    return any(segments[: len(clue_segments)] == clue_segments for segments in staged_segments)


def mark_used(conn: sqlite3.Connection, ids: Sequence[int], head: str) -> None:
    """Stamp the given clue ids with `head` as their used_at_head."""
    if not ids:
        return
    placeholders = ", ".join("?" for _ in ids)
    conn.execute(
        f"UPDATE clues SET used_at_head = ? WHERE id IN ({placeholders})",
        (head, *ids),
    )
    conn.commit()


def expire_stale(conn: sqlite3.Connection, repo: str, head: str) -> None:
    """Delete one-shot clues whose used_at_head is set and no longer matches `head`.

    A durable clue is never deleted here. A one-shot clue not yet used
    (used_at_head still NULL) or used at the current head is kept; only
    once HEAD has moved past the commit that used it is it lazily expired
    (ADR 0029 -- there is no git hook to catch this eagerly).
    """
    conn.execute(
        "DELETE FROM clues WHERE repo = ? AND durable = 0 "
        "AND used_at_head IS NOT NULL AND used_at_head != ?",
        (repo, head),
    )
    conn.commit()


def load_draft_clues(
    db_path: Path, staged_paths: Sequence[str], cwd: Path | None = None
) -> list[Clue]:
    """Return the clues `draft` should use for the repo at `cwd`, expiring stale ones first.

    No store file, or no git repository, simply means no clues, and
    nothing is created (ADR 0029). When there is a HEAD, one-shot clues
    already used at some other HEAD are deleted before selection.
    """
    if not db_path.is_file():
        return []
    try:
        repo = str(repo_toplevel(cwd))
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []
    head = current_head(cwd)
    with closing(open_store(db_path)) as conn:
        if head is not None:
            expire_stale(conn, repo, head)
        clues = select_clues(conn, repo, sorted(staged_paths))
    logger.info("Using %d clue(s) from the clue store", len(clues))
    return clues


def _one_shot_ids(clues: Sequence[Clue]) -> list[int]:
    """The ids of the non-durable clues among `clues`."""
    return [clue.id for clue in clues if not clue.durable]


def record_clues_used(db_path: Path, clues: Sequence[Clue], cwd: Path | None = None) -> None:
    """Stamp the one-shot clues just used with the current HEAD, so they can expire later.

    Does nothing (and creates nothing) when no one-shot clue was used, or
    when there is no HEAD yet to record.
    """
    ids = _one_shot_ids(clues)
    head = current_head(cwd)
    if not ids or head is None:
        return
    with closing(open_store(db_path)) as conn:
        mark_used(conn, ids, head)


def delete_used_clues(db_path: Path, clues: Sequence[Clue]) -> None:
    """Delete the one-shot clues among `clues` (called once a commit using them succeeded)."""
    ids = _one_shot_ids(clues)
    if not ids:
        return
    with closing(open_store(db_path)) as conn:
        remove_clues(conn, ids)
