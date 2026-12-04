# 9. Every podium write lands in a per-person op log

Date: 2026-12-04

## Status

Accepted

## Context

`podium.json` holds a run's state as it is now, and `events.jsonl` holds what people chose to announce. Neither says how the state got where it is: a hand edit, a lost write or a bad merge leaves no trace, nothing can be replayed or undone, and sync can only merge whole files.

## Decision

Each write of `podium.json` also appends one line to `podium/log/<person>.jsonl`, beside it, under the run's lock the write already holds and right after it. `Podium.save()` is the one place that writes it, so every verb, the page and every extension land in it without changes. The line holds the ops that take the file from what was on disk when the write began to what was written, so a concurrent command's write is in its own line, never in this one's. `podium.json`'s bytes, `events.jsonl` and sync stay as they were.

An op is `{path, op: "=" | "del", value?}`. A path step is an object key, or `{"id": <id>}` for an item of a list of objects with unique ids, so a change to one story is one small op that names it rather than its position. A list whose ids changed order, gained an item before its end, or has no unique ids is set whole, which keeps order exact at the cost of a bigger line. `fold` rebuilds the state from a log; `patch(a, diff(a, b)) == b` is the property every change keeps.

Each line carries `v: 1`, an `id` of `<person>:<seq>` and a `type`: `set` by default, or the domain change a verb names with `p.change` (`claimed`, `moved`, `renumbered`, `pr`, ...), `batch` when it names several. A reader skips a `v` or type it doesn't know, so a later version can add both.

The logs stay on each machine for now. A sync pull or a save's merge writes `podium.json` like any other write and is logged as one `pulled` line holding the remote's ops, until the logs themselves sync.

`podium doctor --fold` checks the fold against the file and only runs when asked, since a long log takes time to fold; `--fix` heals drift with one `snapshot` line.

## Consequences

- A log that can't be written never blocks a save: the save prints `LOG SKIPPED <why>` and the fold check reports the drift later.
- A crash mid-append leaves a torn last line; readers skip it and the next `seq` follows the last whole line.
- A hand edit of `podium.json` is visible as `FOLD-DRIFT` until a snapshot accepts it.
- Every person's log grows by one line per write and is never compacted yet.
