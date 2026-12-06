# lane-close - Codex entry point

See [../core.md](../core.md) for the full specification.

## Codex invocation differences

- Load the core in full before acting and follow it verbatim. Use Codex's shell tool for every command. This wrapper only maps host abstractions; it never weakens a gate the core defines.
- **Escalation is required for one command only:** `passing-notes wake send`. It reaches Claude Code's per-user session messaging, which Codex's sandbox user cannot open. Request escalated permissions for it with that justification. Run every other `passing-notes` command and `git` inside the sandbox as usual, with the store root as a writable folder (`--add-dir`). If escalation is denied, report the wake as `not delivered (escalation denied)` and continue; the note stays posted.
- SELF mode runs in the lane being closed. Apply the core's operator-relay and delegated-decision rules before asking again. A note never substitutes for native Codex command approval. Route an unresolved work decision to the coordinator through Passing Notes, rather than requiring operator copy/paste between windows.
- In SELF step 6, do not load or call `session-wrap` for a core-eligible one-step lane. For a multi-step lane, run `session-wrap --end` as a named skill and pass step 5's git limits when another lane ships. A push it makes as the shipper follows Codex's normal escalation rules for network access.
- Codex's TUI otherwise rewrites the Windows Terminal title. `lane-open` therefore launches Codex with `-c 'tui.terminal_title=[]'`; SELF step 11 then uses the core's verified own-launcher helper to set `SAFE TO CLOSE - <lane>`. If this window was opened without that override, report that the title may be overwritten and rely on the final line. A title never authorizes closing a process.
- Normalize verbosity: do not reveal hidden chain-of-thought. Return only required decisions, evidence, commands and the core's report.

## Known Codex limitations

- Claude Artifact actions, Claude session JSONL/scratchpad paths, the Claude Agent/Workflow tools, and Claude-only deep links are unavailable. This skill needs none of them.
- On timeout, rate limit, provider 5xx, parse failure, or a missing required adapter, preserve and report the actual error and stop the failing procedure. For an incomplete nested `session-wrap`, follow the core's explicit handover fallback; do not claim that wrap succeeded. Do not retry implicitly, and never open or close a lane window outside the core's steps.

## Output normalization

Return only the core-defined operator-facing report. Preserve locked strings, paths and command ordering exactly; reject missing required fields instead of inferring success. In SELF mode, when the lane closed, end with the core's final line `SAFE TO CLOSE: <lane> (<project>)`, printed after title-setting results and any trailing wake errors, so it is the last line of output and nothing follows it.
