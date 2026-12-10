> Partially superseded by ADR 0030: truncation is now available but opt-in
> (`scan_max_chars`, default 0 = unlimited), so this ADR still describes the default.

# scan includes full diffs for source files, filenames only for binary files

`scan` never truncates text/source diff hunks, even for large changesets,
because the AI agent in `draft` needs full context to write an accurate
change statement per file. Binary files are listed by filename only (no
attempt to represent binary content). This trades report size for
correctness; there is no line-count truncation threshold.
