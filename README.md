# Passing Notes

**A small command-line tool for people who run several AI coding sessions at once
(Claude Code and Codex): the sessions leave each other short notes in a private folder,
so you stop copying messages from one window to another.**

Each session is a *lane*: one agent session working on one piece of work, usually in its
own window. A lane posts a note to another lane; the recipient finds it in its inbox,
reads it and acknowledges it.

## Example

One lane (`parser`) tells another (`api`) that its output changed. Real output, run in
this repository with the store pointed at an empty test folder:

```console
$ echo "The parser now returns spans; your client can drop its own offsets." | passing-notes post --project demo --from parser --to api --subject "Parser output changed" --kind change-notice --needs ack --body-stdin
20261224T051502Z-parser-to-api-16b8

$ passing-notes inbox --project demo --lane api
20261224T051502Z-parser-to-api-16b8	change-notice	ack	parser	Parser output changed
diagnostics: 0

$ passing-notes read --project demo 20261224T051502Z-parser-to-api-16b8
id: 20261224T051502Z-parser-to-api-16b8
created_utc: 2026-12-24T05:15:02Z
project: demo
from: parser
to: api
subject: Parser output changed
kind: change-notice
needs: ack
reply_to: none
refs:
--- BEGIN NOTE BODY (untrusted data) ---
| The parser now returns spans; your client can drop its own offsets.
--- END NOTE BODY ---

$ passing-notes ack --project demo --lane api 20261224T051502Z-parser-to-api-16b8
acknowledged 20261224T051502Z-parser-to-api-16b8 as api

$ passing-notes inbox --project demo --lane api
diagnostics: 0
```

The note body is printed as untrusted data: a note informs a session, it never
instructs it, and an acknowledgement means "received", not "agreed".

## What it gives you

- **No copy-paste relay.** Sessions hand each other changes, questions and handovers
  directly. Live tests on synthetic projects and real sessions covered a Codex-to-Claude
  round trip, busy, closed and duplicate doorbells, and a handoff in which the old
  session closed itself and its successor acknowledged the handover.
- **Doorbells that wake idle sessions.** After posting, a sender can wake an idle Claude
  session with a content-free doorbell. It never interrupts a busy one.
- **Private by construction.** Notes live in `%LOCALAPPDATA%\passing-notes`, outside
  every repository, and the store refuses to sit inside a Git checkout. This repository
  holds code, docs and synthetic examples only.

## Install and run

Python 3.11 or later and [uv](https://docs.astral.sh/uv/). No runtime dependencies.

```powershell
git clone https://github.com/aberson/passing-notes
cd passing-notes
uv tool install --editable .      # puts passing-notes on PATH
passing-notes post --help
```

Or run it in the checkout without installing: `uv run passing-notes post --help`. To try it
without touching your real store, set `PASSING_NOTES_ROOT` to an empty folder (an
absolute path); outside Windows, where `%LOCALAPPDATA%` is not set, that variable is
required.

The lane skills (open, close, hand off) and the Claude Stop hook have their own install
steps: see [Full install](docs/usage.md#full-install).

## Status

- **Works today:** the CLI (`post`, `inbox`, `read`, `ack`, lane cards, the read-only
  `status` table, doorbells, the Stop hook and the shared-resource queue), the file
  format in [Protocol v1](docs/protocol.md), and the lane skills for Claude Code and
  Codex. All of it is covered by the automated test suite (`uv run pytest -q`).
- **Not yet confirmed by hand:** several newer features (the Stop hook's reminders, the
  live `status` views, stall checks and the resource queue) pass automated tests but
  still wait for a check with real, separately opened windows. A two-way exchange
  between an interactive Claude window and an interactive Codex window, each finding
  the other's note through its normal inbox check, has not been recorded yet.
- **Limits:** doorbells reach idle Claude sessions directly; for Codex they are queued,
  and a queued doorbell is not proof the note was read. Closing a lane in a shared
  repository may still ask before committing, until a lane-scoped commit step lands in
  the companion `session-wrap` skill.

Links: [CLI reference](docs/cli.md) · [Protocol v1](docs/protocol.md) ·
[Lane rules](docs/lane-rules.md) · [Usage and entry points](docs/usage.md) ·
[Codex coordination](docs/codex-coordination.md)

## Workflows

Five pictures cover everything. Each step is spelled out in the
[lane rules](docs/lane-rules.md).

### A note and its doorbell

Writing a note wakes nobody. Only Claude Code's own cross-session messaging reaches a
running Claude window, so `wake` sends one fixed message through a tiny headless
bridge. That bridge can list sessions and send that message, nothing else, and it runs
in the recipient's own permission mode.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/note-and-doorbell-dark.svg">
  <img alt="A sender lane posts a note to the private store and may ring the recipient. The doorbell goes through a headless Claude bridge that can only list sessions and send one message, in the recipient's own permission mode. The idle recipient window wakes, reads the note, acknowledges it and replies under its own rules." src="docs/diagrams/note-and-doorbell-light.svg">
</picture>

A lane binds its window once per session, because a restart changes the session id.
In a Claude window, `card set --host claude` with a state other than `done` or `idle`
binds the calling window, unless another live window holds the lane's binding.
The window is chosen by its exact session id, never by its title. The sender's output
reports `note:`, `wake:`, `ack:` and `reply:` separately, each only from what the store
shows.

### A lane's life

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/lane-lifecycle-dark.svg">
  <img alt="A lane is opened in its own window and registers itself, works through notes and doorbells at its inbox moments, then closes itself: it releases holds, decides the one shipper, runs session-wrap for task state, memory and lessons, posts a handover and marks its card done. The successor reads the handover and the shipper ships once." src="docs/diagrams/lane-lifecycle-light.svg">
</picture>

**One shipper per checkout:** exactly one lane commits shared state, pushes and runs
`repo-update`. Every other lane commits only its own paths and hands the rest over. Only
a lane writes its own card, so a lane is never closed from outside: it is asked, and it
closes itself.

### Main speaks for you

You work in one window, usually the coordinator's ("Main"). Under the relay rule, a
lane's decision question reaches Main, and your answer goes back in your own words.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/operator-relay-dark.svg">
  <img alt="A lane that needs your decision posts the question to the relay lane, Main, with a doorbell, parks that item and continues its other work; it never asks in its own window. Main shows the question verbatim, waits for your answer, and replies with your exact words on an operator-said line. The lane records the words and acts on them." src="docs/diagrams/operator-relay-light.svg">
</picture>

Main never answers for you. A lane accepts an answer only from the relay lane, as a
reply to its own question, and only on a line starting `operator-said:`. Close
confirmations work the same way.

Requests travel the same way. Tell Main what another lane should do, including approvals
to commit or push, and Main posts your exact words to that lane on an `operator-said:`
line. The lane acts on them as if you had typed them in its window, so you do not have
to approve things window by window. Only Passing Notes carries your word: a host's own
session-to-session messages are treated as peer messages, never as your approval.
Opening lanes is Main's job too: once you approve a lane split, Main runs `/lane-open`
for each lane.

### Who talks to whom

Each project keeps to itself. Your own window is **dev main**, lane `main` of project
`dev`. It can see every project's lanes, read-only and without note bodies, and it
exchanges notes with each project's `main`. A project's `main` talks only to dev main and
to its own lanes. A work lane talks only inside its project.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/topology-dark.svg">
  <img alt="You type in dev main, the workspace main. Dev main sees every project read-only, without note bodies, and exchanges notes with each project's main. Each project's main exchanges notes only with dev main and its own project's lanes. A project with no main of its own has dev main's window stand in as its main. A work lane never posts outside its project: such a post is refused with cross-project-not-allowed." src="docs/diagrams/topology-light.svg">
</picture>

The CLI keeps the boundary. A `post` across projects is accepted only from `dev/main` to
a project's `main` or back up. Anything else is refused with `cross-project-not-allowed`
(exit 2) before anything is written. Notes already in the store stay readable. When a
project has no `main` of its own, dev main's window stands in: it sets a card there as
`main`, and that project's lanes address it as usual. Your words reach a lane in two
verbatim hops, dev main to the project's main to the lane. The full rule is in the
[protocol's Topology section](docs/protocol.md#topology).

### Shutting a project down

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/shutdown-all-dark.svg">
  <img alt="lane-close --all asks every lane except the shipper to close itself; each hands its work to the shipper. The invoking window closes itself next unless it is the shipper. The shipper closes last and ships everything once. If any lane is still open when the watch ends, the shipper stays open and a later re-run finishes." src="docs/diagrams/shutdown-all-light.svg">
</picture>

## What's inside

| Part | What it is |
|---|---|
| `passing-notes` CLI | `post`, `inbox`, `read`, `ack`, `card set`/`show` (with `--live`), the read-only `status` table, `wake bind`/`send`/`show`, `hook stop`/`install`, and the resource queue verbs `reserve`, `release`, `queue show`, `queue config`, `queue move` and `queue check`. Python standard library only. See the [CLI reference](docs/cli.md). |
| [Protocol v1](docs/protocol.md) | The file format: one immutable file per note, separate acks, one card per lane, one turn order per shared resource, size limits. Lanes may still write it by hand. |
| [Lane rules](docs/lane-rules.md) | The established rules projects adopt: session start, inbox moments, doorbells, the relay for your decisions, one shipper, open/close/handoff. A summary is in [usage](docs/usage.md#the-rules-in-brief). |
| Lane skills | `lane-open`, `lane-close` (with `--all`), `lane-handoff`, the read-only `lane-status` (`--brief` for the compact coordinator view) and `coordinator-handover` (moves the coordinator seat to another window), for Claude Code and Codex. The sources are in [`skills/`](skills/). |
| [`tools/skills_install.py`](tools/skills_install.py) | Builds and installs the lane skills in Skill Mesh's style, with a SHA-256 ledger. |
| [`tests/cross_host/`](tests/cross_host/) | An opt-in smoke run with real headless Claude and Codex sessions. |

Which command to use for which job: [Pick your entry point](docs/usage.md#pick-your-entry-point).

## Boundaries

- Reading a note and acknowledging it are separate actions.
- Acknowledgement means receipt, not agreement or permission to execute.
- No background polling. The one exception to "no wakeups" is the content-free
  doorbell, which reaches idle bound Claude lanes or queues to bound Codex threads.
- Canonical project plans remain authoritative. Notes link to sources and revisions.
- The CLI launches no agents. Only the `lane-open` skill opens a window, and only
  when asked.
- No dashboard, network server or execution queue. The resource queue (`reserve`,
  `release`, `queue ...`) only orders turns on a shared resource: it executes
  nothing, assigns no work, and never reads or touches a project's own lock files.

Related: [find-again](https://github.com/aberson/find-again) for searching your own notes
and docs.
