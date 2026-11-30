# 6. A sync merge never runs without a common save

Date: 2026-11-30

## Status

Accepted

## Context

A save or pull merges the two machines' `podium.json` three ways, against their common save. The record of that save was the sync ref in the bare cache under `~/.podium/sync`, keyed on the run dir's real path. When a run's folder moved, its cache key changed, the ref was gone, and the next pull merged against an empty base: the local `epics` list won whole, so milestones another person had added were dropped and older milestones, stories, decisions and owners came back.

Separately, a milestone appended with an id the run already held went in unchecked, and a later merge paired list items by id and kept only one of the two.

## Decision

The run dir records the commit its last save or pull left the ref at, in `podium/synced.json` as `{ref, sha}` beside the sync lists. A cache that lacks the ref puts it back at that commit once a fetch brings it.

When there is still no common save, nothing of this machine's wins: each synced file both sides hold with other content is taken from the remote, this machine's copy is written beside it as `<file>.remote`, and a needsYou names each one. `events.jsonl` and progress files take the union of their lines. The result is committed on top of the remote's commit alone.

A merge whose `podium.json` lacks a milestone the remote has, that this machine still has or the remote added, fails the save or pull before anything is written or pushed. A list holding one id twice is not merged by id: the merge raises and the save or pull fails.

A `set` or `batch` that leaves a milestone id held more often than before, and more than once, is refused with nothing written; `podium next-id` names a free one. `podium status` and the watcher print `DUPLICATE <id> in <epic>, <epic>` for each id two milestones hold.

## Consequences

- Moving, renaming or symlinking a run dir, or deleting the cache, keeps the merge three-way as long as the last synced commit reached the remote.
- A machine that joins a shared run with state of its own, or loses both cache and record, keeps the shared state and has to fold its own changes back in from the `.remote` copy by hand.
- A run that already holds a duplicate milestone id can be written to and fixed, but a concurrent write or a sync merge touching that list fails until the duplicate is gone.
