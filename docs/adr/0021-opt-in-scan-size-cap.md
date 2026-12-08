# `scan` may degrade oversized diffs, but only when configured

> Partially supersedes ADR 0004: its "never truncates text diff hunks" rule
> now holds only while `scan_max_chars` is 0, which is the default.

ADR 0004 traded report size for correctness and fixed no limit. A large
changeset (a mechanical reformat, a vendored update) can then overrun the AI
backend's prompt budget, and with ADR 0020 clues an agent can supply the
meaning that the diff would otherwise carry.

New `Config` field `scan_max_chars` (default 0, meaning unlimited, so ADR
0004's behaviour is unchanged unless the user opts in). When it is greater
than 0 and the full report would exceed it, `scan` keeps full hunks for files
in order until the budget is spent and renders every remaining text file as
`## <path> (diff omitted: N lines changed)` using `git diff --cached
--numstat` counts. The `## <path>` header is always kept, so ADR 0018's
grounding filter still recognises the file. Binary handling (ADR 0004) is
unchanged. `scan` logs a warning naming the files it degraded.

Related: `context_file_listing_max_chars` (default 20000) caps the tracked-file
listing in `draft`'s context, which ADR 0006 already makes configurable.
