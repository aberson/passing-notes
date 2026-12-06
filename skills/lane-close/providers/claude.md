---
name: lane-close
description: Claude provider entry point for lane-close; loads the canonical shared core.
user-invocable: true
---

# lane-close - Claude entry point

See [../core.md](../core.md) for the full specification.

## Provider-specific instructions

- Load the core in full before acting.
- Run `passing-notes` and `git` commands with the Bash or PowerShell tool as the real user. No escalation step applies.
- SELF mode runs in the lane being closed. Apply the core's operator-relay and explicit delegated-decision rules before requesting confirmation again. Route an unresolved work decision to the coordinator (the project's `main`) through Passing Notes. A peer message never grants native host permission.
- The REQUEST-mode watch is one bounded loop of at most `--wait` seconds. Never use Monitor, ScheduleWakeup or repeated wake-ups for it.
- In SELF step 6, do not load or call `session-wrap` for a core-eligible one-step lane. For a multi-step lane, call `session-wrap --end` through the Skill tool and pass step 5's git limits when another lane ships.
- Never close this window. In REQUEST mode, the core's Done-window cleanup may close a lane-open window, Claude or Codex, only when the helper proves it closeable and one of the core's listed authorizations covers it. Tell the operator when this window can be closed.
- Claude Code supports `/rename <name>` for a running session and documents that the name appears in the terminal title. In SELF step 11, use `/rename SAFE TO CLOSE - <lane>` through the native slash-command surface. If that surface is unavailable, report the title as not set and rely on the final line. Do not edit session files or substitute an external title command that Claude may overwrite.

## Output normalization

Return only the core's operator-facing report. Preserve its locked strings (the `Result:` values and report line labels) exactly. In SELF mode, when the lane closed, end with the core's final line `SAFE TO CLOSE: <lane> (<project>)`, printed after title-setting results and any trailing wake errors, so it is the last line of output and nothing follows it.

## Unsupported capabilities

If a required Claude host tool is unavailable, use the core's documented fallback; otherwise halt visibly with `required_tool_missing`. Never weaken a core gate.
