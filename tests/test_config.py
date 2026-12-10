"""Tests for config loading and override merging."""

from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from git_suggest.config import (
    Config,
    clue_store_path,
    load_config,
    merge_overrides,
    read_overrides,
)


def test_read_overrides_missing_file_returns_empty(tmp_path: Path) -> None:
    """A missing config file yields no overrides."""
    assert read_overrides(tmp_path / "absent.toml") == {}


def test_read_overrides_parses_toml(tmp_path: Path) -> None:
    """An existing config file is parsed into a dict of overrides."""
    path = tmp_path / "config.toml"
    path.write_text('context_log_line_count = 5\noutput_style = "always"\n')
    assert read_overrides(path) == {"context_log_line_count": 5, "output_style": "always"}


def test_load_config_applies_file_overrides(tmp_path: Path) -> None:
    """load_config merges TOML overrides on top of the built-in defaults."""
    path = tmp_path / "config.toml"
    path.write_text("context_include_readme = false\n")
    config = load_config(path)
    assert config.context_include_readme is False
    assert config.backend_order == ("claude", "copilot", "opencode")  # untouched default


def test_load_config_with_no_file_returns_defaults(tmp_path: Path) -> None:
    """load_config falls back to defaults when the config file doesn't exist."""
    config = load_config(tmp_path / "absent.toml")
    assert config == Config()


def test_default_subject_and_body_length_fields() -> None:
    """Subject/body length knobs default per ADR 0016 and are overridable."""
    config = Config()
    assert config.subject_max_length == 72
    assert config.subject_preferred_length == 50
    assert config.subject_retry_attempts == 3
    assert config.body_wrap_width == 72
    assert config.changelog_entry_indent == 4


def test_default_changelog_grounding_enabled() -> None:
    """The hallucinated-file changelog filter defaults on, per ADR 0018."""
    assert Config().changelog_grounding_enabled is True


def test_default_clue_db_path_is_under_xdg_data_home() -> None:
    """The clue store defaults to ~/.local/share/git-suggest/clues.db, per ADR 0029."""
    expected = Path.home() / ".local" / "share" / "git-suggest" / "clues.db"
    assert Config().clue_db_path == expected


def test_default_narrative_enabled() -> None:
    """draft's narrative instruction defaults on, per ADR 0020."""
    assert Config().narrative_enabled is True


def test_default_bump_commit_message_template() -> None:
    """bump's commit message template defaults per ADR 0021."""
    assert Config().bump_commit_message_template == "chore(release): bump version to {version}"


# Only fields with simple, independently-generatable values are exercised here;
# backend_commands is a dict and covered separately if needed.
_OVERRIDABLE_FIELDS = st.fixed_dictionaries(
    {},
    optional={
        "context_include_readme": st.booleans(),
        "context_include_file_listing": st.booleans(),
        "context_log_line_count": st.integers(min_value=0, max_value=1000),
        "output_style": st.sampled_from(["auto", "always", "never"]),
    },
)


@given(overrides=_OVERRIDABLE_FIELDS)
def test_merge_overrides_property_every_override_wins(overrides: dict) -> None:
    """Every key present in overrides is reflected verbatim on the merged Config."""
    merged = merge_overrides(Config(), overrides)
    for key, value in overrides.items():
        assert getattr(merged, key) == value


def test_clue_store_path_expands_a_toml_override(tmp_path: Path) -> None:
    """A TOML clue_db_path string (possibly with ~) resolves to a usable absolute Path."""
    path = tmp_path / "config.toml"
    path.write_text('clue_db_path = "~/somewhere/clues.db"\n')
    config = load_config(path)
    assert clue_store_path(config) == Path.home() / "somewhere" / "clues.db"


def test_clue_store_path_of_the_default_is_the_default_path() -> None:
    """With no override, clue_store_path is just the default location."""
    assert clue_store_path(Config()) == Config().clue_db_path


def test_default_scan_max_chars_is_unlimited() -> None:
    """scan_max_chars defaults to 0 (unlimited), so ADR 0004's behaviour holds unless opted in."""
    assert Config().scan_max_chars == 0
