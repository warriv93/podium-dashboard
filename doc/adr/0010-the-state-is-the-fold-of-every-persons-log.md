# 10. The state is the fold of every person's log

Date: 2026-12-08

## Status

Accepted

## Context

Sync merged `podium.json` three ways against the common save. Two people who added a milestone with the same id offline, or claimed the same milestone, met a conflict the merge had to heal after the fact: a renumber commit, a `FAILED` sync, an owner overwritten. Every write already lands in a per-person op log (ADR 9), one writer per file, so git never has to merge a shared file if the logs are what travel.

## Decision

Once a run holds `podium/log/genesis.json` it is log-synced: sync carries every person's log and the genesis, and each machine rebuilds `podium.json` by folding the genesis plus every person's lines in one order, `(hlc, by, seq)`. `hlc` is a clock each machine keeps above every line it holds, so a line written after reading another sorts after it. Milestones carry a `uid` for life and log lines address them by it, so a relabel never redirects an op.

The fold owns the rules a merge used to apply after the fact: which of two milestones holding one id keeps it, and which of two claims wins, are decided in the fold, the same way on every machine. A machine whose milestone was relabelled renumbers its own files and is told; a machine whose claim lost is told once.

The ref keeps a `podium.json`, the fold of the logs it carries, so an older client still reads and merges it; what such a client writes there comes back as one `absorbed` line. How a run that synced before becomes log-synced is ADR 11.

## Consequences

- `podium.json` on a log-synced machine is derived: a hand edit is drift until a `healed` line accepts it.
- Two machines folding the same lines reach equal states, `updatedAt`, the machine's own `sync` keys and `orchestrator.extension` aside.
- Every log grows without compaction and travels whole; folding cost grows with the run.
- The fold can stop at a line or leave lines out, which is what undoing a change needs.
