# git-suggest

Generate a suggested git commit message from your **staged** changes:
a conventional-commit header plus a Keep a Changelog-style body,
drafted by shelling out to an AI CLI you already have installed.

## How it works

1. **scan** — turns `git diff --cached` into a concise report (full diffs
   for text files, filenames only for binary files).
2. **draft** — sends the scan report plus repo context (tracked files,
   README, recent commit log) to an AI backend, and validates its
   response into a rigid JSON "draft document" (subject type/scope/
   description, plus Keep a Changelog entries per category).
3. **render** — turns a draft document into the final commit message
   (or, with `--changelog-only`, just the changelog body fragment).

Each subcommand reads stdin/writes stdout by default (`--input`/`-o`/
`--output-path` override this; `-` means stdin/stdout explicitly), so they
compose:

```sh
git-suggest scan | git-suggest draft | git-suggest render
```

Running `git-suggest` with no subcommand does exactly that chain for you.

## Install

```sh
uv tool install git+https://github.com/tokuchan/git-suggest
```

## Usage

```sh
git add -p                 # stage what you want to commit
git-suggest                # print a suggested commit message to stdout
git-suggest --edit          # ...then open it in `git commit -e -F -`
git-suggest --commit        # ...or commit it non-interactively
git-suggest -o out.txt      # ...or write it to a file (-a to append)
git-suggest -R LAZYGIT_PENDING_COMMIT  # ...or write it inside .git/
git-suggest -r AMCC-12202   # ...prefixed with "AMCC-12202: "
git-suggest -b              # ...prefixed with the current branch name
```

Because the default (no flags) prints plain text to stdout, `git-suggest`
also works as a custom command inside [lazygit](https://github.com/jesseduffield/lazygit)
to populate a commit message suggestion.

## Reference prefixes

`-r/--reference REF` prefixes the rendered subject with `"REF: "`, ahead of
the conventional-commit `type(scope): ` segment — handy for ticket IDs.
`-b/--branch-reference` does the same using the current branch name
verbatim. The two are mutually exclusive. Both are also accepted by `scan`
and `render` (`scan` uses them only to size the subject-length budget it
hands to `draft`; `render` is where the literal prefix text is applied).

## Repo-relative output

`-R/--output-repo-path PATH` (accepted anywhere `-o/--output-path` is)
writes output to `PATH` resolved inside the current repo's git directory
— `.git/`, or `.git/modules/<submodule>/`, or `.git/worktrees/<name>/`,
whichever applies — rather than a literal `.git/` under the working
directory, so it still works correctly from inside a submodule or a
linked worktree. This is how tools like lazygit expect their own
temporary files (e.g. `LAZYGIT_PENDING_COMMIT`) to be found:

```sh
git-suggest -R LAZYGIT_PENDING_COMMIT
```

`PATH` must be relative and can't `..` its way out of that directory;
`-o/--output-path` and `-R/--output-repo-path` are mutually exclusive.

## Clues

A **clue** is a short note an agent (or you) leaves for the *next* commit
message, saying *why* a change was made, which a diff can't show. `draft`
will fold clues into its prompt as author-supplied intent (ADR 0020).

```sh
git-suggest clue add -m "Reverts formatting only; no logic change."
git-suggest clue add --path src/a --durable --source my-agent -m "..."
echo "long note" | git-suggest clue add     # text from stdin, or --file F
git-suggest clue list                       # this repo's clues
git-suggest clue rm 3 4                     # by id
git-suggest clue clear                      # everything for this repo
```

- **One-shot** (default): meant for one commit. Once a draft has used it, it
  expires after HEAD moves on. **Durable** (`--durable`): stays until removed.
- **Scope**: the repo you run it in (each linked worktree is its own scope),
  optionally narrowed with `--path` to a repo-relative path prefix, matched
  by path segment (`src/a` covers `src/a/x.py`, not `src/ab/x.py`).
- Clues shape wording and commit type only; they are never a source for
  which files a changelog entry names (ADR 0018).
- Running `git-suggest clue` alone prints a short help and changes nothing.

The store is `~/.local/share/git-suggest/clues.db`, relocatable with the
`clue_db_path` setting.

## Subject and body length

The rendered subject line (reference prefix + `type(scope): description`)
targets 72 characters as a hard cap, and 50 as a preferred cap, matching
conventional git commit-message style. `draft` asks the AI backend for
this directly and retries with a shorter `description` (up to 3 times) if
the response comes back too long, falling back to the shortest attempt
with a logged warning rather than failing outright. Changelog body bullets
wrap at 72 columns with a hanging indent under the bullet's text.

## Output and logging

Progress (entering/leaving scan/draft/render, git calls, the AI round trip)
is reported via Python logging, always written to stderr so stdout stays
pipe-clean. By default, on a real terminal, this drives a spinner's text
instead of printing log lines; add `--log` to force log lines instead, which
also happens automatically when stdout isn't a terminal or when `-v`/`-q`
moves verbosity away from the default `INFO` level.

- `-v` / `-q` (repeatable, e.g. `-vv`, and `-vq` cancels): raise/lower the
  log level (`INFO` by default, up to `DEBUG`, down to `CRITICAL`).
- `--log`: print log lines instead of a spinner, even on a TTY at the
  default level.

## AI backend

`draft` shells out to the first of these found on `PATH`, in order:
`claude` (claude-code), `copilot` (GitHub Copilot CLI), `opencode`.

## Configuration

All defaults are overridable via `~/.config/git-suggest/config.toml`,
including backend priority order, per-backend command overrides, and how
much repo context `draft` gathers:

```toml
backend_order = ["copilot", "claude", "opencode"]
context_log_line_count = 50
context_include_readme = true
output_style = "auto"  # auto | always | never
subject_max_length = 72
subject_preferred_length = 50
subject_retry_attempts = 3
body_wrap_width = 72
clue_db_path = "~/.local/share/git-suggest/clues.db"
```

## Development

```sh
uv sync --group dev
uv run pytest
uv run ruff check .
uv run ruff format .
```

Architecture decisions are recorded in `docs/adr/`; the project glossary is
in `CONTEXT.md`. All changes must comport with every ADR as written.
