# 8. Milestone ids are allocated, guarded and healed

Date: 2026-12-03

## Status

Accepted

## Context

A milestone's id is how every command, prompt, queued request and file in a run names it. Agents picked ids by reading `podium.json`, so two people adding a milestone offline could both pick `M4`. A write that adds a duplicate is refused and a sync merge holding one fails (ADR 6), but a run that already holds one resolved `M4` to whichever milestone came first, and nothing told the person which record a command changed or how to fix it.

## Decision

A milestone ref is `<id>` or `<id>@<epic>`, and every place that takes a milestone id takes a ref: CLI targets and arguments, `--milestone`, `active.milestone`, page routes and queued requests. A plain id is enough while one milestone holds it, so a normal run reads as before. While two hold it, a plain id is refused with one line naming each, `AMBIGUOUS M4: M4@us1 "<title>" (<owner>), M4@us2 "<title>" (<owner>); name one as milestone:M4@us2`, and nothing is written. Every lookup goes through `state.find_milestone`; the shortest ref naming a record is `state.ref_of`.

The tool allocates ids: `podium add <epic> '<json>'` pulls first when the run syncs, takes the next free id under the run's lock and prints it. No agent picks an id.

`podium renumber` gives a record a new id, rewriting every reference to it in `podium.json` and the `handoffs.json` keys, and moving the run-dir files named after it (`stories/<id>/`, `*-<id>.md`, `spec/<id>/`, ...; never `repos/` or `worktrees/`) with the paths that point at them. `podium rm` takes a record out, refusing while anything references it unless forced, and leaves its files. Both refuse a live milestone, one with a `repos/<id>/` checkout or a story progress file, and change nothing when refused.

A sync that finds an id both sides added since the common save heals it before merging: the remote keeps the id, the local record is renumbered to the next id free on both sides, and its owner gets a needsYou line. A live local record is not moved; the sync fails as before and names `podium renumber` as the way out. `podium doctor` reports what is broken and `--fix` heals only what needs no person.

## Consequences

- Prompts, events and requests in a run without duplicates look exactly as they did.
- An agent meeting `AMBIGUOUS` retries with the ref the line names instead of guessing.
- A renumber's file moves are not atomic with its save; a crash between them leaves files under the new id that `doctor` reports.
- Document text, branches, worktrees and event history keep the old id after a renumber.
