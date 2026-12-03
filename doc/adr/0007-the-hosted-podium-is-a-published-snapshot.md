# 7. The hosted Podium is a published snapshot

Date: 2026-12-02

## Status

Accepted

## Context

The Podium page read its run from the server that serves it, through `getText` and a handful of server-only endpoints. A run seen from another laptop or a phone needed that server running on a desk.

## Decision

The page reads every run file through one source, chosen once at load from `window.PODIUM_SOURCE` or the `BAKED_SOURCE` the build bakes in (`null` in the repo's page, which means local).

- `source.kind` is `local` or `snapshot`; `hosted` is true for a snapshot.
- `source.read(path)` resolves to a run-relative file's text, or rejects with an error whose `reason` is `missing`, `left-out`, `binary` or `offline`.
- `source.url(path)` is an address an `<img>`, `<iframe>` or `<a>` can load: the server path locally, a `blob:` address made once per path from the bundle entry in a snapshot, and `""` for a missing or left-out path.
- `source.meta` is `{at, by, leftOut}` for a snapshot and `null` locally.

A snapshot is the page with the run's files inlined as `{kind: "snapshot", at, by, files, leftOut}`, text entries as `{text, type}` and binaries as `{base64, type}`. It is published as a Claude artifact shared privately or with the organisation only, since it holds the run's whole state. Its size budget is 12 MiB; files that don't fit are listed in `leftOut` and the page shows them as "on a desk only", to be opened on the localhost Podium. A finished milestone's files are left out (`finished`); past the budget, raster images are left out oldest first (`size`); a build that still doesn't fit is refused (`TOOBIG`).

A hosted page has no `handoffs.json` or `requests.jsonl`, so it reads them as missing, makes no server call (`/info`, `/human`, `/git`, `/cost`, `/gates`, `/runs`), runs `poll()` once and sets no interval; a republish replaces the page for open viewers. With no `/info` there is no `me`, so the page shows the shared view.

Local behaviour is unchanged.

## Consequences

- Views for hosted mode (milestone documents, mock pages, domain stories) read text through `read` and binaries through `url`, and branch on `hosted`; they extend the page through this seam and add no other read path.
- The page has no write seam: acting stays with the orchestrator and the localhost Podium.
- A snapshot shows the state at its `at` time; a viewer sees later state only after a republish.
