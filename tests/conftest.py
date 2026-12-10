"""Shared test fixtures."""

from pathlib import Path

import pytest

from git_suggest.config import Config


@pytest.fixture(autouse=True)
def isolated_clue_store(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """Point the CLI's config at a throwaway clue store so no test touches the real one.

    The bare command run inside this very repo would otherwise read and
    write the developer's real clues for git-suggest (ADR 0029). Tests that
    need a particular store override `git_suggest.cli.get_config` themselves.
    """
    store: Path = tmp_path_factory.mktemp("isolated-clues") / "clues.db"
    config = Config(clue_db_path=store)
    monkeypatch.setattr("git_suggest.cli.get_config", lambda: config)
