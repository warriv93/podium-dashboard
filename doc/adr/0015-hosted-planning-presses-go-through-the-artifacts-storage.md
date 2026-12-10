# 15. Hosted planning presses go through the artifact's storage

Date: 2026-12-10

## Status

Accepted

## Context

The hosted Podium (ADR 7) is a read-only snapshot: it makes no server call, so someone looking at it on a phone or another laptop can see that a milestone should be put off, handed to a colleague or made a must have, but cannot say so. The published artifact has a small per-artifact database the page can write to and a publishing session can read with `ArtifactData`. It has no notion of who wrote a record.

## Decision

The artifact's database is the channel for planning presses: priority, status and owner changes to a milestone. The page writes one record per press to the `presses` collection; the publisher drains them into the run with `podium artifact presses <file>`, from the `ArtifactData list` output saved to a file, and writes each handled record back.

- The record is `{v: 1, kind, milestone, to, at}`: `kind` is `priority`, `status` or `owner`; `milestone` the ref the page shows; `to` a priority (`must`, `should`, `nice`), a state of `podium state` (`open`, `later`, `paused`, `closed`, `external`), or a person in the run's `people` (`""` for nobody); `at` is for display only, order comes from the database's `updatedAt`. Anything else in a record is ignored.
- A press is applied with the setter the local server uses for the same button (`set_priority`, `set_milestone_state`, `give_milestone`), so it is refused exactly where the localhost Podium refuses it, and its events carry `via: hosted`.
- No identity. Anyone the artifact is shared with can press, and the change is made in the publisher's name. That limits presses to planning: they never start, stop or approve a build, and never touch code. A wrong press costs a priority, status or owner change, which the feed shows with `via: hosted` and `podium undo` takes back.
- Every record is untrusted. It is checked against fixed lists and the run's own milestones and people before anything changes; a refused record changes nothing. Output lines and the written-back record carry only fields that passed a check, so a hostile record's extra fields leave the database too. A file over 1 MiB is refused whole, and a drain handles at most the 200 oldest unhandled records.
- Each press is handled once. The written-back record carries `handled: {state: applied|refused, why?, at, by}` and is skipped from then on; the ids this machine handled are kept in `podium/presses-taken.json`, machine-local, so a drain whose marks were never written back applies nothing twice.
- A drain sets `project.artifact.drainedAt`.

## Consequences

- People without a desk session change priority, status and owner from the hosted Podium, and see it after the next publish.
- The press record is a contract between the page and the publisher: a new press kind changes both and this ADR.
- Nothing applies a press until a publisher drains; the run never reads the database on its own.
