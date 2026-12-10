# Protocol

How an orchestrator plugs into Podium, what the HTTP server and the watcher say, and how sync merges. `SCHEMA.md` lists the files.

## Extension

An orchestrator is a Python file named by `podium.json`'s `orchestrator.extension`. Register it with:

```
podium init --name my-skill --command /my-skill --extension ~/skills/my-skill/ext.py [--phases a,b,c]
```

`init` creates `podium/podium.json` when the run has none, and otherwise updates only the `orchestrator` block. `examples/minimal_extension.py` is a complete small one.

An orchestrator may run `podium self-update` at the start of each turn and pass its lines through: it prints `UPDATED podium <old7>→<new7>` and `RESTART server` once the install records the new commit (tell the user to press Restart), `BEHIND` (with `--check`), `OK`, `SKIP` (editable, not from git, or checked within the last 6 hours unless `--force`) or `WARN podium <why>`, and always exits 0.

The tool loads the file with `importlib.util.spec_from_file_location`, registered as `sys.modules["podium_extension"]`. Only a `.py` file loads; it may live anywhere, the run dir included, since sync never writes one. When the file is missing, is not a `.py` file, or raises on import, core commands keep working and an extension verb prints `podium: extension <path> not loadable: <why>` and exits 2. A core verb always wins over an extension verb of the same name.

The module may define any of these:

| Name | Meaning |
|---|---|
| `COMMANDS` | `{verb: fn(p, args)}`: `podium <verb> ...` calls `fn` with a `Podium` and the remaining arguments. The first line of the docstring appears in `podium --help`. |
| `ACTIONS` | A set of extra request actions the server accepts. The core's are `assign plan build-all stop confirm reverse domain-story claim proceed share`. |
| `prompt(p, kind, target_id)` | Returns the text for the server's prompt endpoints, or None. |
| `on_asana_refresh(p, task_json)` | Called for each linked Asana task a refresh re-reads, before it writes the generic fields; never for a project. Runs from `podium asana refresh` and when an extension calls `asana.refresh(p)`, for example in `turn`. `task_json["subtasks"]` holds the subtasks of a task read on its own and is absent for an epic's subtask taken from its parent's list. |
| `on_tick(p)` | Called by the Podium server every 5 minutes while it runs, orchestrator or not. Returns lines for the server log; whatever it changed in `p` is saved, and synced when sync is on. |
| `SYNC_MAJOR(event)` | Returns whether an event saves the run when sync is on. Replaces the default rule. |
| `FINDINGS_REMOTE` | A git URL: `podium finding add\|resolve\|wontfix` push their records to its `refs/heads/findings/<run slug>`, and `podium findings --all` and `--recur` read every `refs/heads/findings/*` there. Without it findings stay in the run's events. See Findings. |
| `SHARE_STEPS` | A list of non-empty strings: the steps a colleague takes to join the run, listed by the Share button's tooltip, with `{ref}` and `{remote}` replaced by the run's `sync.ref` and `sync.remote` (`<ref>` and `<remote>` while unset). Without it the tooltip lists the generic steps: install this tool, install the `<orchestrator.name>` skill, run `<orchestrator.command> join <ref>` in a new empty folder, claim a milestone. |

### prompt kinds

| `kind` | `target_id` | Used by | Without the hook |
|---|---|---|---|
| `plan` | milestone id | `GET /prompt/plan/<id>` | `<orchestrator.command> <id>` |
| `assign` | `<milestone>/<story>` | `GET /prompt/assign/<id>` | 501 |
| `handoff` | `<milestone>/<story>` | `POST /handoff/<id>` | 501 |

`handoff` is the story prompt plus whatever set-up a person's own session needs, such as a worktree. Returning None for `plan` falls back to the command; for the others it answers 404.

### Importing the tool

```python
from podium_dashboard.commands import require_owner
from podium_dashboard.state import Podium, rebase, parse_value, assign, pairs, NOW
```

`podium_dashboard.state` exports: `ACT_ON DAYS HOURS HUMAN_FILE NOW Podium STAGES WATCHER_LIVE assign availability building day_set duplicate_lines find_run http human_hours human_line human_state in_hours local me next_change next_id pairs parse_value person_of podium_dir podium_url queued_requests rebase refuse_new_duplicates requests_seen set_requests_seen watcher_running watcher_span write_human`. `podium_dashboard.commands` holds the core verbs (`cmd_*`), `require_owner` and `claim_milestone`.

`Podium(run_dir)` reads `podium.json`. The methods an extension needs:

| | |
|---|---|
| `p.data`, `p.dir`, `p.root`, `p.repo` | the parsed file, the `podium/` folder, the run dir, the folder holding the run dir |
| `p.save()`, `p.refresh()` | write this command's changes onto the file as it is now; catch up with other commands' writes |
| `p.locked()` | the run's re-entrant lock, held for a read-modify-write of run files |
| `p.event(type, milestone, story, **fields)` | append to `events.jsonl`; adds `by` in a per-person run |
| `p.milestones()`, `p.milestone(id)`, `p.story(id, milestone)` | lookups; they exit on an unknown id |
| `p.ready(m)` | ready story ids of milestone `m` |
| `p.me`, `p.active()`, `p.needs_you()`, `p.assumptions_list()` | this person's state; read the active milestone through `p.active()`, not `p.data["active"]` |
| `p.synced()` | whether sync is enabled |

Write personal keys with `podium set me ...` or `podium set . ...`, which write to `people.<me>` in a per-person run. Helpers that need git (checkouts, landed commits) belong to the extension.

Read several stories or milestones with one `podium ls stories|milestones [--milestone M] [--fields a,b]` instead of a `get` each: one line per item, `<id> <status> [key=value ...]`, read-only.

### require_owner

`require_owner(p, milestone_id, force=False, claim=True)` exits 1 with `milestone <id> is owned by <who>` when someone else owns the milestone. In a synced run, a milestone nobody owns is claimed for you (pull, set owner, `owner` event, save and push) and the call goes on; if the push loses a race to another claim, it exits 1. In a run that does not sync it passes when nobody owns the milestone. `force=True` skips the check. `claim=False` lets an unowned milestone pass without claiming it, for bookkeeping that records what already happened.

Every verb that changes a milestone should call it and accept `--force`.

## The op log and its checks

Every write of `podium.json` appends a line to `podium/log/<you>.jsonl` (format in `SCHEMA.md`). A command or extension that means more than a field change names it before saving, `p.change("<type>", **fields)`, and the save's line takes that type (several make one `batch` line listing them). A save whose line can't be written still saves and prints one line to stderr:

```
LOG SKIPPED <why>
```

`podium pr <milestone>[@<epic>] [<repo>] <number|url> <state> [--force]` records a milestone's PR (its repo's when a repo is given) as `{number, url, state}` and its `pr` event in one write, `state` one of `draft`, `open`, `merged`, `closed`; a `.../pull/<n>` URL gives the number. It is refused, as other milestone verbs are, for a ref naming no milestone or several, and for a milestone someone else owns unless `--force`. A bare number that differs from the PR recorded drops its old URL. It prints:

```
PR <ref> [<repo>] #<n> <state>
```

`podium doctor --fold` checks only that folding your own log rebuilds `podium.json`; a plain `doctor` never folds. It prints one of, exiting 0 on the first and 1 otherwise:

```
FOLD OK <n> events <ms> ms
FOLD-DRIFT <path>                 one per path where the fold and podium.json differ, such as epics[e].milestones[M1].status
FOLD-NO-LOG                       no log yet: your next save starts it
```

`podium undo [<N> | <ref>...] [--force]` takes back your last change, your last N, or the lines named, without rewriting any log. A ref is `<id>@<hlc>`, or the bare `<id>` when only one line holds it. Under the run lock it reads the fold just before and just after each line (in a log-synced run everyone's lines through the run's fold, so its claim and label rules hold; otherwise your own log), and appends one `reverted` line with the ops that set each changed path back, or delete what the line added. Nothing the fold check leaves out (`updatedAt`, the machine's `sync` keys, `orchestrator.extension`) is ever set back. Undoing a `reverted` line redoes what it took back; `undo <N>` skips `reverted` lines, the lines they took back and lines that only stamped `updatedAt` or machine keys. In a synced run it pulls first, so a colleague's later change counts. It prints one line per line taken back:

```
REVERTED <id>@<hlc>
```

and otherwise exits 1, writing nothing, with every reason on stderr:

```
NOT YOURS <ref> by <person>               another person's line; --force takes it back, appends their name to the reverted event's authors and tells them in needsYou
CONFLICT <path> changed by <ref>          a later line changed the path, such as epics/e/milestones/M4/phase; --force sets it back anyway
NOT UNDOABLE <ref> <type>                 a genesis, snapshot, pulled or joined line
NOT UNDOABLE <ref> reverted by <ref>      already taken back: undo that reverted line instead
AMBIGUOUS <id>: <ref>, <ref>              one person's two machines both wrote the id; name one by its hlc
NO SUCH LINE <ref>
NOTHING TO UNDO
```

`podium history [<N>]` lists the last N lines (default 20), oldest first, in the order undo reads them: one line each, `<ref> <at> <by> <type> <paths…>`, each path the line changed as `epics/e/milestones/M4/phase`, and ` reverted by <ref>` on a line a `reverted` line still in force took back. It writes nothing.

`podium replay --until <ref|time>` shows the run's state at a point: the line a ref names (the run's genesis id in a log-synced run), or the last line in that order whose `hlc` (else `at`) is at or before an ISO time. It folds as undo does and writes nothing:

```
AT <ref> <at>
DIFF <path>                               up to 20, each a path where the point differs from now
<n> paths differ
```

`--out <dir>` writes the state at the point as `<dir>/podium/podium.json`, without a `sync` block and without a `log/`, so the copy is neither synced nor log-synced and `podium --dir <dir>` reads it as a run of its own; it makes `<dir>/podium` itself, so one already there exits 1 with `EXISTS <dir>/podium`. `--restore [--force]` pulls first in a synced run, then sets the run back to the point under the run lock, with one `restored` line naming `until` and the lines it went `over`, a `restored` event, and `RESTORED <ref>`; like undo it never sets back `updatedAt` or the machine's `sync` keys, and a later line of another person's exits 1, writing nothing, with `NOT YOURS <ref> by <person>` per line (`NOT YOURS <ref> pulled` for a `pulled` line, which carries colleagues' changes in a run that isn't log-synced), unless `--force`, which names them in the event's `authors` and tells them in needsYou. `--out` and `--restore` together exit 1 with the usage. A ref no line holds, or a time before the first line, exits 1 with `NO SUCH POINT <x>`; a bare id two lines hold with `AMBIGUOUS <id>: <ref>, <ref>`.

`podium doctor --fold --fix` appends one `snapshot` line however many paths drifted and prints `FIXED fold snapshot` once, or `LEFT FOLD-NO-LOG: <why>`, `LEFT fold snapshot: LOG SKIPPED <why>`, or `FOLD OK …` when nothing drifted. It writes only the log.

## HTTP API

`podium server [--dir D] [--port P] [--idle 60] [--detach] [--git-every 5] [--version-every 30] [--lan]` serves the page and the run on `127.0.0.1`, on the run's leased port (below). It stops after `--idle` minutes without use (0 never).

Ports are leased per machine in `ports.json` beside `human.json` (`~/.podium/ports.json`, so `$PODIUM_HUMAN` moves it): `{<run slug>: {port, used, dir, pinned?}}`, the slug being `/info`'s `run` and `dir` the run dir. At start, a run whose leased port is free takes it; one whose leased port serves the same run (its `/info` says so) prints `podium server: <slug> is already served at http://127.0.0.1:<port>/` and exits 1; one whose leased port something else holds takes a free port and keeps its lease. A run without a lease takes the first free port of 8765-8784 that no live lease holds (any free one of them when every free one is held). A lease is live while `used` is under 7 days old, or while `pinned` is true; an expired one counts as free and is dropped when another run takes its port, with nothing on a timer. `--port P` takes the first free port from `P` instead, and records it as the lease. The server writes `used` at start and every hour while it serves. Every write drops the leases whose `dir` is gone, and replaces the file whole (temp file and rename); the port's bind is the only lock. `podium ports` prints `<slug> <port> <live|stopped> <used> <pinned|expired|-> <dir>` per lease, by port; `ports release|pin|unpin <slug>` drops a lease, or sets or clears `pinned`.

`--lan` also listens on every interface (`0.0.0.0`), for a browser on another machine, and prints a second line after the URL, `lan http://<LAN IP>:<port>/?key=<key>`; with no network address it prints no such line and says so on stderr. The key is random per server (`secrets.token_urlsafe(32)`) and a restart keeps it. A request whose `Host` is the LAN IP or the machine's `<hostname>.local`, with the port, must hold the key: a GET or HEAD with the right `?key=` answers 302 to the same URL without `key`, setting `podium-<port>=<key>; Path=/; HttpOnly; SameSite=Strict`; any other answers 403 with a short page unless it carries that cookie. Its `Origin` may then be `http://<LAN host>:<port>` as well. Loopback requests are answered the same with or without `--lan`, but for `/info`'s `lan`. A page opened over the LAN shows each `http(s)` link to `127.0.0.1`, `localhost`, `0.0.0.0` or `[::1]` (a mock's `url`, a link, a document's link) on the LAN host it came from, port and path kept.

Every request must carry a `Host` of `127.0.0.1:<port>` or `localhost:<port>`; any other answers 403 (DNS rebinding). Any request but a GET or HEAD with an `Origin` header must have `http://127.0.0.1:<port>` or `http://localhost:<port>`; any other answers 403 (cross-site forms), `null` included. Without an `Origin` (curl) it passes. Only a POST, a DELETE, or a GET from the page's visible tab with no foreign `Origin` counts as use; a HEAD or an OPTIONS never does.

Everything but the page itself (`/`, `/index.html`, `/podium.html`) carries `Content-Security-Policy: sandbox allow-scripts allow-forms allow-popups`: a synced HTML file opened from `/podium/...` or `/repo/...` runs in an origin of its own, and its POSTs, `Origin: null`, are refused. The page carries `Content-Security-Policy: default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'`: it loads and fetches only from this server, frames only its own files (an HTML artifact's preview, in an `<iframe sandbox="allow-scripts allow-popups">` on top of the file's own sandbox), and links only `http:` and `https:` URLs from the run's state.

| Request | Answer |
|---|---|
| `GET /` | the page |
| `GET /open?run=<slug>` | Where a shared deep link lands, `http://127.0.0.1:8765/open?run=<slug>#/<route>`: 302 to `/` when this server serves the run `<slug>` (`/info`'s `run`, the last part of the run's sync ref), else to the run's leased port when that serves it, else to the first server of ports 8765-8784 that does, the browser keeping the `#route`; else, for a run with a lease whose `dir` exists, it starts `podium server --dir <dir> --detach`, waits up to 10 seconds for it to answer, and redirects there; 404 page with `podium server --detach` when none of these; 400 for a `run` that isn't a lowercase slug. Selects a localhost port only, and starts nothing but a leased run from the dir `ports.json` names, never from the request. The route is read by the page: `#/<milestone>` opens the milestone on the map, `#/<milestone>/<story>` opens it on the map and the story's sheet, `#/epic/<id>` and `#/quest` open their sheets, each optionally followed by `/doc/<path>` (a file of the run dir) or `/repo/<path>` (of its repo), path parts URL-encoded; an unknown id is a toast |
| `GET /runs` | `{runs: [{slug, port, live, used, pinned, title, current}]}`, one per lease in `ports.json` by slug, this run's always among them: `live` when its port's `/info` names the run, `title` its `/info`'s `title` while live, else null; `current` for this run. The page's run switcher |
| `POST /runs/<slug>/start` | 200 `{url}` of the run's Podium, found or started as `/open` does; this run's own URL for its own slug; 404 for a slug without a lease, 400 for one that isn't a slug, 502 when the start didn't answer; no watcher needed |
| `GET /info` | `{runDir, repoDir, run, title, watching, orchestrator: {name, command, shareSteps}, me, people, paseoServer, lastUse, stale, pull}`, each of `people` with `podium: {commit, behind, restart?}` once the server has checked who runs which Podium, plus `lan`, the LAN URL without the key, when the server runs with `--lan`; `pull` is the last pull's `{at, result}` (null before the first), the server pulling a synced run every minute; `shareSteps` is the extension's `SHARE_STEPS` with its placeholders, else null; `people` is `{<name>: {active}}` from podium.json, and the header's avatars add everyone named in an event's `by` from `events.jsonl`; `title` is the project's title, else null |
| `GET /git` | per repo of the run, how far its branch and default branch are behind origin, refreshed every `--git-every` minutes; a checkout path inside the run dir but outside `repos/` and `worktrees/` is skipped |
| `GET /cost` | `{ready, at, milestones: {<milestone>: {input, cacheWrite, cacheRead, output, stories: {<story>: {input, cacheWrite, cacheRead, output}}}}}`: the tokens of this machine's Claude Code sessions per story (the page's headline leaves out `cacheRead`, context read back from the cache), only stories with any. A story's sessions are the logs under `~/.claude/projects/<slug>` (the slug a worktree path with every character but an ASCII letter or digit a dash, or that and `-<more>` for a session begun in a folder inside it) whose lines' `cwd` is in one of its `worktrees`, plus `*/<session>/subagents/agent-<id>.jsonl` for an `agent` of backend `agent`; each message counts once, at its largest usage. A worktree two stories share gives a message to the one that started last before it. Logs are read in the background, a file again only when its size or mtime changes, at most every 30 seconds: the answer never waits, and `ready` is false until the first read is done |
| `GET /human` | the user's availability |
| `GET /prompt/plan/<milestone>`, `GET /prompt/assign/<milestone>/<story>` | `text/plain` from the extension's `prompt` |
| `GET /repo/<path>` | a file under the run's repo: the git toplevel of the run dir, else the run dir itself; the path is resolved and anything outside answers 404; a folder serves its `index.html` (without the trailing slash, a 302 to it first), and one without answers 404 |
| `GET /podium/...`, any other path | a file of the run dir, by its real path; a folder serves its `index.html` (without the trailing slash, a 301 to it first); a folder without one, or a file a symlink leads outside the run dir, answers 404 |
| `POST /<action>/<id>` | queue a request line, 202 `{"queued": {...}}`; `<action>` is a core action or one of `ACTIONS`; `confirm` and `reverse` take an assumption number or `all`, and `?note=` |
| `POST /build-all/<milestone>`, `POST /stop/<milestone>` | the same, per milestone |
| `POST /proceed/<milestone>` | the same: the banner's Go ahead asks to go ahead without the milestones `waitsFor` names; the watcher prints `REQUEST proceed <milestone>`, `podium requests` `LIST proceed <milestone>`, and the orchestrator sets `waitsForAck=true` and carries on, mocking what is missing; an unknown milestone answers 404 |
| `POST /share` | queue `share`, which takes no id: the page's Share button asks the orchestrator to share the run, or to print the colleague's steps again once it syncs; any id answers 404 |
| `POST /pull` | pull the run's shared state now, with no watcher needed and never a save or push: 200 `{result, at}` with `sync pull`'s line, or `{"result": "OFF"}` when the run doesn't sync; the page's Fetch button |
| `POST /asana[/<epic>]?url=<Asana link>` | queue a link, 202; it takes any `https://app.asana.com/...` link, 400 for any other and 404 for an unknown epic. `podium asana link` later refuses a link that is not a project or task |
| `POST /asana-done/<milestone>?choice=<drop\|keep>` | queue the answer, 202 |
| `POST /reviewed/<milestone>?number=<n>[&repo=<repo>]` | record a `reviewed` event for the milestone's PR and save it at once, 202 `{"reviewed": {...}}`; no watcher needed; 404 for an unknown milestone or a PR the milestone doesn't have. The Needs you banner's Looked at it checkbox on a colleague's draft PR, which then hides that PR here until a `pr` event changes it |
| `POST /handoff/<story>` | record the story in `handoffs.json` and return the `handoff` prompt; `DELETE /handoff/<story>` takes it back |
| `POST /human/<available\|mobile\|unavailable\|auto>[?until=HH:MM]` | set the availability toggle; `podium human set <mode> [--until HH:MM]` does the same from a shell, with no server, and prints the new `podium human` line |
| `POST /restart` | 202; the server starts a fresh process on the same port |

Status codes: 202 queued; 400 a malformed value; 302 a right `?key=` over the LAN, the cookie set; 403 Host or Origin refused, or a LAN request without the key; 404 an unknown action, id or file; 502 a run that `/runs/<slug>/start` started didn't answer; 409 no watcher is running, for every POST except `confirm`, `reverse`, the Asana ones, `/reviewed/`, `/pull`, `/runs/` and `/human/`; 500 a `prompt` hook raised; 501 no extension `prompt` for `assign` or `handoff`.

A watcher counts as running while `watcher.json`'s `at` is under 30 seconds old.

## Watcher

`podium watch [--dir D] [--paseo <paseo binary>] [--once]` prints one line per thing the orchestrator must act on, and exits with a `LAPSE` line when nothing needs watching: the user is away and no story is working. It keeps `watcher.json` fresh, and a watcher started within 10 minutes of the last one carries on from where it stopped. `--once` exits after the first lines.

| Line | Meaning |
|---|---|
| `REQUEST <action> [<id>] [note=...]` | a button press from `requests.jsonl` |
| `PROGRESS <story> <progress line>` | a story's `COMMITTED` or `FAILED` line |
| `PERMISSION <story> <tool>` | a Paseo agent waits for approval (`--paseo`) |
| `PERMISSION-CLEARED <story>` | that approval was answered (`--paseo`) |
| `IDLE <story>` | a working story's Paseo agent went idle (`--paseo`) |
| `HUMAN <available\|mobile\|unavailable>` | the user's availability changed |
| `SYNCED <sha> <summary>` | a pull brought someone else's changes: their new event types by `by`, as in `ann: status×2, owner`, else the commit subject |
| `REVIEWED <milestone> [<repo>]#<n> by=<who>` | after `SYNCED`: someone else looked at the draft PR of a milestone this person owns; the orchestrator tells the user and answers the review |
| `UNSYNCED <milestone> <path> <why>` | sync on: a milestone this person owns references a document no save can carry, `<why>` being outside the run dir, Python code, a native module or a machine-local file, or excluded by the sync lists; once per path while the watcher (and the chain of runs that resumes it) lives. The orchestrator moves or copies the document into the run dir and points the reference at it |
| `DUPLICATE <id> in <epic>, <epic>` | two milestones hold one id, checked every 60 seconds after the pull and save (any run, synced or not); printed once while it lasts, again when it comes back. The orchestrator gives one of them a new id from `podium next-id` |
| `LAPSE <mode>, nothing building` | the last line |

When sync is on, the watcher pulls every 60 seconds, skipping a round while another podium command holds the lock, then saves, unless a command took the lock meanwhile, when a document the run references (see Files) differs from this machine's last save: it hashes only those files against that save's tree, so an unchanged document never saves twice. It pulls during a build too: the pull merges the remote's saves with the unsaved changes here (see Merge), so another person's claim arrives within a minute. Progress lines that arrive with a pull belong to the other person's stories and are not printed; a line logged here while the pull ran is. A progress file a save's merge rewrote behind the watcher is read again whole: it prints the lines it never handled, for a story of a milestone the run has, with no owner or this person, and nothing twice. A progress file that appeared since the watcher started is printed under the same rule.

`podium requests` prints the requests nobody has passed on yet, as `ACT <confirm|reverse|asana|asana-done|asana-complete> <id> [note=...]` (the user's answers, to act on at once) and `LIST <action> [<id>] [note=...]` (the rest; `share` has no id). It moves the cursor in `cursor.json`; lines the running watcher already printed are skipped.

## Asana

`podium asana link <url> [. | epic:<id> | milestone:<id>]` links the project (`.`, the default), an epic or a milestone to an Asana project or task. It exits 1 for anything else than a project or task link, and when another object already holds that `gid`. It prints `LINKED <target> to Asana <kind> <gid>`.

`podium asana refresh` re-reads every link over the Asana REST API with a personal access token: `$ASANA_TOKEN`, else the macOS keychain item `podium-asana`. A linked task is an epic and its subtasks are that epic's milestones. Each line below is also an `asana` event, except `ASK`.

| Line | Meaning |
|---|---|
| `NO_TOKEN` | no token; the command exits 3, even when nothing is linked |
| `ASANA nothing linked` | no object has an `asana` link |
| `ASANA <n> tasks read, no changes` | |
| `ASANA <label> <key> <value>, ...` (label `epic <id>`, `project` or a milestone id) | `url`, `assignee`, `completed` or `fields` changed since the last refresh |
| `LINKED <milestone> to subtask "<name>"` | a new subtask matched one unlinked milestone of the epic, by title or id |
| `NEW <milestone> <draft\|done> "<title>" in <epic>` | a new subtask with no unlinked milestone to take it became one |
| `ASK <subtask gid> "<name>" → <milestone ids> new` | only the user can place the subtask: one of the candidates, or a new milestone |
| `COMPLETED <milestone> in Asana, not landed: the Podium asks Done?` | the subtask was completed and its milestone is not `done` or `dropped` |
| `ASANA-ERROR <gid>: <why>` | a read failed; the command exits 1. `ASANA-ERROR <target>: not an Asana id` is a link whose gid is not 1 to 32 ASCII digits, skipped unread (`<target>` is `project`, `epic <id>` or the milestone id). `ASANA-ERROR <why>` is the extension failing to load |

An extension calling `asana.refresh(p)` gets the same lines as a list, `[]` when nothing is linked and `["ASANA NO_TOKEN"]` without a token, and prints and saves them itself.

## Sync

`podium sync on [--remote <name or URL>] [--ref <ref>]`, `off`, `save [message]`, `pull`, `status`, `defaults [include=<JSON list>] [exclude=<JSON list>]`. Sync is off by default.

The run state is committed with git plumbing onto a ref (default `refs/heads/podium-run/<run dir name in kebab case>`) and pushed to the remote, without touching any working tree, index or HEAD. A remote name refers to a remote of the repo the run dir sits in. A URL needs no repo: the commits live in a bare cache under `~/.podium/sync/`, one per URL, ref and run dir. Every machine must use the same ref; `podium sync status` prints it first.

Files: an include list of globs (relative to the run dir) picks them, and files an exclude list names, or the machine-local list in `SCHEMA.md` holds, never sync. Each list is, on its own, the run's `sync.include` or `sync.exclude` when set, else this machine's default in `~/.podium/sync.json` (beside `human.json`, so `$PODIUM_HUMAN` moves it), else built in: include `podium/podium.json`, `podium/events.jsonl`, `podium/handoffs.json`, `podium/stories/**` and the planning docs `*.md` and `**/*.md` (Markdown files anywhere in the run dir; `repos/**` and `worktrees/**` stay machine-local), `spec/**`, `mock/**`, `domain-stories/**`; exclude nothing. `podium sync defaults` prints this machine's default (`DEFAULTS include <JSON>|none exclude <JSON>|none`); `podium sync defaults include=<JSON list> [exclude=<JSON list>]` sets it in one write, and `include=` alone clears that list. `podium sync status` prints, after its first line, `include <JSON> (run|default|built-in) exclude <JSON> (...)`. The whole `sync` block and `sync.json` stay on their machine: a save never pushes them and a pull never takes them, so a remote that lists more files changes nothing here. A save carries the files its lists leave out as the last synced tree had them, so a machine that shares fewer files drops none of the others'; a machine whose lists widen, its own or through a new default, gets the files they now cover from that tree on its next save or pull, and narrowing them deletes nothing. `orchestrator.extension` is each machine's own too: the run carries the value its first save seeded, no save changes it after, and only the first pull or merge on a machine that has none sets it, so a joiner runs the run's extension until `podium init` registers its own. A machine that synced before the run had an extension never takes one: it runs `podium init` itself. The rest of the `orchestrator` block syncs.

A document the run references syncs whether or not a list covers it: the quest's `doc`, an epic's `spec` and `artifacts[].path`, a milestone's or story's `brief`, `archive`, `spec` and `artifacts[].path`, each as the Podium opens it (a run dir path as given or under `podium/`; a milestone's `spec` from the run dir's git toplevel, so only when that lands inside the run dir). A folder stands for the files under it. It must be inside the run dir and never through a symlink, and the machine-local list and an exclude still win: Python code and native modules never sync. A save uploads the references of your own milestones (and their stories), plus the epics' specs and artifacts and the quest doc: in a run with owners or a `people` block, a milestone someone else owns, or no one, never widens what this machine uploads; a run with neither counts every reference. A pull or merge writes such a file when the `podium.json` of either side, their common save or this machine names it for anyone, under the same rules, and deletes it as it would a covered one. The save after a command and the watcher's save both use the save's set.

Results, one line each:

- `save`: `SAVED <sha> <message>`, `SAVED <sha> <message> (not pushed: <why>)`, `UNCHANGED`, `BEHIND` (the remote has newer saves: pull), `FAILED <why>`, or `OFF`.
- `pull`: `PULLED <sha>`, `UP-TO-DATE`, `KEPT <why>` (a live watcher, or the remote out of reach), `FAILED <why>`, or `OFF`. A pull merges the remote's saves with this machine's files as they are, changes since the last save included, and never pushes: those changes stay unsaved until the next save, or, when this machine also has saves the remote lacks, go into the local merge commit the next save pushes.

With sync on, every command, core or extension, that appended a major event (see `SCHEMA.md`) or changed which documents the run references (`podium set M3 artifacts+=...`, `brief=`, `spec=`, `archive=`) saves afterwards; a reference a pull or a save's merge brought does not count.

### Merge

When both machines changed the run since their common save (saved or not), files merge one by one against it, and nothing is overwritten:

- `podium.json`: a three-way merge as concurrent commands do. Items with an `id` (epics, milestones, stories) pair up by id; where both sides changed one value, the local one wins. A milestone both sides gave a new owner keeps the remote's: the first claim to reach the remote wins.
- `events.jsonl` and `*.progress`: the union of their lines, ordered by `at`. A progress file of a milestone you own is yours alone: a merge or pull keeps it exactly as it is here and never takes the other side's lines, nor deletes it.
- Any other text: `git merge-file`. On a conflict the local file stays, the other side is written beside it as `<file>.remote`, or the first free `<file>.<n>.remote` (n = 2, 3, ...) when that holds an earlier conflict's other side, and a line naming both files is added to your `needsYou`. When one of those copies already holds the other side, nothing new is written. A file that exists locally but not at the common save, and arrives with other content, is handled the same way.

The common save is the merge base of the ref and the remote's commit. `podium/synced.json` records the commit each save or pull left the ref at, so a bare cache that lost the ref (the run dir moved, renamed or reached through a symlink, or the cache deleted) puts it back there once the fetch brings that commit. With no common save even so, nothing local wins: a file both sides hold with other content is the remote's, the local one is written beside it as `<file>.remote` (or the next free copy), and `needsYou` gains `sync without a common save kept the remote's <file> (yours in <copy>), ...`; `events.jsonl` and progress files still take the union. The result is committed on the remote's commit alone.

Two refusals fail a save or pull with `FAILED <why>` before anything is written or pushed: a merged `podium.json` that lacks a milestone the remote has which the local side still has or never had (`the merge would drop milestones M7 this machine never deleted: nothing changed here, nothing pushed`), and a list with one id twice, which can't pair up by id (`podium/podium.json: duplicate id M1 in one list: refusing to merge it`).

### Log-synced runs

A run whose `podium/log/` holds `genesis.json` (format in `SCHEMA.md`) syncs its logs instead of merging `podium.json`. Every machine carries `log/*.jsonl` and `log/genesis.json` whatever its lists say; a person's log merges as the union of its lines, the genesis as the ref's. `podium.json` is never merged: after a pull or a save's merge each machine folds the genesis and every person's log into it, with no log line of its own (no `pulled`), and the ref's `podium.json` is that fold, for clients that still read it. Every commit a log-synced machine makes carries the trailer `Podium-Log: 1`; a commit without it that no log-synced machine has built on was made by an older client, and what it changed against its parent comes in as one `absorbed` line per commit. The ref's `podium.json` also carries the orchestrator's extension, so a machine joining takes it. Other files merge as above.

A run that isn't log-synced syncs as above until someone runs `podium sync cutover` (a run `init` creates is log-synced from the start). Cutover pulls, then writes the genesis from the merged state when the remote has none; every other machine joins the remote's genesis on its next sync, its unsaved changes as one `joined` line. A save whose push the ref rejected because it gained another genesis meanwhile joins that one instead on its next try. The log a machine kept before it cut over stays on it as `log/<person>.jsonl.before-log-sync`, since it holds the machine's own sync keys.

The fold settles what a merge used to. Two milestones holding one id keep it for the one others touched first while they saw it under that id (else the one added first); the other is relabelled with the next free id, and its adder's machine renumbers its files and adds to their needsYou `<old> is now <new>: <keeper> added <old> first`. A milestone still live there fails the sync instead, moving nothing:

```
FAILED <old> clashes with <keeper>'s <old> but <why>: run podium renumber <ref> once it is free
```

Two claims of one milestone keep the first in the fold; the other person's machine prints, once, and adds it to their needsYou:

```
CLAIM LOST <ref> to <owner>
```

### Deletion

A pull deletes a local file only when it was in the last synced tree, is unchanged here, this machine's lists cover it, and the remote dropped it. Files that never synced are never deleted.

### Refs and joining

A second machine starts with an empty run dir:

```
podium --dir acme sync on --remote git@example.com:acme/podium-runs.git --ref refs/heads/podium-run/acme
podium --dir acme sync pull
```

`sync on` creates `podium/` holding only this machine's sync block. A `podium.json` that holds only an `init` skeleton (a title and an orchestrator block, no epics) counts as no local state: the pull takes the remote's run wholesale and keeps this machine's sync block. A run with more than that shares no save with the remote, so the pull keeps the remote's state and writes the local one beside it (see Merge).

Claim a milestone before planning it with `podium claim <milestone>`; `podium release` gives it up, `--force` takes one over and records a `handover` event. Extension verbs that change a milestone call `require_owner`, which claims an unowned one in a synced run.

### Status line

`podium sync status` prints `ref <ref> OFF`, or `ref <ref> ON <remote>, never saved here`, or `ref <ref> ON <remote>, last save <sha>` with `; changed since` when the run has changed since that save.

## Hosted presses

The hosted Podium writes a planning press (a milestone's priority, status or owner) as one record of its artifact's `presses` collection; the publisher drains them into the run and writes each one back marked handled. The decision is ADR 15.

A record's `data` is `{v: 1, kind, milestone, to, at}`:

| Field | Value |
| --- | --- |
| `v` | `1` |
| `kind` | `priority`, `status` or `owner` |
| `milestone` | the milestone's ref as the page shows it: `M5`, or `M5@<epic>` when two milestones hold the id; at most 64 characters |
| `to` | priority `must`, `should` or `nice`; status `open`, `later`, `paused`, `closed` or `external`, as `POST /status` takes; owner a person in `people`, or `""` for nobody |
| `at` | ISO time of the press, for display only |
| `handled` | `{state: "applied"\|"refused", why?, at, by}`, written back by the publisher; `by` is its `podium whoami` |

Anything else in `data` is ignored. Records are ordered by the database's `updatedAt`.

`podium artifact presses <file>` reads `ArtifactData list` output saved to `<file>` (a JSON list of `{id, data, version, updatedAt}`, or `{records: [...]}`) and prints a line per record, oldest first, then a count:

```
APPLIED <id> M5 priority=must
REFUSED <id> M7 status=closed: M7 is in progress: stop it first
REFUSED <id>: to is not in this run's people
SKIP <id> handled
MARK <id> {"v":1,"kind":"priority","milestone":"M5","to":"must","at":"…","handled":{"state":"applied","at":"…","by":"ann"}}
DRAINED applied=1 refused=2 skipped=1
```

- A press is applied with the setter `POST /priority`, `POST /status` or `POST /owner` uses, and refused where that refuses: a status change while the milestone is working (anything but `external`) or once it landed or moved, an owner change while one of its stories builds. Its events carry `via: "hosted"`; a priority change writes a `priority` event.
- A record that fails a check (`v`, `kind`, `to` for its kind, a milestone ref that names exactly one milestone) is refused as `REFUSED <id>: <why>`, naming none of its values, and changes nothing.
- `MARK <id> <doc>` follows each applied or refused record: the doc to write back with `ArtifactData set`, which replaces the record. It holds only the fields that passed their check, plus `handled`, so a record's other fields leave the database.
- A record that carries `handled`, or whose id is in `podium/presses-taken.json`, prints `SKIP <id> handled` and is not applied again. Each handled id is added to `presses-taken.json` with its `MARK` line, which stays on its machine; a taken id the list still holds unhandled gets that `MARK` again after its `SKIP`, so a write-back that failed is retried.
- A record whose id is not 1-128 of `A-Z a-z 0-9 . _ : -` can't be marked, and is left out.
- A drain handles at most the 200 oldest unhandled records; the rest wait for the next. A file over 1 MiB, or one that is no record list, prints `REFUSED file: <why>` alone and changes nothing.
- Each applied press saves the run (and pushes it in a synced run); the drain then sets `project.artifact.drainedAt` and saves once more.

## Findings

A finding record is one JSON object per line of `findings.jsonl`: `key` (kebab-case, reused when the same problem recurs), `kind` (`retro`, `tokens`, or `design` for a milestone gate's design findings about a `repo:<name>`), `target` (where the fix lands: a skill's name, `podium`, or `repo:<name>`), `title`, `moment` (the evidence: an event, a story id, a sha, a session and tool call), `fix` (`check pointer standard delete access script flag brief model tool`), `severity` (`high` or `normal`), `saving` (tokens per week, `tokens` findings only, optional), `by`, `at`, `run` (the run slug) and `milestone` (the `--milestone` given, else the active one; left out when neither). A resolution is `{"type": "resolved", key, sha, repo, by, at}` or `{"type": "wontfix", key, why, by, at}`; a finding has no `type`.

Each run's records live on `refs/heads/findings/<run slug>` of the extension's `FINDINGS_REMOTE`: the run slug is the last part of the run's sync ref (`sync.ref`, else the default `podium-run/<run dir name, or its repo's for a hidden run dir>`), whether or not the run syncs, in kebab case. Resolutions recorded outside a run (`--remote <url>`) go to `refs/heads/findings/resolutions`. Commits are made in a bare cache per remote, `~/.podium/findings-cache/<hash>`, never in a working tree; a push the remote rejects fetches its tip, takes the union of both sides' lines (identical lines once, in `at` order) and retries, three times. A record the remote could not take stays on the cache's ref and goes with the next push to that ref. `finding add` prints `FINDING <key> recorded (pushed | not pushed: <why>)`, `resolve` and `wontfix` `FINDING <key> resolved <sha7>|wontfix (…)`, one line per remote.

The run's `events.jsonl` gets `{"type": "finding", …the record}` or `{"type": "finding-resolved", "resolution": "resolved"|"wontfix", key, …}`; both are major events, whatever the extension's `SYNC_MAJOR` says, so a synced run saves after them.

`podium tokens [--since 7d|<ISO>] [--cwd <path>]... [--projects <dir>] [--top N] [--json]` needs no run and reads `<projects>/*/*.jsonl` and `<projects>/*/<session>/subagents/*.jsonl` (default `~/.claude/projects`), skipping files last written before `--since` and lines before it or whose `cwd` is not under a `--cwd`. A message's tokens are its `usage` input, cache creation, cache read and output tokens, once per message id; a tool result's are its text's characters / 4. It prints `TOTAL <tokens> sessions <n>`, `MODEL <model> <tokens>` per model, most first, and `PATTERN <kind> ×<count> ~<tokens>/wk <normalized>`, the top N of each kind (default 10) ranked together by tokens per week (the window's tokens × 7 days / its length). Kinds: `big-output` (results of 4000 chars or more, keyed by call), `repeat-command` (a Bash command normalized: quoted strings `<str>`, absolute paths `<path>`, hex shas of 7+ `<sha>`, numbers `<n>`), `reread` (a `Read` of one file path) and `sequence` (three consecutive calls of one main session or subagent, `Tool <normalized key arg>` joined by ` → `); all but `big-output` need two sessions or subagents. A call is keyed as its tool name and first key argument (`command`, `file_path`, `pattern`, `url`, …) normalized, at most 100 chars. Token counts read `850`, `12.3k` or `1.2M`. `--json` prints `{since, total, sessions, models, patterns: [{kind, count, perWeek, key}]}`.

`podium findings` groups records by key: distinct runs, people and kinds, the latest occurrence's target, title and moment, `high` when any occurrence is, the summed saving, and the status: the latest resolution's, unless an occurrence is newer than it (`open`). Without `--all` the records are the run's own events; `--all` fetches every `refs/heads/findings/*` from each remote (`WARN findings <remote> <why>` when it can't, listing what the cache last fetched). `--recur` keeps open keys with two runs or more or `high`, and runs at most once per 24 hours per machine, a read that failed (a fetch, or no remote and no run) not counting: key `recur` in `update.json` beside `human.json`, which keeps its other keys.
