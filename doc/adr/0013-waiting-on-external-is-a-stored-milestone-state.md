# 13. Waiting on external is a stored milestone state

Date: 2026-12-10

## Status

Accepted

## Context

A milestone can stop on something outside the run: another team, a third party, or an answer the user has to fetch. The page had no way to say so. A stopped milestone stayed `working`, so it looked like it was building, or it was put off as `later`, which reads as a priority call rather than a stop. The derived "Waiting on you" badge covers a working milestone held up by an open PR or a `needsYou`, and is about people in the run, not outside it.

## Decision

- `external` is a stored milestone status, shown as "Waiting on external". It has an optional reason in `waitingOn`, shown beside the badge on the card and the side panel.
- It is set with `podium state <milestone> external [--reason TEXT]`, by the orchestrator when it stops on such a thing, and from the Status menu, through the same `POST /status/<milestone>?to=external` as Later and Dropped, with a `status` event.
- Unlike Later and Dropped, it may be set on a `working` milestone: the orchestrator stops and waits. Leaving draft, todo or working keeps that status in `resumeTo`, and Ready (open) restores it. `working` is restored only straight from external; reaching Later or Dropped from external and then reopening gives todo or draft, as before.
- Leaving external clears `waitingOn`. Landed and moved milestones refuse it, as they refuse every hand-set state.
- It is unfinished: it is not in the artifact's FINISHED set, the Filter shows it with the open milestones, and it is never building, so the radar and build views skip it.
- Its colour is amber, the ADR 0001 colour for waiting, with an amber card ring like a milestone waiting on another one, and it sorts with the milestones that need attention. It does not add an item to the attention list or the favicon count, since nobody in the run can act on it.
- The Status menu is not offered on a working milestone, so the page sets external only from the states that already show the menu; the CLI covers working.

## Consequences

- An older Podium renders an `external` milestone with its raw status word and no menu tick; nothing breaks.
- `podium set milestone:<m> status=external` writes the status without `resumeTo`, so reopening falls back to todo or draft. The orchestrator uses `podium state` instead.
