# 12. Undo and restore append compensating ops

Date: 2026-12-08

## Status

Accepted

## Context

A bad write, a mistaken claim or a botched batch needs taking back in one command, in a run that folds everyone's log (ADR 10) and in one that only keeps my own (ADR 9). The log is append-only and shared, so taking a line back may not rewrite it. The run's fold could skip a taken-back line instead, but then every caller of the fold (refold, projection, `doctor --fold`) would have to derive the skip set from the undo lines, redo included, and a run that isn't log-synced has no run-wide fold to skip in.

## Decision

`podium undo` appends one `reverted` line holding compensating ops: for each line taken back, the inverse of its effect, the diff between the fold just before and just after it. In a log-synced run those folds run through the run's own fold, so its claim, absorbed-once and label rules hold in every state; elsewhere they fold my own log. Both sides are compared without the keys machines needn't agree on, so `updatedAt`, the machine's `sync` keys and `orchestrator.extension` are never set back. The `reverted` line names what it took back as `reverts: [{id, hlc}]`, and folds like any other line, so nothing else changes.

A line is named by `(id, hlc)`, shown as `<id>@<hlc>`: one person syncing from two machines can write one id twice. A bare id is accepted only while one line holds it.

A line by someone else is refused (`NOT YOURS`), and so is a path a later line changed (`CONFLICT`), unless `--force`; forced, the reverted event names the other authors and each is told in needsYou. Genesis, snapshot, pulled and joined lines are never taken back. A line counts as taken back while a `reverted` line that is itself not taken back lists it, so undoing an undo redoes.

## Consequences

- Undo works the same in every run, and the fold, sync and `doctor --fold` need no change.
- Taking back a milestone add deletes its uid item; the next fold's label rule gives its id to whoever holds it next.
- Every undo is itself a logged change that can be undone, and the full history stays readable.
- Restoring the run to an earlier point is the same inverse over every line after it, under the same refusals.
