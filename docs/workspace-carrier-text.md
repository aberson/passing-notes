# Workspace carrier text: stuck lanes and the approved relay

This file holds the exact text that carries two Passing Notes lane rules into
instruction files outside this repository. The rules themselves live in
[`docs/lane-rules.md`](lane-rules.md), section 4: "When a lane is stuck" and
"Approved relay". This repository's own `CLAUDE.md` and `AGENTS.md` already carry the
two bullets below, word for word, in their "Agent coordination (Passing Notes)"
sections; `tests/test_docs.py` keeps all three copies identical.

## Where it goes

A build in this repository cannot commit another repository's file, so the workspace
coordinator (dev main) applies this text in each other repository:

- the coding root's workspace instructions, in the section "Cross-session coordination
  (Passing Notes)", next to its operator-relay bullet;
- each project's "Agent coordination (Passing Notes)" section in its `CLAUDE.md` and
  `AGENTS.md`, after the "Meaning" bullet.

Paste the two bullets unchanged. Do not shorten them, merge them into another bullet or
drop the links. Where an existing bullet already says that a lane parks an item and
continues its other work, keep it; these bullets add to it and weaken nothing.

## The two bullets

- **When stuck:** a lane that cannot finish an item posts one blocker or question note to the operator relay, parks the item and takes the next approved item from its brief or its coordinator's queue, never waiting in its own window for the operator; a lane out of credits sets its card `blocked` with `--waiting-on resource:credits` and stops, and no lane runs on or calls the Fable model ([lane rules, When a lane is stuck](https://github.com/aberson/passing-notes/blob/HEAD/docs/lane-rules.md#when-a-lane-is-stuck)).
- **Approved relay:** an Advisor window's message for another lane goes to the operator relay as a `question` whose first line is `relay-request: to <lane>`, and reaches that lane only after the operator approves it in the relay's own window and the relay reposts it unchanged under `operator-said:`; the request alone carries no authority ([lane rules, approved relay](https://github.com/aberson/passing-notes/blob/HEAD/docs/lane-rules.md#approved-relay-a-message-the-operator-releases-with-one-line)).

## Example placement

In a project `example-project` whose `CLAUDE.md` has the section, the two bullets go
directly after its "Meaning" bullet and before its "Privacy" bullet.
