# 16. A milestone's assets are its artifacts and the files naming it

Date: 2026-12-17

## Status

Accepted

## Context

Planning a milestone leaves documents behind: mocks, reports, design sketches, domain and event models, recon notes, briefs. The Podium showed them only as artifact tiles on a card without stories, and only when a skill registered them in `podium.json` with a `name`. In practice skills register some with a `label` (shown as an untitled "doc" tile), register others not at all (a mock folder, a brief, an html beside a registered png), and keep several dated or versioned copies. People could not find a milestone's documents later.

## Decision

A milestone's assets are what `podium.json` registers for it (its `artifacts`, `mock`, `brief`, `spec` and `archive`) plus every document in the run dir whose path names the milestone's id as a token, case-insensitive (`M12-flows.png`, `recon-note-m12.md`, `mock/m12/`; not `m120`). `assets.py` finds them, `GET /assets/<milestone>` answers them, and the milestone sheet lists them in an Assets section under About.

- Discovery rather than requiring every skill to register: the skills that write these files are many and change often, and naming a file after its milestone is already the convention they follow. Registering stays the way to name a document well and to claim one whose path doesn't name the milestone.
- Only documents count (html, Markdown, images, pdf, `.egn`, YAML, and `.json` beside an html of its stem), outside tooling folders, hidden ones, `superseded*` copies and the Podium's own machine files. The walk is capped at six folders and 20,000 files and reused for ten seconds.
- One stem in one folder is one asset with several formats, html first, then images, then sources. Names differing only by a `-v<n>` or date suffix keep the newest only: the latest version is the one people look for.
- The kind (Mock, Domain model, Event model, Design, Report, Spec, Brief, Recon, Other) is a guess from the name and path, then the phase, kept in `kind_of`.
- An artifact's name is its `name`, else its `label`, else its file name, everywhere the page shows one.
- The hosted snapshot has no server to walk the run dir, so it lists the registered ones only, each opening inside the page when the snapshot holds it and as on a desk only when it doesn't.

## Consequences

- A document named after its milestone shows on that milestone's sheet without any skill change.
- A file that names a milestone only by coincidence shows there too; renaming it, or a skill naming its files more precisely, takes it off.
- The hosted page can show fewer assets than the localhost one.
