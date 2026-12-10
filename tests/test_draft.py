"""Tests for the draft subcommand's context gathering, prompting, and parsing."""

import json
import subprocess
from pathlib import Path

import pytest

from git_suggest.clues import Clue
from git_suggest.config import Config
from git_suggest.draft import (
    build_length_retry_prompt,
    build_prompt,
    cap_listing,
    drop_ungrounded_changelog_entries,
    enforce_subject_length,
    extract_json_object,
    find_readme,
    gather_context,
    parse_draft_response,
    parse_length_retry_response,
    parse_subject_budget,
    run_draft,
    staged_files_in_report,
)
from git_suggest.model import (
    ChangelogEntry,
    ChangelogSections,
    CommitType,
    DraftDocument,
    sections_of,
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repo with a README and one commit."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "README.md").write_text("# Example project\n")
    (tmp_path / "existing.txt").write_text("line one\n")
    _git(tmp_path, "add", "README.md", "existing.txt")
    _git(tmp_path, "commit", "-q", "-m", "initial commit")
    return tmp_path


def test_find_readme_reads_first_match(repo: Path) -> None:
    """find_readme returns the content of a top-level README file."""
    assert find_readme(cwd=repo) == "# Example project\n"


def test_find_readme_returns_empty_when_absent(tmp_path: Path) -> None:
    """find_readme returns "" when no README exists."""
    assert find_readme(cwd=tmp_path) == ""


def test_gather_context_includes_configured_sections(repo: Path) -> None:
    """gather_context includes file listing, README, and recent log per config."""
    context = gather_context(Config(), cwd=repo)
    assert "# Tracked files" in context
    assert "existing.txt" in context
    assert "# README" in context
    assert "# Recent commits" in context
    assert "initial commit" in context


def test_gather_context_omits_disabled_sections(repo: Path) -> None:
    """gather_context skips a section when its config flag is off."""
    config = Config(context_include_readme=False, context_include_file_listing=False)
    context = gather_context(config, cwd=repo)
    assert "# README" not in context
    assert "# Tracked files" not in context
    assert "# Recent commits" in context


def test_gather_context_caps_file_listing(repo: Path) -> None:
    """gather_context truncates an oversized file listing and says how much was omitted."""
    for i in range(50):
        (repo / f"extra_{i:02d}.txt").write_text("x\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "more files")
    context = gather_context(Config(context_file_listing_max_chars=60), cwd=repo)
    listing = context.split("# README")[0]
    assert len(listing) < 400
    assert "listing truncated" in listing
    assert "files omitted" in listing


def test_gather_context_keeps_small_file_listing_whole(repo: Path) -> None:
    """gather_context leaves a file listing under the cap untouched."""
    context = gather_context(Config(), cwd=repo)
    assert "truncated" not in context


def test_cap_text_never_cuts_mid_line() -> None:
    """cap_listing keeps whole lines only, within the character budget."""
    text = "aaaa\nbbbb\ncccc\ndddd\n"
    kept, omitted = cap_listing(text, 10)
    assert kept == "aaaa\nbbbb\n"
    assert omitted == 2


def test_build_prompt_includes_schema_context_and_scan_report() -> None:
    """build_prompt embeds the JSON schema, context, and scan report."""
    prompt = build_prompt(scan_report="## file.py\n+added", context="# Tracked files\nfile.py")
    assert '"DraftDocument"' in prompt or "properties" in prompt
    assert "## file.py" in prompt
    assert "# Tracked files" in prompt


def test_extract_json_object_strips_surrounding_commentary() -> None:
    """extract_json_object pulls out the JSON object even with text around it."""
    raw = 'Sure, here you go:\n{"type": "fix"}\nHope that helps!'
    assert extract_json_object(raw) == '{"type": "fix"}'


def test_extract_json_object_raises_when_no_object_present() -> None:
    """extract_json_object raises ValueError when no braces are found."""
    with pytest.raises(ValueError, match="No JSON object"):
        extract_json_object("no json here")


def _draft_json() -> str:
    return json.dumps(
        {
            "type": "fix",
            "scope": None,
            "description": "correct off-by-one error",
            "changelog": {
                "fixed": [
                    {
                        "affected_file": "src/app.py",
                        "project_context": "loop bounds",
                        "change_statement": "Fix off-by-one error in loop.",
                    }
                ]
            },
        }
    )


def test_parse_draft_response_validates_into_draft_document() -> None:
    """parse_draft_response turns raw AI text into a validated DraftDocument."""
    doc = parse_draft_response(f"```json\n{_draft_json()}\n```")
    assert doc.type == CommitType.FIX
    assert doc.changelog.fixed[0].affected_file == "src/app.py"


def test_run_draft_composes_context_prompt_and_runner(repo: Path) -> None:
    """run_draft calls the runner with a built prompt and parses its response."""
    captured_prompts = []

    def fake_runner(prompt: str) -> str:
        captured_prompts.append(prompt)
        return _draft_json()

    doc = run_draft("## src/app.py\n+line two", fake_runner, Config(), cwd=repo)
    assert isinstance(doc, DraftDocument)
    assert doc.type == CommitType.FIX
    assert "## src/app.py" in captured_prompts[0]


def test_parse_subject_budget_reads_embedded_line() -> None:
    """parse_subject_budget extracts max/preferred from scan's leading budget line."""
    scan_report = "# subject-budget: max=60 preferred=38\n\n## file.py\n+x"
    assert parse_subject_budget(scan_report, Config()) == (60, 38)


def test_parse_subject_budget_falls_back_to_config_defaults() -> None:
    """Without a budget line, parse_subject_budget falls back to config defaults."""
    assert parse_subject_budget("## file.py\n+x", Config()) == (72, 50)


def test_build_prompt_includes_budget_instructions() -> None:
    """build_prompt tells the AI the max/preferred subject-length budget."""
    prompt = build_prompt("## file.py\n+x", "context", max_len=60, preferred_len=38)
    assert "60 characters" in prompt
    assert "38 characters" in prompt


def test_build_prompt_includes_file_grounding_instructions() -> None:
    """build_prompt tells the AI to ground affected_file in the diff, not context."""
    prompt = build_prompt("## file.py\n+x", "# Tracked files\nfile.py")
    assert "never" in prompt
    assert "Project context" in prompt
    assert "background only" in prompt


def test_build_prompt_includes_narrative_instructions_by_default() -> None:
    """build_prompt asks for a first-person 'In this commit' narrative by default."""
    prompt = build_prompt("## file.py\n+x", "context")
    assert "In this commit" in prompt
    assert "first-person" in prompt


def test_build_prompt_omits_narrative_instructions_when_disabled() -> None:
    """narrative_enabled=False (ADR 0020) drops the narrative instruction entirely."""
    prompt = build_prompt("## file.py\n+x", "context", narrative_enabled=False)
    assert "In this commit" not in prompt


def test_run_draft_passes_config_narrative_enabled_to_prompt(repo: Path) -> None:
    """run_draft threads config.narrative_enabled into the built prompt."""
    captured_prompts = []

    def fake_runner(prompt: str) -> str:
        captured_prompts.append(prompt)
        return _draft_json()

    config = Config(narrative_enabled=False)
    run_draft("## src/app.py\n+line two", fake_runner, config, cwd=repo)
    assert "In this commit" not in captured_prompts[0]


def test_build_length_retry_prompt_reports_actual_and_target_lengths() -> None:
    """The retry prompt states the current header, its length, and both budgets."""
    doc = DraftDocument(type=CommitType.FEAT, scope="cli", description="a very long description")
    prompt = build_length_retry_prompt(doc, max_len=20, preferred_len=10)
    assert "feat(cli): a very long description" in prompt
    assert "20-character" in prompt
    assert '"description"' in prompt


def test_parse_length_retry_response_extracts_description() -> None:
    """parse_length_retry_response pulls the description field out of the reply."""
    assert parse_length_retry_response('{"description": "shorter"}') == "shorter"


def test_staged_files_in_report_parses_text_and_binary_headers() -> None:
    """staged_files_in_report extracts paths from both text and binary entry headers."""
    scan_report = (
        "# subject-budget: max=72 preferred=50\n\n"
        "## src/app.py\n\n+added line\n\n"
        "## assets/logo.png (binary file, content omitted)"
    )
    assert staged_files_in_report(scan_report) == {"src/app.py", "assets/logo.png"}


def test_staged_files_in_report_empty_when_no_headers() -> None:
    """staged_files_in_report returns an empty set for a report with no entries."""
    assert staged_files_in_report("# subject-budget: max=72 preferred=50") == set()


def _entry(affected_file: str) -> ChangelogEntry:
    return ChangelogEntry(
        affected_file=affected_file, project_context="x", change_statement="Did a thing."
    )


def test_drop_ungrounded_changelog_entries_keeps_grounded_entries() -> None:
    """An entry whose affected_file was actually staged is kept unchanged."""
    doc = DraftDocument(
        type=CommitType.FIX,
        description="fix bug",
        changelog=ChangelogSections(fixed=[_entry("src/app.py")]),
    )
    result = drop_ungrounded_changelog_entries(doc, staged_files={"src/app.py"})
    assert result is doc


def test_drop_ungrounded_changelog_entries_drops_hallucinated_file(caplog) -> None:
    """An entry referencing a file outside the staged set is dropped and logged."""
    doc = DraftDocument(
        type=CommitType.FIX,
        description="fix bug",
        changelog=ChangelogSections(
            fixed=[_entry("src/app.py"), _entry("src/config.py")],
        ),
    )
    with caplog.at_level("WARNING"):
        result = drop_ungrounded_changelog_entries(doc, staged_files={"src/app.py"})
    assert [entry.affected_file for entry in result.changelog.fixed] == ["src/app.py"]
    assert "src/config.py" in caplog.text


def test_run_draft_drops_ungrounded_changelog_entries_by_default(repo: Path) -> None:
    """run_draft drops a changelog entry for a file that wasn't in the scan report."""

    def fake_runner(prompt: str) -> str:
        return _draft_json()  # references "src/app.py"

    doc = run_draft("## some/other/file.py\n+x", fake_runner, Config(), cwd=repo)
    assert doc.changelog.fixed == []


def test_run_draft_keeps_ungrounded_entries_when_grounding_disabled(repo: Path) -> None:
    """With changelog_grounding_enabled=False, run_draft skips the ground-truth filter."""

    def fake_runner(prompt: str) -> str:
        return _draft_json()  # references "src/app.py"

    config = Config(changelog_grounding_enabled=False)
    doc = run_draft("## some/other/file.py\n+x", fake_runner, config, cwd=repo)
    assert len(doc.changelog.fixed) == 1
    assert doc.changelog.fixed[0].affected_file == "src/app.py"


def test_enforce_subject_length_returns_doc_unchanged_when_already_within_budget() -> None:
    """No retry happens if the initial subject already fits."""
    doc = DraftDocument(type=CommitType.FIX, description="fix bug")

    def fail_runner(prompt: str) -> str:
        raise AssertionError("runner should not be called when already within budget")

    result = enforce_subject_length(doc, fail_runner, max_len=72, preferred_len=50, attempts=3)
    assert result is doc


def test_enforce_subject_length_retries_until_it_fits() -> None:
    """A too-long description is retried until a shorter one fits."""
    doc = DraftDocument(type=CommitType.FEAT, description="x" * 60)
    responses = iter(
        ['{"description": "still too long xxxxxxxxxxxxxxxxxxxx"}', '{"description": "short"}']
    )

    def runner(prompt: str) -> str:
        return next(responses)

    result = enforce_subject_length(doc, runner, max_len=20, preferred_len=10, attempts=3)
    assert result.description == "short"


def test_enforce_subject_length_falls_back_to_shortest_after_exhausting_attempts() -> None:
    """After exhausting attempts, the shortest attempt is used and a warning logged."""
    doc = DraftDocument(type=CommitType.FEAT, description="x" * 60)
    responses = iter(
        [
            '{"description": "aaaaaaaaaaaaaaaaaaaa"}',
            '{"description": "bbbbbbbbbb"}',
            '{"description": "ccccccccccccccccccccccccccc"}',
        ]
    )

    def runner(prompt: str) -> str:
        return next(responses)

    result = enforce_subject_length(doc, runner, max_len=5, preferred_len=1, attempts=3)
    assert result.description == "bbbbbbbbbb"


def _draft_json_for_file(affected_file: str) -> str:
    """A draft response whose single changelog entry names `affected_file`."""
    return _draft_json().replace("src/app.py", affected_file)


def _clue(body: str, path: str | None = None, clue_id: int = 1) -> Clue:
    """A Clue row for prompt tests; only body and path matter there."""
    return Clue(
        id=clue_id,
        repo="/repo",
        path=path,
        body=body,
        source=None,
        durable=False,
        created_at="2026-12-10T00:00:00+00:00",
        used_at_head=None,
    )


def _clues_section(prompt: str) -> str:
    """The text of the prompt's Clues section (between its header and the next one)."""
    return prompt.split("# Clues")[1].split("Project context:")[0]


def test_build_prompt_without_clues_has_no_clues_section() -> None:
    """With no clues the prompt carries no Clues section at all."""
    assert "Clues" not in build_prompt("## a.py\n+x", "ctx")


def test_build_prompt_includes_clue_text_in_a_clues_section() -> None:
    """A clue's text appears in a distinct Clues section of the prompt."""
    prompt = build_prompt("## a.py\n+x", "ctx", clues=[_clue("Formatting revert only.")])
    assert "Formatting revert only." in _clues_section(prompt)


def test_clues_section_says_clues_are_intent_not_a_source_for_affected_file() -> None:
    """The Clues section labels clues as author-supplied intent and bars them as a file source."""
    prompt = build_prompt("## a.py\n+x", "ctx", clues=[_clue("Why I did it.")])
    section = _clues_section(prompt).lower()
    assert "author-supplied" in section
    assert "affected_file" in section
    assert "never" in section


def test_clues_section_says_clues_may_inform_wording_and_type() -> None:
    """The section says what clues may influence: description, change_statement wording, type."""
    section = _clues_section(build_prompt("## a.py\n+x", "ctx", clues=[_clue("x")]))
    for allowed in ("description", "change_statement", "type"):
        assert allowed in section


def test_clues_section_shows_a_path_scope_and_indents_multiline_bodies() -> None:
    """A scoped clue shows its path; continuation lines of a multi-line body stay in the bullet."""
    clue = _clue("First line.\nSecond line.", path="src/a")
    section = _clues_section(build_prompt("## a.py\n+x", "ctx", clues=[clue]))
    assert "- First line. (about src/a)" in section
    assert "\n  Second line." in section
    assert "\nSecond line." not in section


def test_clues_come_before_project_context_and_staged_changes() -> None:
    """The Clues section sits ahead of the background context and the diff."""
    prompt = build_prompt("## a.py\n+x", "ctx", clues=[_clue("x")])
    assert (
        prompt.index("# Clues") < prompt.index("Project context:") < prompt.index("Staged changes:")
    )


def test_run_draft_puts_given_clues_in_the_prompt(repo: Path) -> None:
    """Clues handed to run_draft reach the backend's prompt."""
    captured_prompts = []

    def fake_runner(prompt: str) -> str:
        captured_prompts.append(prompt)
        return _draft_json()

    run_draft(
        "## src/app.py\n+x",
        fake_runner,
        Config(),
        cwd=repo,
        clues=[_clue("Fixes the retry loop.")],
    )
    assert "Fixes the retry loop." in _clues_section(captured_prompts[0])


def test_a_clue_naming_an_unstaged_file_never_yields_a_changelog_entry_for_it(
    repo: Path,
) -> None:
    """ADR 0018 still holds: even a clue-inspired entry for an unstaged file is dropped."""
    clue = _clue("Also touched secret.py, which fixes the real bug.")

    def fake_runner(prompt: str) -> str:
        assert "secret.py" in prompt  # the clue really did reach the model
        return _draft_json_for_file("secret.py")

    doc = run_draft("## src/app.py\n+x", fake_runner, Config(), cwd=repo, clues=[clue])
    assert doc.changelog.fixed == []
    assert all(
        entry.affected_file != "secret.py"
        for _, entries in sections_of(doc.changelog)
        for entry in entries
    )


def test_staged_files_in_report_recognises_a_diff_omitted_stub_by_its_bare_path() -> None:
    """ADR 0018 x ADR 0030: a degraded file must still ground its changelog entries."""
    report = (
        "# subject-budget: max=72 preferred=50\n\n"
        "## src/kept.py\n\ndiff --git a/src/kept.py b/src/kept.py\n+x\n\n"
        "## src/big file.py (diff omitted: 1500 lines changed)\n\n"
        "## logo.png (binary file, content omitted)"
    )
    assert staged_files_in_report(report) == {"src/kept.py", "src/big file.py", "logo.png"}


def test_a_degraded_file_still_keeps_its_grounded_changelog_entry() -> None:
    """End to end: an entry for a diff-omitted file survives the grounding filter."""
    report = "## src/app.py (diff omitted: 900 lines changed)"
    doc = DraftDocument.model_validate_json(_draft_json())  # entry for src/app.py
    kept = drop_ungrounded_changelog_entries(doc, staged_files_in_report(report))
    assert [entry.affected_file for entry in kept.changelog.fixed] == ["src/app.py"]
