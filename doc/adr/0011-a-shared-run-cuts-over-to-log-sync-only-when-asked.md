# 11. A shared run cuts over to log sync only when asked

Date: 2026-12-08

## Status

Accepted

## Context

A run that synced `podium.json` before log sync (ADR 10) has to become log-synced once, from the state its machines agree on. Cutting over on the first sync by any newer client turned every save of every existing run into a migration of shared data, without anyone choosing it, and left no way to keep a run on the old path while colleagues still update.

## Decision

An existing run cuts over only through `podium sync cutover`: after the usual merge with the remote, it writes `genesis.json` from the merged state with uids (its id the state's hash), starts the caller's log with a `joined` line and pushes both. A run `podium init` creates starts log-synced, unless the first remote run it syncs with is a legacy one; then it drops its genesis and follows that run.

Any machine whose pull or save meets a remote holding a genesis follows it: it merges as before, then joins with one `joined` line holding exactly its unsaved changes. Two people cutting over at once race on the push; the one rejected takes the ref's genesis and joins again, so nothing from either is lost.

A run without a genesis syncs exactly as before.

## Consequences

- Someone has to run the cutover; until then a run keeps the three-way merge and its renumber heal.
- A new dict key in the state is logged key by key, and setting a value under a missing key makes it, so two people adding their own `people.<name>` at once both keep theirs.
