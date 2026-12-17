"""The lane-open skill package and its launcher script (dry runs only; no window opens)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from passing_notes import protocol

SKILL = Path(__file__).resolve().parents[1] / "skills" / "lane-open"
SCRIPT = SKILL / "scripts" / "open-lane.ps1"
POWERSHELL = shutil.which("powershell") or shutil.which("powershell.exe")

needs_powershell = pytest.mark.skipif(
    os.name != "nt" or POWERSHELL is None, reason="the launcher is Windows PowerShell"
)


def run_script(
    tmp_path: Path,
    *args: str,
    prompt: str = "You are lane x.\n",
    store_root: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text(prompt, encoding="utf-8")
    store = store_root or tmp_path / "store"
    store.mkdir(exist_ok=True)
    argv = [
        str(POWERSHELL), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
        "-WorkingDirectory", str(tmp_path), "-PromptFile", str(prompt_file),
        "-StateRoot", str(tmp_path / "state"), "-StoreRoot", str(store),
        *args,
    ]  # fmt: skip
    done = subprocess.run(
        argv, capture_output=True, text=True, timeout=60, check=False, env=env
    )
    return done.returncode, json.loads(done.stdout.strip().splitlines()[-1])


@needs_powershell
def test_claude_lane_is_an_independent_visible_window(tmp_path: Path) -> None:
    code, out = run_script(
        tmp_path, "-Project", "example-project", "-Lane", "api-client", "-HostName", "claude",
        "-Model", "opus", "-Effort", "medium", "-Title", "example - API client lane", "-DryRun",
    )  # fmt: skip
    assert code == 0
    assert out["launched"] is False and out["dry_run"] is True
    text = out["launcher_text"]
    # The caller's session markers are removed; configuration variables stay.
    assert "$_.Name -like 'CLAUDE*' -and $_.Name -ne 'CLAUDE_CONFIG_DIR'" in text
    assert "$_.Name -like 'CODEX_*' -and $_.Name -ne 'CODEX_HOME'" in text
    assert "if ($env:TERM -eq 'dumb') { Remove-Item Env:TERM }" in text
    assert (
        "& claude -n 'example - API client lane' --model 'opus' --effort 'medium' $prompt" in text
    )
    for forbidden in ("--bg", "--background", "dangerously", "bypassPermissions", "-p "):
        assert forbidden not in text
    assert not (tmp_path / "state").exists()  # a dry run writes nothing


@needs_powershell
def test_codex_lane_gets_the_store_and_stable_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COMPUTERNAME", "SYNTHETIC-HOST")
    code, out = run_script(
        tmp_path, "-Project", "example-project", "-Lane", "api-client", "-HostName", "codex",
        "-Model", "gpt-6-astra", "-Effort", "high", "-DryRun",
    )  # fmt: skip
    assert code == 0
    text = out["launcher_text"]
    assert f"--add-dir '{tmp_path / 'store'}'" in text
    assert "-c 'tui.terminal_title=[]'" in text
    assert "-c 'project_doc_max_bytes=131072'" in text
    assert "-m 'gpt-6-astra' -c 'model_reasoning_effort=high' $prompt" in text
    assert "exec" not in text and "dangerously" not in text
    assert out["title"] == "api-client (example-project) - SYNTHETIC-HOST"
    assert "$Host.UI.RawUI.WindowTitle = 'api-client (example-project) - SYNTHETIC-HOST'" in text
    assert text.index("$Host.UI.RawUI.WindowTitle =") < text.index("& codex -C ")
    assert text.count("-c 'tui.terminal_title=[]'") == 1


@needs_powershell
def test_double_quotes_in_the_prompt_are_reported(tmp_path: Path) -> None:
    code, out = run_script(
        tmp_path, "-Project", "p", "-Lane", "l", "-HostName", "claude", "-DryRun",
        prompt='Say "hi".\n',
    )  # fmt: skip
    assert code == 0
    assert out["double_quotes_replaced"] is True


@needs_powershell
@pytest.mark.parametrize(
    ("args", "reason"),
    [
        (["-Project", "Bad_Id", "-Lane", "l"], "project id"),
        (["-Project", "p", "-Lane", "all"], "lane id"),
        (["-Project", "p", "-Lane", "l", "-Title", 'a "quoted" title'], "title"),
        (["-Project", "p", "-Lane", "l", "-Model", "opus; rm"], "model"),
    ],
)
def test_bad_arguments_launch_nothing(tmp_path: Path, args: list[str], reason: str) -> None:
    code, out = run_script(tmp_path, *args, "-HostName", "claude")
    assert code == 2
    assert out["launched"] is False and reason in out["error"]
    assert not (tmp_path / "state").exists()


@needs_powershell
@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize("model", ["fable", "Fable", "claude-fable-5-2"])
def test_a_fable_model_is_refused_before_anything_is_written(
    tmp_path: Path, host: str, model: str
) -> None:
    """Step 36: a Fable alias or full id gets exit 2, one JSON line naming the rule, no
    launch command, no planned or written launch record, on either host."""
    code, out = run_script(
        tmp_path, "-Project", "p", "-Lane", "l", "-HostName", host, "-Model", model, "-DryRun",
    )  # fmt: skip
    assert code == 2
    assert set(out) == {"launched", "error"} and out["launched"] is False
    error = out["error"]
    assert all(ord(c) < 128 for c in error)
    assert "no lane runs on or calls the Fable model" in error
    assert "lane rules, section 4" in error
    assert "Planning windows on Fable are opened by the operator" in error
    assert not (tmp_path / "state").exists()


@needs_powershell
def test_a_real_fable_run_is_refused_before_the_codex_probe(tmp_path: Path) -> None:
    """Step 36 without -DryRun: with no Python on PATH the Codex preflight would fail
    with its own error, so the Fable error proves the refusal comes before the probe and
    before the launcher, prompt copy and launch record (nothing under the state root)."""
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("You are lane x.\n", encoding="utf-8")
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    argv = [
        str(POWERSHELL), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
        "-WorkingDirectory", str(tmp_path), "-PromptFile", str(prompt_file),
        "-StateRoot", str(tmp_path / "state"), "-StoreRoot", str(tmp_path / "store"),
        "-Project", "p", "-Lane", "l", "-HostName", "codex", "-Model", "gpt-FaBlE",
    ]  # fmt: skip
    env = {**os.environ, "PATH": str(system32)}
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False, env=env)
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert done.returncode == 2
    assert out == {"launched": False, "error": out["error"]}
    assert "no lane runs on or calls the Fable model" in out["error"]
    assert not (tmp_path / "state").exists()


@needs_powershell
@pytest.mark.parametrize("model", ["default", "Default", "DEFAULT", "best", "Best"])
def test_a_claude_lane_refuses_the_account_default_aliases(tmp_path: Path, model: str) -> None:
    """Bundle A follow-up A1: on the Claude host 'default' and 'best' (any case) hand the
    lane to the account's own default, which can be Fable, so they are refused like Fable:
    exit 2, one ASCII JSON line naming the rule, nothing planned or written."""
    code, out = run_script(
        tmp_path, "-Project", "p", "-Lane", "l", "-HostName", "claude", "-Model", model,
        "-DryRun",
    )  # fmt: skip
    assert code == 2
    assert set(out) == {"launched", "error"} and out["launched"] is False
    error = out["error"]
    assert all(ord(c) < 128 for c in error)
    assert f"model '{model}' is the Claude account's own default, which can be Fable" in error
    assert "no lane runs on or calls the Fable model" in error
    assert "lane rules, section 4" in error
    assert "Omit -Model for opus" in error
    assert not (tmp_path / "state").exists()


@needs_powershell
def test_a_real_claude_default_run_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    """A1 without -DryRun: the refusal comes before the launcher, prompt copy, launch
    record and Start-Process, so the state root stays empty. The working directory does
    not exist, so a regressed guard fails on that check (and this test's message
    assertion) instead of opening a real Claude window."""
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("You are lane x.\n", encoding="utf-8")
    argv = [
        str(POWERSHELL), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
        "-WorkingDirectory", str(tmp_path / "missing"), "-PromptFile", str(prompt_file),
        "-StateRoot", str(tmp_path / "state"), "-StoreRoot", str(tmp_path / "store"),
        "-Project", "p", "-Lane", "l", "-HostName", "claude", "-Model", "dEfAuLt",
    ]  # fmt: skip
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert done.returncode == 2
    assert out == {"launched": False, "error": out["error"]}
    assert "the Claude account's own default" in out["error"]
    assert not (tmp_path / "state").exists()


@needs_powershell
@pytest.mark.parametrize("model", ["opus", "sonnet", "claude-opus-5-5", "defaults", "bestest"])
def test_a_claude_lane_with_a_named_model_passes_it_through(tmp_path: Path, model: str) -> None:
    """A1 matches the whole token only: named models, and tokens that merely contain
    'default' or 'best', still pass through unchanged."""
    code, out = run_script(
        tmp_path, "-Project", "p", "-Lane", "l", "-HostName", "claude", "-Title", "t",
        "-Model", model, "-DryRun",
    )  # fmt: skip
    assert code == 0
    assert f"& claude -n 't' --model '{model}' $prompt" in out["launcher_text"]


@needs_powershell
def test_the_codex_host_is_unchanged_by_the_claude_default_refusal(tmp_path: Path) -> None:
    """A1 is scoped to the Claude host: Codex has no account-default path to Fable, so
    its -m token is passed through as before."""
    code, out = run_script(
        tmp_path, "-Project", "p", "-Lane", "l", "-HostName", "codex", "-Model", "default",
        "-DryRun",
    )  # fmt: skip
    assert code == 0
    assert " -m 'default' " in out["launcher_text"].splitlines()[-1]


@needs_powershell
def test_a_claude_lane_with_no_model_gets_opus(tmp_path: Path) -> None:
    code, out = run_script(
        tmp_path, "-Project", "p", "-Lane", "l", "-HostName", "claude", "-Title", "t", "-DryRun",
    )  # fmt: skip
    assert code == 0
    assert "& claude -n 't' --model 'opus' $prompt" in out["launcher_text"]


@needs_powershell
def test_a_codex_lane_with_no_model_passes_no_model(tmp_path: Path) -> None:
    code, out = run_script(
        tmp_path, "-Project", "p", "-Lane", "l", "-HostName", "codex", "-DryRun",
    )  # fmt: skip
    assert code == 0
    command = out["launcher_text"].splitlines()[-1]
    assert command.startswith("& codex -C ")
    assert " -m " not in command
    assert "-c 'tui.terminal_title=[]' -c 'project_doc_max_bytes=131072' $prompt" in command


def test_script_is_ascii_only() -> None:
    # Windows PowerShell 5.1 reads a no-BOM script as ANSI; non-ASCII can corrupt parsing.
    assert all(b < 128 for b in SCRIPT.read_bytes())


SKILLS_ROOT = SKILL.parent
LANE_SKILLS = ("lane-open", "lane-close", "lane-handoff", "lane-status")


@pytest.mark.parametrize("name", LANE_SKILLS)
def test_package_matches_its_skill_mesh_entry(name: str) -> None:
    skill = SKILLS_ROOT / name
    entry = json.loads((skill / "skill-mesh-entry.json").read_text(encoding="utf-8"))
    assert entry["name"] == name
    assert set(entry["providers"]) == {"claude", "codex", "gpt"}
    prefix = f"skills/{name}/"
    for rel in [entry["core"], *entry["providers"].values()]:
        assert rel.startswith(prefix)
        assert (skill / rel.removeprefix(prefix)).is_file(), rel
    for provider in entry["providers"].values():
        text = (skill / provider.removeprefix(prefix)).read_text(encoding="utf-8")
        assert "[../core.md](../core.md)" in text
    claude = (skill / "providers" / "claude.md").read_text(encoding="utf-8")
    assert claude.startswith(f"---\nname: {name}\n")
    for asset in entry["support_assets"]:
        assert asset["source"].startswith(f"passing-notes/{prefix}")
        assert (SKILLS_ROOT.parent / asset["source"].removeprefix("passing-notes/")).exists()


@pytest.mark.parametrize("name", LANE_SKILLS)
def test_skill_commands_use_real_protocol_values(name: str) -> None:
    """Every --kind, --needs, --state and --host value a skill core uses is one the CLI accepts."""
    text = (SKILLS_ROOT / name / "core.md").read_text(encoding="utf-8")
    checks = {
        "--kind": protocol.KINDS,
        "--needs": protocol.NEEDS,
        "--state": protocol.CARD_STATES,
    }
    for flag, allowed in checks.items():
        for value in re.findall(rf"{flag} ([a-z-]+)", text):
            assert value in allowed, f"{name}: {flag} {value}"


def test_handoff_composes_close_and_open() -> None:
    text = (SKILLS_ROOT / "lane-handoff" / "core.md").read_text(encoding="utf-8")
    assert "`lane-close`" in text and "`lane-open`" in text
    assert "support script" in text


def test_out_of_sample_fixes_stay_in_the_skills() -> None:
    """Regressions found in the 2026-11-13 run on real lanes."""
    handoff = (SKILLS_ROOT / "lane-handoff" / "core.md").read_text(encoding="utf-8")
    close = (SKILLS_ROOT / "lane-close" / "core.md").read_text(encoding="utf-8")
    # A lane with no card can still be open.
    assert "missing card does not mean closed" in handoff
    assert "A missing card is not closed" in close
    # The successor never reuses an old lane's id (self-acks are impossible).
    assert "must differ from every old lane's id" in handoff
    # Late handovers are rung, not left in the inbox.
    assert "Ring for late handovers" in handoff
    # The close reply carries the full SELF report line.
    assert "this run's `SELF:` report line, verbatim" in close
    # --all closes the shipper last, and never while lanes are still open.
    assert "## ALL mode" in close and "Close the shipper, last" in close
    assert "do not close the shipper" in close


def test_closing_and_handing_off_leave_the_resource_queues() -> None:
    """D34: a closing lane releases or leaves each queue; a handoff lists its entries."""
    close = (SKILLS_ROOT / "lane-close" / "core.md").read_text(encoding="utf-8")
    holds = next(line for line in close.splitlines() if "leave every resource queue" in line)
    assert "passing-notes queue show --project <P>" in holds
    assert "passing-notes release <resource> --project <P> --lane <lane>" in holds
    assert "passing-notes reserve <resource> --project <P> --lane <lane> --cancel" in holds
    assert "under Holds" in holds
    assert "(queues: <released r, left r | none>)" in close  # the SELF report line
    handoff = (SKILLS_ROOT / "lane-handoff" / "core.md").read_text(encoding="utf-8")
    assert "passing-notes queue show --project <P>" in handoff
    assert "its queue entries from step 1" in handoff


KEY_RE = re.compile(r"(?:--idempotency-key |idempotency key `)(lane-(?:[a-z-]|<[^>]+>)+)")


def test_lane_note_keys_are_per_run_not_per_date() -> None:
    """A date key collided on 2026-11-17: a lane parked, reopened and closed the same
    UTC date had its close handover silently not written ("already posted")."""
    keys = {
        name: KEY_RE.findall((SKILLS_ROOT / name / "core.md").read_text(encoding="utf-8"))
        for name in LANE_SKILLS
    }
    assert keys["lane-close"] == [
        "lane-close-<lane>-<close stamp>",
        "lane-close-ship-<lane>-<close stamp>",
        "lane-close-request-<lane>-<request stamp>",
    ]
    assert keys["lane-open"] == ["lane-open-<lane>-<open stamp>"]
    assert keys["lane-handoff"] == [] and keys["lane-status"] == []  # they post through these
    close = (SKILLS_ROOT / "lane-close" / "core.md").read_text(encoding="utf-8")
    opener = (SKILLS_ROOT / "lane-open" / "core.md").read_text(encoding="utf-8")
    # Each stamp is the card time read before this run writes the card.
    assert "this run's **close stamp**: the card's `updated_utc`" in close
    assert "The **request stamp** is that card's `updated_utc`" in close
    assert "The **open stamp** is the `updated_utc` of the card pre-check 2 read" in opener
    # A finished close that is retried posts nothing.
    assert "this close already ran: report `Result: ALREADY CLOSED`" in close


def test_lane_open_brief_carries_the_how_to_work_line() -> None:
    text = (SKILLS_ROOT / "lane-open" / "core.md").read_text(encoding="utf-8")
    assert (
        "start each item with /user-build-route; compile/test before hand-off; "
        "every finished item gets its own handoff"
    ) in text
    assert (
        "Immediately before launching any build, test or independent review gate, "
        "rerun passing-notes inbox after preflight"
    ) in text


def test_codex_lane_registration_and_close_preserve_the_window_identity() -> None:
    opened = (SKILLS_ROOT / "lane-open" / "core.md").read_text(encoding="utf-8")
    closed = (SKILLS_ROOT / "lane-close" / "core.md").read_text(encoding="utf-8")
    register = "card set --project <P> --lane <lane> --host codex --window $env:CODEX_THREAD_ID"
    assert register in opened
    assert "--host codex --window $env:CODEX_THREAD_ID" in closed


NEXT_STEP_RULE = (
    "A next-step block is for the operator only when you are blocked on them. "
    "When the next step is already authorized (by the brief, an operator-said relay "
    "or a coordinator-decision), run it yourself in the same turn; post a handoff "
    "when it is done."
)


def test_lane_open_brief_and_lane_rules_carry_the_next_step_rule() -> None:
    """The opening prompt carries the next-step rule as an exact line beside the
    how-to-work line, and the lane rules word it the same way."""
    text = (SKILL / "core.md").read_text(encoding="utf-8")
    prompt = text.split("### 3. Opening prompt", 1)[1].split("### 4.", 1)[0]
    how_to_work = next(line for line in prompt.splitlines() if line.startswith("7. How to work"))
    rule_line = next(line for line in prompt.splitlines() if line.startswith("8. "))
    assert f"this exact line beside it: `{NEXT_STEP_RULE}`" in rule_line
    assert "/user-build-route" in how_to_work and NEXT_STEP_RULE not in how_to_work
    rules_path = SKILL.parents[1] / "docs" / "lane-rules.md"
    rules = " ".join(rules_path.read_text(encoding="utf-8").split())
    section = rules.split("## 6. Opening, closing and handing off lanes", 1)[1].split("## 7.")[0]
    assert NEXT_STEP_RULE in section and rules.count(NEXT_STEP_RULE) == 1


SAFE_LINE = "SAFE TO CLOSE THIS WINDOW - lane <lane> closed, handover <id>"


def test_lane_close_self_mode_ends_with_the_safe_to_close_line() -> None:
    close = SKILLS_ROOT / "lane-close"
    core = (close / "core.md").read_text(encoding="utf-8")
    assert f"```text\n{SAFE_LINE}\n```" in core
    assert "after everything else, including any wake errors" in core
    for provider in ("claude", "codex", "gpt"):
        text = (close / "providers" / f"{provider}.md").read_text(encoding="utf-8")
        assert SAFE_LINE in text and "after any trailing wake errors" in text, provider


@needs_powershell
def test_explicit_workspace_write_preserves_approval_policy(tmp_path: Path) -> None:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    code, out = run_script(
        tmp_path,
        "-Project",
        "example-project",
        "-Lane",
        "repair",
        "-HostName",
        "codex",
        "-WorkspaceWrite",
        "-DryRun",
    )
    assert code == 0
    text = out["launcher_text"]
    assert "--sandbox workspace-write" in text
    assert "--add-dir" in text
    assert "--ask-for-approval" not in text
    assert "-c 'tui.terminal_title=[]'" in text
    assert "dangerously" not in text
    assert "danger-full-access" not in text


@needs_powershell
def test_workspace_write_with_never_is_invocation_only_and_not_full_access(tmp_path: Path) -> None:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    code, out = run_script(
        tmp_path,
        "-Project", "example-project", "-Lane", "builder", "-HostName", "codex",
        "-WorkspaceWrite", "-ApprovalMode", "never", "-DryRun",
    )
    assert code == 0
    text = out["launcher_text"]
    assert "--sandbox workspace-write --ask-for-approval never" in text
    assert "danger-full-access" not in text
    assert "codex exec" not in text
    assert "project_doc_max_bytes=131072" in text


@needs_powershell
def test_never_without_workspace_write_is_rejected(tmp_path: Path) -> None:
    code, out = run_script(
        tmp_path,
        "-Project", "p", "-Lane", "builder", "-HostName", "codex",
        "-ApprovalMode", "never", "-DryRun",
    )
    assert code == 2
    assert "requires WorkspaceWrite" in out["error"]


@needs_powershell
def test_linked_worktree_adds_only_common_git_metadata_root(tmp_path: Path) -> None:
    main = tmp_path / "main"
    linked = tmp_path / "linked"
    main.mkdir()
    subprocess.run(["git", "init", str(main)], check=True, capture_output=True)
    (main / "seed.txt").write_text("seed\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(main), "add", "seed.txt"], check=True)
    subprocess.run(
        ["git", "-C", str(main), "-c", "user.name=Synthetic", "-c",
         "user.email=synthetic@example.invalid", "commit", "-m", "seed"],
        check=True, capture_output=True,
    )
    subprocess.run(["git", "-C", str(main), "worktree", "add", str(linked)], check=True, capture_output=True)
    code, out = run_script(
        linked,
        "-Project", "p", "-Lane", "builder", "-HostName", "codex",
        "-WorkspaceWrite", "-ApprovalMode", "never", "-DryRun",
    )
    assert code == 0
    text = out["launcher_text"]
    common = str((main / ".git").resolve())
    assert f"--add-dir '{common}'" in text
    assert f"--add-dir '{main.resolve()}'" not in text
    assert text.count("--add-dir") == 2  # private store plus common Git metadata
    assert out["git_metadata_root"] == common
    (linked / "builder.txt").write_text("builder\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(linked), "add", "builder.txt"], check=True)
    subprocess.run(
        ["git", "-C", str(linked), "-c", "user.name=Synthetic", "-c",
         "user.email=synthetic@example.invalid", "commit", "-m", "builder"],
        check=True, capture_output=True,
    )
    assert subprocess.run(
        ["git", "-C", str(linked), "status", "--porcelain", "--", "builder.txt"],
        check=True, capture_output=True, text=True,
    ).stdout == ""


@needs_powershell
def test_workspace_write_rejects_filesystem_root(tmp_path: Path) -> None:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    code, out = run_script(
        tmp_path,
        "-Project", "p", "-Lane", "builder", "-HostName", "codex",
        "-WorkspaceWrite", "-ApprovalMode", "never", "-DryRun",
        store_root=Path(tmp_path.anchor),
    )
    assert code == 2
    assert "filesystem root" in out["error"]


@needs_powershell
def test_workspace_write_rejects_reparse_root(tmp_path: Path) -> None:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    target = tmp_path / "store-target"
    target.mkdir()
    junction = tmp_path / "store-junction"
    made = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(target)],
        capture_output=True, text=True,
    )
    if made.returncode != 0:
        pytest.skip(f"junction unavailable: {made.stderr or made.stdout}")
    code, out = run_script(
        tmp_path,
        "-Project", "p", "-Lane", "builder", "-HostName", "codex",
        "-WorkspaceWrite", "-ApprovalMode", "never", "-DryRun",
        store_root=junction,
    )
    assert code == 2
    assert "reparse point" in out["error"]


@needs_powershell
def test_preflight_receives_overrides_and_rejects_missing_returned_root(tmp_path: Path) -> None:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    argv_file = tmp_path / "preflight-argv.txt"
    fake_python = fake_bin / "python.cmd"
    fake_python.write_text(
        "@echo off\n"
        f'echo %* > "{argv_file}"\n'
        'echo {"workspace_trust":"trusted","sandbox_mode":"workspace-write",'
        '"approval_policy":"never","approvals_reviewer":"host-default (unverified)",'
        '"permission_profile":null,"writable_roots":[],"project_doc_max_bytes":131072}\n'
        "exit /b 0\n",
        encoding="ascii",
    )
    env = {**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"]}
    code, out = run_script(
        tmp_path,
        "-Project", "p", "-Lane", "builder", "-HostName", "codex",
        "-WorkspaceWrite", "-ApprovalMode", "never",
        env=env,
    )
    assert code == 2
    assert "did not preserve writable root" in out["error"]
    assert not (tmp_path / "state").exists()
    argv = argv_file.read_text(encoding="ascii")
    assert "sandbox_mode=workspace-write" in argv
    assert "approval_policy=never" in argv
    assert "project_doc_max_bytes=131072" in argv
    assert "sandbox_workspace_write.writable_roots=" in argv


@needs_powershell
def test_workspace_write_rejected_for_claude(tmp_path: Path) -> None:
    code, out = run_script(
        tmp_path,
        "-Project",
        "example-project",
        "-Lane",
        "repair",
        "-HostName",
        "claude",
        "-WorkspaceWrite",
        "-DryRun",
    )
    assert code == 2
    assert "only to codex" in out["error"]
    assert not (tmp_path / "state").exists()


@needs_powershell
def test_explicit_trust_and_auto_review_are_reported(tmp_path: Path) -> None:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    code, out = run_script(
        tmp_path,
        "-Project",
        "p",
        "-Lane",
        "test-lane",
        "-HostName",
        "codex",
        "-WorkspaceWrite",
        "-TrustWorkspace",
        "-ApprovalMode",
        "auto-review",
        "-DryRun",
    )
    assert code == 0
    assert "--approve-for-me" in out["launcher_text"]
    assert "--sandbox" not in out["launcher_text"]
    assert "trust_level = ''trusted''" in out["launcher_text"]
    assert "dangerously" not in out["launcher_text"]
    assert out["preflight"]["explicit_trust"] is True
    assert out["preflight"]["state"] == "not run (dry run)"


@needs_powershell
def test_explicit_full_access_launch(tmp_path: Path) -> None:
    code, out = run_script(
        tmp_path,
        "-Project",
        "p",
        "-Lane",
        "worker",
        "-HostName",
        "codex",
        "-ApprovalMode",
        "full-access",
        "-DryRun",
    )
    assert code == 0
    assert "--sandbox danger-full-access --ask-for-approval never" in out["launcher_text"]
    assert "on-request" not in out["launcher_text"]
    code, out = run_script(
        tmp_path,
        "-Project",
        "p",
        "-Lane",
        "worker",
        "-HostName",
        "codex",
        "-ApprovalMode",
        "full-access",
        "-WorkspaceWrite",
        "-DryRun",
    )
    assert code == 2 and "conflicts" in out["error"]


def _close_helper() -> Any:
    """The lane-close helper, for the launch record shape it reads (one owner of the keys)."""
    path = SKILLS_ROOT / "lane-close" / "scripts" / "close_done_window.py"
    spec = importlib.util.spec_from_file_location("close_done_window_for_lane_open", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


@needs_powershell
@pytest.mark.parametrize("host", ["claude", "codex"])
def test_dry_run_plans_the_launch_record_next_to_the_launcher(tmp_path: Path, host: str) -> None:
    code, out = run_script(
        tmp_path, "-Project", "example-project", "-Lane", "api-client", "-HostName", host,
        "-Title", "example - API client lane", "-DryRun",
    )  # fmt: skip
    assert code == 0
    keys = list(out)
    assert keys.index("launch_record") == keys.index("launcher") + 1
    assert out["launch_record"] == out["launcher"] + ".launch.json"
    helper = _close_helper()
    assert Path(out["launch_record"]) == helper.launch_record_path(Path(out["launcher"]))
    plan = out["launch_record_plan"]
    assert tuple(plan) == helper.LAUNCH_RECORD_KEYS
    assert plan == {
        "schema": helper.LAUNCH_RECORD_SCHEMA,
        "pid": None,
        "created_utc": None,
        "host": host,
        "project": "example-project",
        "lane": "api-client",
        "title": "example - API client lane",
        "launcher": out["launcher"],
        "close_policy": "operator",
    }
    assert out["close_policy"] == "operator"
    assert not (tmp_path / "state").exists()  # a dry run writes nothing


@needs_powershell
def test_local_close_policy_is_explicit_in_launch_record(tmp_path: Path) -> None:
    code, out = run_script(
        tmp_path,
        "-Project",
        "example-project",
        "-Lane",
        "local-check",
        "-HostName",
        "codex",
        "-ClosePolicy",
        "local",
        "-DryRun",
    )
    assert code == 0
    assert out["close_policy"] == "local"
    assert out["launch_record_plan"]["close_policy"] == "local"


def test_launch_record_is_written_once_right_after_start_process() -> None:
    text = SCRIPT.read_text(encoding="ascii")
    start = text.index("$proc = Start-Process ")
    write = text.index("[System.IO.File]::WriteAllText($launchRecord, ")
    assert start < write and text.count("WriteAllText($launchRecord") == 1
    assert "ToString('yyyy-MM-ddTHH:mm:ssZ'" in text[start:write]
    assert "New-LaunchRecord ([int]$proc.Id) $created" in text[start:write]
