# Agent-supplied clues live in a SQLite store and feed `draft`'s context

An agent that has been working on a change knows *why* it was made, which a
diff cannot show, and a diff can be too large to send at all (the AMCC-12162
revert-formatting commit overran copilot's prompt budget). A **clue** is a
short piece of free text an agent (or a person) leaves for git-suggest to
include in `draft`'s prompt.

## Storage

- A single SQLite file, `~/.local/share/git-suggest/clues.db` (mutable state,
  so the XDG data dir rather than `~/.config`); the path is a `Config` field
  (ADR 0006) so tests and users can relocate it. Standard-library `sqlite3`
  only; no new dependency.
- One table, `clues`: `id`, `repo` (realpath of `git rev-parse
  --show-toplevel`, so each worktree is distinct), `path` (repo-relative
  prefix, NULL for a whole-repo clue), `body`, `source` (free-text author tag
  such as an agent name), `durable` (bool), `created_at`, `used_at_head`
  (HEAD sha recorded when a draft last used the clue, NULL until then).

## Scope and selection

A clue attaches to a repo, optionally narrowed to a path prefix. `draft`
selects every clue for the current repo whose `path` is NULL or is a prefix of
at least one staged file.

## Lifetimes

- **Durable** clues stay until removed (`clue rm`/`clue clear`).
- **One-shot** (default) clues expire after a commit uses them. git-suggest
  cannot see whether a printed suggestion was committed (the lazygit flow), so
  expiry is a lazy HEAD check: when `draft` uses a one-shot clue it records
  HEAD in `used_at_head`; on any later run, a one-shot clue whose
  `used_at_head` is no longer HEAD (HEAD has advanced, or moved to a different
  commit) is deleted before selection. `--commit`/`--edit` delete the clues
  they used immediately on success. No git hook is installed.

## Commands

A `clue` group: `clue add [--path P] [--durable] [--source S]` (text from
`-m`, `--file`, or stdin), `clue list`, `clue rm ID...`, `clue clear`. With no
subcommand it prints a short read-only help (nothing writes without an
explicit subcommand). `git-suggest` and `draft` need no new flags to use
clues; they find them by repo.

## Use in the prompt

Selected clues go in a distinct `Clues` section of `build_prompt`, labelled as
author-supplied intent. They may shape `description` and `change_statement`
wording and the choice of commit type. They are NOT ground truth for
attribution: ADR 0018 stands, so `affected_file` must still come from the
staged diff and ungrounded entries are still dropped. A clue is never a
reason to name a file the diff does not contain.
