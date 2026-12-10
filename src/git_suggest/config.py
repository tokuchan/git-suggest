"""Frozen configuration model with defaults, merged with an optional TOML file.

Every tunable default in git-suggest lives on `Config` so it is always
overridable via `~/.config/git-suggest/config.toml` (ADR 0006, ADR 0008).
"""

from __future__ import annotations

import functools
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class Config(BaseModel):
    """Immutable, fully-defaulted git-suggest configuration."""

    model_config = ConfigDict(frozen=True)

    backend_order: tuple[str, ...] = ("claude", "copilot", "opencode")
    backend_commands: dict[str, str] = {
        "claude": "claude",
        "copilot": "copilot",
        "opencode": "opencode",
    }
    context_include_readme: bool = True
    context_include_file_listing: bool = True
    context_log_line_count: int = 20
    context_file_listing_max_chars: int = 20000  # 0 means unlimited
    scan_max_chars: int = 0  # 0 means unlimited (ADR 0004); >0 opts in to ADR 0030
    output_style: str = "auto"  # one of: auto, always, never
    subject_max_length: int = 72
    subject_preferred_length: int = 50
    subject_retry_attempts: int = 3
    body_wrap_width: int = 72
    changelog_entry_indent: int = 4
    changelog_grounding_enabled: bool = True
    clue_db_path: Path = Path.home() / ".local" / "share" / "git-suggest" / "clues.db"
    narrative_enabled: bool = True
    bump_commit_message_template: str = "chore(release): bump version to {version}"
    changelog_commit_message_template: str = "docs(changelog): log {description}"
    release_commit_message_template: str = "docs(changelog): release {version}"


def clue_store_path(config: Config) -> Path:
    """Return the clue store path as an absolute-ish Path, expanding `~`.

    A TOML override arrives as a plain string (merge_overrides doesn't
    validate), so coerce here rather than trusting the field's type.
    """
    return Path(config.clue_db_path).expanduser()


def default_config_path() -> Path:
    """Return the default config file path, ~/.config/git-suggest/config.toml."""
    return Path.home() / ".config" / "git-suggest" / "config.toml"


def read_overrides(path: Path) -> dict:
    """Read a TOML config file into a dict, or return {} if it doesn't exist."""
    if not path.is_file():
        return {}
    return tomllib.loads(path.read_text())


def merge_overrides(base: Config, overrides: dict) -> Config:
    """Return a new Config with override keys applied on top of base."""
    return base.model_copy(update=overrides)


def load_config(path: Path | None = None) -> Config:
    """Build the effective Config from defaults merged with an optional TOML file."""
    overrides = read_overrides(path or default_config_path())
    return merge_overrides(Config(), overrides)


@functools.cache
def get_config() -> Config:
    """Return the process-wide Config, loaded and merged from disk once."""
    return load_config()
