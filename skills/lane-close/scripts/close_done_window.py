"""Inspect and close one finished lane-open launcher window (Codex or Claude) on Windows.

This is a lane-close support script, not a generic process killer. Listing is read-only;
closing requires the exact identity returned by a prior listing and rechecks it. A Claude
window also needs its launch record and an idle host session inside the tree (D66).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import ntpath
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

try:
    from passing_notes import protocol, wake
    from passing_notes.store import (
        CARDS_DIR,
        CodedError,
        Store,
        StoreError,
        is_link_or_reparse_point,
    )
except ModuleNotFoundError as exc:
    if exc.name != "passing_notes":
        raise
    # Installed skills run under the default Python, while the CLI lives in a uv tool.
    # Re-executing its interpreter also loads editable installs through their .pth files.
    try:
        result = subprocess.run(
            ["uv", "tool", "dir"], capture_output=True, text=True, timeout=10, check=False
        )
    except OSError as lookup_error:
        raise RuntimeError("cannot locate the installed passing-notes tool") from lookup_error
    if result.returncode or not result.stdout.strip():
        raise RuntimeError("cannot locate the installed passing-notes tool") from exc
    tool_python = Path(result.stdout.strip()) / "passing-notes" / "Scripts" / "python.exe"
    if not tool_python.is_file() or Path(sys.executable).resolve() == tool_python.resolve():
        raise RuntimeError("passing-notes is not installed in the uv tool environment") from exc
    if __name__ != "__main__":
        raise RuntimeError("import this helper with the passing-notes tool environment") from exc
    raise SystemExit(
        subprocess.call([str(tool_python), str(Path(__file__).resolve()), *sys.argv[1:]])
    )


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    name: str
    command: str
    created: str


class Refused(Exception):
    pass


def _windows_args(command: str) -> list[str]:
    if os.name != "nt":
        raise Refused("Windows process inspection is required")
    count = ctypes.c_int()
    parse = ctypes.windll.shell32.CommandLineToArgvW
    parse.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    parse.restype = ctypes.POINTER(ctypes.c_wchar_p)
    pointer = parse(command, ctypes.byref(count))
    if not pointer:
        raise Refused("cannot parse process command line")
    try:
        return [pointer[index] for index in range(count.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(pointer)


def _snapshot() -> list[Process]:
    if os.name != "nt":
        raise Refused("Windows process inspection is required")
    script = (
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
        "$ErrorActionPreference='Stop'; "
        "@(Get-CimInstance Win32_Process | ForEach-Object { "
        "[pscustomobject]@{pid=$_.ProcessId; parent=$_.ParentProcessId; "
        "name=$_.Name; command=$_.CommandLine; "
        "created=$_.CreationDate.ToUniversalTime().ToString('o')} "
        "}) | ConvertTo-Json -Compress -Depth 3"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    if result.returncode or not result.stdout.strip():
        raise Refused("cannot obtain a complete Windows process snapshot")
    try:
        rows = json.loads(result.stdout)
        if isinstance(rows, dict):
            rows = [rows]
        return [
            Process(
                int(row["pid"]),
                int(row["parent"]),
                str(row["name"]),
                str(row["command"] or ""),
                str(row["created"]),
            )
            for row in rows
        ]
    except (ValueError, TypeError, KeyError) as exc:
        raise Refused("invalid Windows process snapshot") from exc


def _utc(value: str) -> datetime:
    try:
        result = datetime.fromisoformat(value)
        if result.tzinfo is None:
            raise ValueError("missing timezone")
        return result.astimezone(UTC)
    except ValueError as exc:
        raise Refused("invalid process or card timestamp") from exc


def _same_path(left: str | Path, right: str | Path) -> bool:
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def _launcher_arg(process: Process) -> str | None:
    if process.name.lower() not in {"powershell.exe", "pwsh.exe"} or not process.command:
        return None
    args = _windows_args(process.command)
    lower = [arg.lower() for arg in args]
    if (
        len(args) != 6
        or "-noexit" not in lower
        or "-executionpolicy" not in lower
        or "-file" not in lower
    ):
        return None
    if lower.index("-executionpolicy") + 1 >= len(args):
        return None
    if lower[lower.index("-executionpolicy") + 1] != "bypass":
        return None
    file_index = lower.index("-file")
    if file_index != len(args) - 2:
        return None
    return args[-1]


def _legacy_launcher_arg(process: Process) -> str | None:
    """Recognize the narrow PowerShell -File shape used by older manual launchers."""
    if process.name.lower() not in {"powershell.exe", "pwsh.exe"} or not process.command:
        return None
    args = _windows_args(process.command)
    lower = [arg.lower() for arg in args]
    if not args or ntpath.basename(args[0]).lower() != process.name.lower():
        return None
    if len(args) < 3 or lower[-2] != "-file":
        return None
    options = lower[1:-2]
    if "-noexit" in options:
        options.remove("-noexit")
    if "-noprofile" in options:
        options.remove("-noprofile")
    if options == ["-executionpolicy", "bypass"] or not options:
        return args[-1]
    return None


_LEGACY_FOLDER = re.compile(r"full-access-\d{8}\Z")
_SESSION_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
_CHECKOUT_LINE = re.compile(r"^Set-Location -LiteralPath '((?:''|[^'])*)'\r?$", re.MULTILINE)
_RESUME_LINE = re.compile(r"^& codex resume '([0-9a-f-]{36})'(?:\s|$)[^\r\n]*\r?$", re.MULTILINE)


def _legacy_assess(
    store: Store,
    state_root: Path,
    project: str,
    lane: str,
    launcher: Path,
    root: Process,
    processes: list[Process],
) -> None:
    """Verify a live legacy Codex session for inventory only; never grant close authority."""
    updated, window = _cards_safe(store, project, lane)
    card = store.load_card(project, lane)
    if card.state != "done" or card.window != window or card.updated_utc != updated:
        raise Refused("legacy card changed during inspection")
    checkout = card.checkout
    if not checkout or not _SESSION_ID.fullmatch(window):
        raise Refused("legacy card lacks an exact checkout or session identity")
    if (
        not launcher.is_absolute()
        or not _LEGACY_FOLDER.fullmatch(launcher.parent.name)
        or not _same_path(launcher.parent.parent, state_root)
        or launcher.name != f"{project}-{lane}.ps1"
        or is_link_or_reparse_point(state_root)
        or is_link_or_reparse_point(launcher.parent)
        or is_link_or_reparse_point(launcher)
        or not launcher.is_file()
        or launcher.stat().st_size > 65536
    ):
        raise Refused("legacy launcher path is missing, linked or unexpected")
    source = launcher.read_text(encoding="utf-8-sig")
    checkouts = _CHECKOUT_LINE.findall(source)
    sessions = _RESUME_LINE.findall(source)
    if (
        len(checkouts) != 1
        or len(sessions) != 1
        or not _same_path(checkouts[0].replace("''", "'"), checkout)
        or sessions[0] != window
    ):
        raise Refused("legacy launcher does not match the done card")
    matches = [
        p for p in processes if (arg := _legacy_launcher_arg(p)) and _same_path(arg, launcher)
    ]
    if len(matches) != 1 or matches[0] != root:
        raise Refused("legacy launcher process is missing or ambiguous")
    by_pid = {p.pid: p for p in processes}
    if len(by_pid) != len(processes):
        raise Refused("ambiguous process snapshot")
    descendants: set[int] = {root.pid}
    for _ in range(16):
        children = {
            p.pid for p in processes if p.parent in descendants and p.pid not in descendants
        }
        if not children:
            break
        descendants.update(children)
        if len(descendants) > 64:
            raise Refused("legacy process tree exceeds inventory limit")
    else:
        raise Refused("legacy process tree exceeds depth limit")
    resume_pattern = re.compile(
        r"(?i)(?:^|\s)resume\s+['\"]?" + re.escape(window) + r"(?:['\"]|\s|$)"
    )

    def ordered_ancestry(candidate: Process) -> bool:
        current = candidate
        seen: set[int] = set()
        while current.pid != root.pid:
            parent = by_pid.get(current.parent)
            if parent is None or parent.pid in seen:
                return False
            if not (_utc(root.created) <= _utc(parent.created) <= _utc(current.created)):
                return False
            seen.add(parent.pid)
            current = parent
        return True

    if not any(
        p.pid != root.pid
        and p.pid in descendants
        and p.name.lower() in {"node.exe", "codex.exe"}
        and p.command
        and (p.name.lower() == "codex.exe" or "codex" in p.command.lower())
        and resume_pattern.search(p.command)
        and ordered_ancestry(p)
        for p in processes
    ):
        raise Refused("no live Codex descendant resumes the card session")


def _public_inventory(
    store: Store,
    state_root: Path,
    project: str,
    processes: list[Process],
    lane_filter: str | None,
    sessions: SessionLister | None = None,
) -> list[dict[str, str | bool]]:
    """Public, read-only projection of standard closeable and legacy live windows."""
    if len(processes) > 8192:
        raise Refused("process inventory limit exceeded")
    if sessions is None:
        sessions = _cached(_claude_sessions)
    rows: list[dict[str, str | bool]] = []
    candidates = 0
    for process in processes:
        launcher_arg = _legacy_launcher_arg(process)
        if not launcher_arg:
            continue
        launcher = Path(launcher_arg)
        standard = re.fullmatch(r"([a-z0-9]+(?:-[a-z0-9]+)*)-\d{8}T\d{6}Z\.ps1", launcher.name)
        if standard and _same_path(launcher.parent, state_root / project):
            lane = standard.group(1)
            if lane_filter and lane_filter != lane:
                continue
            candidates += 1
            if candidates > 256:
                raise Refused("launcher inventory limit exceeded")
            try:
                card = store.load_card(project, lane)
            except (StoreError, protocol.ProtocolError):
                continue
            if card.host == "claude" and card.state == "done":
                try:
                    assess_claude(
                        store, state_root, project, lane, launcher, process, processes, sessions
                    )
                except (Refused, OSError, UnicodeError, protocol.ProtocolError, CodedError) as exc:
                    rows.append(
                        {
                            "project": project,
                            "lane": lane,
                            "kind": "launcher-unverified",
                            "closeable": False,
                            "reason": _claude_public_reason(exc),
                        }
                    )
                else:
                    rows.append(
                        {
                            "project": project,
                            "lane": lane,
                            "kind": "standard-closeable",
                            "closeable": True,
                        }
                    )
                continue
            if card.host != "codex" or card.state != "done":
                continue
            try:
                assess(store, state_root, project, lane, launcher, process, processes)
            except (Refused, OSError, UnicodeError, protocol.ProtocolError, StoreError):
                try:
                    _orphan_shell_assess(
                        store, state_root, project, lane, launcher, process, processes
                    )
                except (Refused, OSError, UnicodeError, protocol.ProtocolError, StoreError) as exc:
                    rows.append(
                        {
                            "project": project,
                            "lane": lane,
                            "kind": "launcher-unverified",
                            "closeable": False,
                            "reason": (
                                "launcher-file-unverified"
                                if (
                                    isinstance(exc, UnicodeError)
                                    or not launcher.is_file()
                                    or is_link_or_reparse_point(launcher)
                                )
                                else "window-id-missing"
                                if not card.window
                                else "close-check-refused"
                            ),
                        }
                    )
                else:
                    rows.append(
                        {
                            "project": project,
                            "lane": lane,
                            "kind": "launcher-shell-unverified",
                            "closeable": False,
                        }
                    )
            else:
                rows.append(
                    {
                        "project": project,
                        "lane": lane,
                        "kind": "standard-closeable",
                        "closeable": True,
                    }
                )
            continue
        prefix = f"{project}-"
        if (
            not launcher.name.startswith(prefix)
            or not launcher.name.endswith(".ps1")
            or not _LEGACY_FOLDER.fullmatch(launcher.parent.name)
            or not _same_path(launcher.parent.parent, state_root)
        ):
            continue
        lane = launcher.name[len(prefix) : -4]
        if lane_filter and lane_filter != lane:
            continue
        candidates += 1
        if candidates > 256:
            raise Refused("launcher inventory limit exceeded")
        try:
            protocol.check_lane_id(lane, "lane")
            card = store.load_card(project, lane)
        except (StoreError, protocol.ProtocolError):
            continue
        if card.host != "codex" or card.state != "done":
            continue
        try:
            _legacy_assess(store, state_root, project, lane, launcher, process, processes)
        except (Refused, OSError, UnicodeError, protocol.ProtocolError, StoreError) as exc:
            reason = (
                "codex-child-not-observed"
                if isinstance(exc, Refused) and "no live Codex descendant" in str(exc)
                else "legacy-identity-unverified"
            )
            rows.append(
                {
                    "project": project,
                    "lane": lane,
                    "kind": "legacy-unverified",
                    "closeable": False,
                    "reason": reason,
                }
            )
        else:
            rows.append(
                {"project": project, "lane": lane, "kind": "legacy-live", "closeable": False}
            )
    cards, diagnostics = store.scan_cards(project)
    if diagnostics or len(cards) > 4096:
        raise Refused("done-card inventory is incomplete")
    reported_lanes = {str(row["lane"]) for row in rows}
    for card in cards:
        if (
            card.host != "codex"
            or card.state != "done"
            or not card.window
            or not _SESSION_ID.fullmatch(card.window)
            or card.lane in reported_lanes
            or (lane_filter and card.lane != lane_filter)
        ):
            continue
        pattern = re.compile(
            r"(?i)(?:^|\s)resume\s+['\"]?" + re.escape(card.window) + r"(?:['\"]|\s|$)"
        )
        if any(
            process.name.lower() in {"node.exe", "codex.exe"}
            and process.command
            and (process.name.lower() == "codex.exe" or "codex" in process.command.lower())
            and pattern.search(process.command)
            for process in processes
        ):
            rows.append(
                {
                    "project": project,
                    "lane": card.lane,
                    "kind": "session-process-unverified",
                    "closeable": False,
                    "reason": "no-verified-launcher",
                }
            )
    # A done Claude card whose bound session the host still lists, with no generated
    # launcher row: an operator-opened (or pre-record) window. Never closeable by a tool.
    for card in cards:
        if (
            card.host != "claude"
            or card.state != "done"
            or card.lane in reported_lanes
            or (lane_filter and card.lane != lane_filter)
        ):
            continue
        try:
            binding = wake.load_binding(store, project, card.lane)
        except (wake.WakeError, CodedError, protocol.ProtocolError):
            continue
        if binding.host != wake.HOST_CLAUDE:
            continue
        try:
            listed = any(s.session_id == binding.session_id for s in sessions())
        except Refused:
            break  # No host listing: no evidence either way, so no row.
        if listed:
            rows.append(
                {
                    "project": project,
                    "lane": card.lane,
                    "kind": "session-process-unverified",
                    "closeable": False,
                    "reason": "no-verified-launcher",
                }
            )
    unique = {(str(row["lane"]), str(row["kind"])): row for row in rows}
    result: list[dict[str, str | bool]] = []
    for key in sorted(unique):
        try:
            current_card = store.load_card(project, key[0])
        except (CodedError, protocol.ProtocolError):
            continue
        if current_card.host in {"codex", "claude"} and current_card.state == "done":
            result.append(unique[key])
    return result


def _cards_safe(store: Store, project: str, lane: str) -> tuple[str, str]:
    card = store.load_card(project, lane)
    if (
        card.host != "codex"
        or card.state != "done"
        or not card.window
        or not _SESSION_ID.fullmatch(card.window)
    ):
        raise Refused("target card must be done, Codex, and have an exact window identity")
    cards_root = store.root / CARDS_DIR
    if is_link_or_reparse_point(cards_root):
        raise Refused("card directory is linked")
    if cards_root.exists():
        for folder in cards_root.iterdir():
            if not folder.is_dir() or is_link_or_reparse_point(folder):
                raise Refused("cannot inspect all project cards")
            try:
                protocol.check_project_id(folder.name, "project")
            except protocol.ProtocolError as exc:
                raise Refused("invalid project card directory") from exc
            cards, diagnostics = store.scan_cards(folder.name)
            if diagnostics:
                raise Refused("incomplete project card evidence")
            for other in cards:
                if (
                    (other.project, other.lane) != (project, lane)
                    and other.window == card.window
                    and other.state != "done"
                ):
                    raise Refused("another lane shares this window identity")
    return card.updated_utc, card.window


def _invoking_ancestry(by_pid: dict[int, Process]) -> set[int] | None:
    """The invoking process and its ancestors in the snapshot, or None when unverifiable.

    The invoking process must be in the snapshot, and its walk must not loop; otherwise
    no caller can prove the target window is not its own. The walk ends at the first
    parent missing from the snapshot, or at the idle process (pid 0, its own parent).
    """
    ancestor = os.getpid()
    if ancestor not in by_pid:
        return None
    seen: set[int] = set()
    while ancestor in by_pid:
        if ancestor in seen:
            return None
        seen.add(ancestor)
        if ancestor == 0:
            break
        ancestor = by_pid[ancestor].parent
    return seen


def _orphan_shell_assess(
    store: Store,
    state_root: Path,
    project: str,
    lane: str,
    launcher: Path,
    root: Process,
    processes: list[Process],
) -> None:
    """Inventory a generated launcher shell left by a done card with no window id."""
    card = store.load_card(project, lane)
    if card.host != "codex" or card.state != "done" or card.window:
        raise Refused("shell card is not a done Codex card without a window identity")
    if (
        not launcher.is_absolute()
        or not _same_path(launcher.parent, state_root / project)
        or not re.fullmatch(re.escape(lane) + r"-\d{8}T\d{6}Z\.ps1", launcher.name)
        or is_link_or_reparse_point(state_root)
        or is_link_or_reparse_point(launcher.parent)
        or is_link_or_reparse_point(launcher)
        or not launcher.is_file()
        or launcher.stat().st_size > 65536
    ):
        raise Refused("generated launcher path is missing, linked or unexpected")
    source = launcher.read_text(encoding="utf-8-sig")
    if not source.startswith("# Generated by the lane-open skill.") or "& codex -C " not in source:
        raise Refused("shell does not use a generated Codex launcher")
    if _utc(root.created) > _utc(card.updated_utc):
        raise Refused("shell started after card was marked done")
    matches = [p for p in processes if (arg := _launcher_arg(p)) and _same_path(arg, launcher)]
    if len(matches) != 1 or matches[0] != root:
        raise Refused("launcher shell process is missing or ambiguous")
    if len({p.pid for p in processes}) != len(processes):
        raise Refused("ambiguous process snapshot")
    children = [p for p in processes if p.parent == root.pid]
    if any(
        p.name.lower() != "conhost.exe"
        or _utc(p.created) < _utc(root.created)
        or any(other.parent == p.pid for other in processes)
        for p in children
    ):
        raise Refused("shell has an unexpected child process")
    if len(children) > 1:
        raise Refused("shell has multiple console hosts")


# The executable is the first token, quoted or bare. The code-mode host takes no
# argument, or exactly the one listener newer Codex passes; anything else is unknown.
_EXECUTABLE = r'(?:"([^"]+)"|([^\s"]+))'
_CODE_MODE_HOST_COMMAND = re.compile(_EXECUTABLE + r"(?: --listen grpc\+stdio://)?")
_CODEX_COMMAND = re.compile(_EXECUTABLE + r"(?:\s.*)?", re.DOTALL)
_CODEX_DESKTOP_SUFFIX = r"\AppData\Local\Programs\OpenAI\Codex\bin\codex.exe"
_STANDALONE_HOST_PARTS = (
    ".codex",
    "packages",
    "standalone",
    "releases",
)


def _standalone_code_mode_host_of(executable: str, codex: str) -> bool:
    """Recognize the desktop install's host under the same user's standalone tree."""
    executable = ntpath.normpath(executable)
    codex = ntpath.normpath(codex)
    if not ntpath.normcase(codex).endswith(ntpath.normcase(_CODEX_DESKTOP_SUFFIX)):
        return False
    profile = codex[: -len(_CODEX_DESKTOP_SUFFIX)]
    if not profile or not ntpath.isabs(profile):
        return False
    try:
        relative_host = ntpath.relpath(executable, profile)
    except ValueError:
        return False
    parts = relative_host.split(ntpath.sep)
    return (
        len(parts) == 7
        and tuple(part.lower() for part in parts[:4]) == _STANDALONE_HOST_PARTS
        and parts[4] not in {"", ".", ".."}
        and parts[5].lower() == "bin"
        and parts[6].lower() == "codex-code-mode-host.exe"
    )


def _code_mode_host_of(command: str, parent_command: str) -> bool:
    """True only for a code-mode host in a verified layout for its parent Codex."""
    host = _CODE_MODE_HOST_COMMAND.fullmatch(command.strip())
    parent = _CODEX_COMMAND.fullmatch(parent_command.strip())
    if not host or not parent:
        return False
    executable = host.group(1) or host.group(2)
    codex = parent.group(1) or parent.group(2)
    recognized_files = (
        ntpath.isabs(executable)
        and ntpath.isabs(codex)
        and ntpath.basename(executable).lower() == "codex-code-mode-host.exe"
        and ntpath.basename(codex).lower() == "codex.exe"
    )
    if not recognized_files:
        return False
    beside_codex = ntpath.normcase(ntpath.normpath(ntpath.dirname(executable))) == ntpath.normcase(
        ntpath.normpath(ntpath.dirname(codex))
    )
    return beside_codex or _standalone_code_mode_host_of(executable, codex)


def assess(
    store: Store,
    state_root: Path,
    project: str,
    lane: str,
    launcher: Path,
    root: Process,
    processes: list[Process],
) -> list[Process]:
    """Return the exact process tree only when every close precondition is proved."""
    updated, _window = _cards_safe(store, project, lane)
    closed_at = _utc(updated)
    expected_folder = state_root / project
    if (
        not launcher.is_absolute()
        or os.path.normcase(str(launcher.parent)) != os.path.normcase(str(expected_folder))
        or not re.fullmatch(re.escape(lane) + r"-\d{8}T\d{6}Z\.ps1", launcher.name)
    ):
        raise Refused("launcher path does not identify this project and lane")
    if (
        is_link_or_reparse_point(state_root)
        or is_link_or_reparse_point(expected_folder)
        or is_link_or_reparse_point(launcher)
        or not launcher.is_file()
    ):
        raise Refused("launcher is missing or linked")
    if launcher.stat().st_size > 65536:
        raise Refused("launcher is unexpectedly large")
    launcher_text = launcher.read_text(encoding="utf-8-sig")
    if (
        not launcher_text.startswith("# Generated by the lane-open skill.")
        or "& codex -C " not in launcher_text
    ):
        raise Refused("launcher does not identify a generated Codex lane")
    matches = [p for p in processes if (arg := _launcher_arg(p)) and _same_path(arg, launcher)]
    if len(matches) != 1 or matches[0] != root:
        raise Refused("launcher process identity is missing or ambiguous")
    if closed_at < _utc(root.created):
        raise Refused("card was marked done before this launcher started")
    by_pid = {p.pid: p for p in processes}
    if len(by_pid) != len(processes):
        raise Refused("ambiguous process snapshot")
    ancestry = _invoking_ancestry(by_pid)
    if ancestry is None:
        raise Refused("cannot verify the invoking process")
    if root.pid in ancestry:
        raise Refused("cannot close the invoking window")
    tree = [root]
    seen = {root.pid}
    host_children: dict[int, int] = {}
    console_children: dict[int, int] = {}
    while True:
        children = [p for p in processes if p.parent in seen and p.pid not in seen]
        if not children:
            break
        for child in children:
            parent_process = by_pid[child.parent]
            # The launcher and Codex code-mode host each have one leaf console host.
            if child.name.lower() == "conhost.exe" and (
                parent_process.pid == root.pid
                or parent_process.name.lower() == "codex-code-mode-host.exe"
            ):
                console_children[child.parent] = console_children.get(child.parent, 0) + 1
                if console_children[child.parent] > 1:
                    raise Refused("multiple console hosts share this process")
                if any(p.parent == child.pid for p in processes):
                    raise Refused("console host has an unexpected child process")
            elif child.name.lower() == "codex-code-mode-host.exe":
                if parent_process.name.lower() != "codex.exe" or not _code_mode_host_of(
                    child.command, parent_process.command
                ):
                    raise Refused("unknown or shared child process in launcher tree")
                host_children[child.parent] = host_children.get(child.parent, 0) + 1
                if host_children[child.parent] > 1:
                    raise Refused("multiple host processes share this launcher")
            elif child.name.lower() not in {"cmd.exe", "node.exe", "codex.exe"}:
                raise Refused("unknown or shared child process in launcher tree")
            elif not child.command or "codex" not in child.command.lower():
                raise Refused("child process is not identified as Codex")
            else:
                host_children[child.parent] = host_children.get(child.parent, 0) + 1
                if host_children[child.parent] > 1:
                    raise Refused("multiple host processes share this launcher")
            if _utc(child.created) < _utc(root.created):
                raise Refused("child process predates launcher")
            # A child older than its own parent means that parent's pid was reused.
            if _utc(child.created) < _utc(parent_process.created):
                raise Refused("child process predates its parent process")
            if _utc(child.created) > closed_at:
                raise Refused("host process started after the lane was marked done")
            tree.append(child)
            seen.add(child.pid)
    if console_children.get(root.pid, 0) != 1:
        raise Refused("launcher has no console host")
    return tree


# --- Claude lane-open windows (D66) --------------------------------------------------

LAUNCH_RECORD_SCHEMA = "passing-notes.launch/2"
LEGACY_LAUNCH_RECORD_SCHEMA = "passing-notes.launch/1"
LAUNCH_RECORD_SUFFIX = ".launch.json"
# The exact keys open-lane.ps1 writes; tests pin its -DryRun plan to this tuple.
LAUNCH_RECORD_KEYS = (
    "schema",
    "pid",
    "created_utc",
    "host",
    "project",
    "lane",
    "title",
    "launcher",
    "close_policy",
)
LEGACY_LAUNCH_RECORD_KEYS = LAUNCH_RECORD_KEYS[:-1]
LAUNCH_RECORD_MAX_BYTES = 8192
_RECORD_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_CLAUDE_COMMAND = "& claude -n "
CLAUDE_PROCESS_NAMES = frozenset({"claude.exe", "node.exe"})
CLAUDE_TREE_LIMIT = 64
SELF_CLOSE_DELAY_SECONDS = 15
SELF_CLOSE_REFUSAL_PREFIX = "SELF CLOSE REFUSED"

# Every refusal of a Claude window has one of these stable reasons. They carry no pid,
# path, session id or time, so --public-inventory may print them; lane-status lists them.
CLAUDE_REASONS = (
    "card-not-claude",
    "card-not-done",
    "card-evidence-incomplete",
    "card-done-before-launch",
    "launcher-path-unexpected",
    "launcher-file-unverified",
    "launcher-not-generated",
    "launcher-process-ambiguous",
    "launch-record-missing",
    "launch-record-invalid",
    "launch-record-mismatch",
    "ambiguous-process-snapshot",
    "multiple-console-hosts",
    "console-host-missing",
    "multiple-claude-processes",
    "claude-process-missing",
    "unknown-child-process",
    "child-predates-launcher",
    "child-predates-parent",
    "child-started-after-done",
    "process-tree-too-large",
    "invoking-window",
    "invoking-process-unknown",
    "binding-missing",
    "session-identity-mismatch",
    "session-shared",
    "host-unavailable",
    "session-not-listed",
    "session-ambiguous",
    "session-busy",
    "session-waiting",
    "session-not-idle",
    "session-not-in-tree",
)

SessionLister = Callable[[], list[wake.Session]]


class ClaudeRefused(Refused):
    """A Claude window refusal whose message is exactly one stable reason."""

    def __init__(self, reason: str) -> None:
        if reason not in CLAUDE_REASONS:
            raise ValueError(f"unknown Claude refusal reason {reason!r}")
        super().__init__(reason)
        self.reason = reason


def _claude_sessions() -> list[wake.Session]:
    """The host's own session listing (``claude agents --json``); a seam for tests."""
    try:
        return wake.ClaudeHost().list_sessions()
    except wake.WakeError as exc:
        raise ClaudeRefused("host-unavailable") from exc


def _cached(lister: Callable[[], list[wake.Session]]) -> SessionLister:
    """Ask the host at most once per inspection, and only when a check needs it."""
    cache: list[list[wake.Session]] = []

    def sessions() -> list[wake.Session]:
        if not cache:
            cache.append(lister())
        return cache[0]

    return sessions


def launch_record_path(launcher: Path) -> Path:
    return launcher.with_name(launcher.name + LAUNCH_RECORD_SUFFIX)


def _card_host(store: Store, project: str, lane: str) -> str | None:
    try:
        return store.load_card(project, lane).host
    except (CodedError, protocol.ProtocolError):
        return None


def _read_launch_record(launcher: Path) -> dict[str, object]:
    path = launch_record_path(launcher)
    try:
        if is_link_or_reparse_point(path):
            raise ClaudeRefused("launch-record-invalid")
        if not path.is_file():
            raise ClaudeRefused("launch-record-missing")
        if path.stat().st_size > LAUNCH_RECORD_MAX_BYTES:
            raise ClaudeRefused("launch-record-invalid")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ClaudeRefused("launch-record-invalid") from exc
    if not isinstance(data, dict):
        raise ClaudeRefused("launch-record-invalid")
    schema = data.get("schema")
    expected_keys = (
        LEGACY_LAUNCH_RECORD_KEYS
        if schema == LEGACY_LAUNCH_RECORD_SCHEMA
        else LAUNCH_RECORD_KEYS
        if schema == LAUNCH_RECORD_SCHEMA
        else ()
    )
    if not expected_keys or set(data) != set(expected_keys):
        raise ClaudeRefused("launch-record-invalid")
    pid = data["pid"]
    created = data["created_utc"]
    if (
        not isinstance(pid, int)
        or isinstance(pid, bool)
        or not isinstance(created, str)
        or not _RECORD_UTC.fullmatch(created)
        or not all(
            isinstance(data[key], str) for key in ("host", "project", "lane", "title", "launcher")
        )
    ):
        raise ClaudeRefused("launch-record-invalid")
    if schema == LAUNCH_RECORD_SCHEMA:
        close_policy = data["close_policy"]
        if not isinstance(close_policy, str) or close_policy not in {"operator", "local"}:
            raise ClaudeRefused("launch-record-invalid")
    if schema == LEGACY_LAUNCH_RECORD_SCHEMA:
        data["close_policy"] = "operator"
    return data


def _own_done_launcher(
    store: Store,
    state_root: Path,
    project: str,
    lane: str,
    processes: list[Process],
) -> Process:
    """Return this process tree's exact generated launcher after done-card checks."""
    try:
        card = store.load_card(project, lane)
    except (CodedError, protocol.ProtocolError) as exc:
        raise Refused("card evidence is incomplete") from exc
    if card.state != "done":
        raise Refused("card is not done")
    if card.host not in {wake.HOST_CLAUDE, wake.HOST_CODEX}:
        raise Refused("card host is not supported")
    by_pid = {process.pid: process for process in processes}
    if len(by_pid) != len(processes):
        raise Refused("ambiguous process snapshot")
    expected_folder = state_root / project
    if is_link_or_reparse_point(state_root) or is_link_or_reparse_point(expected_folder):
        raise Refused("launcher directory is linked")
    if card.host == wake.HOST_CODEX:
        # Codex tools run in a separate process tree. The thread id is supplied to
        # that tool process by Codex, while the done card records the same thread.
        thread = os.environ.get("CODEX_THREAD_ID", "")
        if not wake.SESSION_ID_RE.fullmatch(thread) or card.window != thread:
            raise Refused("invoking Codex thread does not match the done card")
        candidates_to_check = processes
    else:
        ancestry = _invoking_ancestry(by_pid)
        if ancestry is None:
            raise Refused("cannot verify the invoking process")
        candidates_to_check = [by_pid[pid] for pid in ancestry]
    candidates: list[tuple[Process, Path]] = []
    for process in candidates_to_check:
        if process is None or not (launcher_arg := _launcher_arg(process)):
            continue
        launcher = Path(launcher_arg)
        if (
            launcher.is_absolute()
            and _same_path(launcher.parent, expected_folder)
            and re.fullmatch(re.escape(lane) + r"-\d{8}T\d{6}Z\.ps1", launcher.name)
        ):
            candidates.append((process, launcher))
    if len(candidates) != 1:
        raise Refused("own launcher process is missing or ambiguous")
    root, launcher = candidates[0]
    if (
        is_link_or_reparse_point(launcher)
        or not launcher.is_file()
        or launcher.stat().st_size > 65536
    ):
        raise Refused("launcher is missing, linked or unexpectedly large")
    try:
        source = launcher.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise Refused("launcher cannot be read") from exc
    command = _CLAUDE_COMMAND if card.host == wake.HOST_CLAUDE else "& codex -C "
    if not source.startswith("# Generated by the lane-open skill.") or command not in source:
        raise Refused("launcher does not match the card host")
    record = _read_launch_record(launcher)
    if (
        record["pid"] != root.pid
        or _utc(str(record["created_utc"])) != _utc(root.created).replace(microsecond=0)
        or not _same_path(str(record["launcher"]), launcher)
        or record["host"] != card.host
        or record["project"] != project
        or record["lane"] != lane
    ):
        raise Refused("launch record does not match this window")
    return root


def _write_console_line(root_pid: int, message: str) -> None:
    """Write a refusal reason to the verified launcher's still-open console."""
    if os.name != "nt":
        raise Refused("Windows console output support is required")
    kernel = ctypes.windll.kernel32
    kernel.FreeConsole.argtypes = []
    kernel.FreeConsole.restype = ctypes.c_int
    kernel.AttachConsole.argtypes = [ctypes.c_ulong]
    kernel.AttachConsole.restype = ctypes.c_int
    kernel.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_void_p,
    ]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.WriteConsoleW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong),
        ctypes.c_void_p,
    ]
    kernel.WriteConsoleW.restype = ctypes.c_int
    kernel.FreeConsole()
    if not kernel.AttachConsole(root_pid):
        raise Refused("cannot attach to the invoking launcher's console")
    try:
        handle = kernel.CreateFileW("CONOUT$", 0x40000000, 0x3, None, 3, 0, None)
        if not handle or handle == ctypes.c_void_p(-1).value:
            raise Refused("cannot open the invoking launcher's console output")
        try:
            body = message + "\r\n"
            written = ctypes.c_ulong()
            if not kernel.WriteConsoleW(handle, body, len(body), ctypes.byref(written), None):
                raise Refused("cannot write the self-close refusal")
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    finally:
        kernel.FreeConsole()


def schedule_own_close(
    store: Store,
    state_root: Path,
    project: str,
    lane: str,
    processes: list[Process],
) -> tuple[int, str]:
    """Start one detached watcher for this exact done lane-open launcher."""
    if os.name != "nt":
        raise Refused("Windows self-close support is required")
    root = _own_done_launcher(store, state_root, project, lane, processes)
    launcher_arg = _launcher_arg(root)
    if launcher_arg is None:
        raise Refused("own launcher process is missing or ambiguous")
    launcher = Path(launcher_arg)
    if _read_launch_record(launcher)["close_policy"] != "local":
        raise Refused("launch close policy is not local")
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--project",
        project,
        "--lane",
        lane,
        "--watch-own-close",
        "--pid",
        str(root.pid),
        "--created",
        root.created,
        "--launcher",
        str(launcher),
    ]
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    try:
        watcher = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
        )
    except OSError as exc:
        raise Refused("cannot start the self-close watcher") from exc
    return watcher.pid, str(launcher)


def _mark_self_close_refused(root_pid: int, lane: str, reason: str) -> None:
    """Leave one visible, bounded reason on the still-open launcher window."""
    safe_reason = " ".join(reason.split())[:120] or "close-check-refused"
    message = f"{SELF_CLOSE_REFUSAL_PREFIX}: {lane}: {safe_reason}"
    try:
        _write_console_line(root_pid, message)
    except Refused:
        pass


def _claude_card(store: Store, project: str, lane: str) -> protocol.Card:
    try:
        card = store.load_card(project, lane)
    except (CodedError, protocol.ProtocolError) as exc:
        raise ClaudeRefused("card-evidence-incomplete") from exc
    if card.host != wake.HOST_CLAUDE:
        raise ClaudeRefused("card-not-claude")
    if card.state != "done":
        raise ClaudeRefused("card-not-done")
    return card


def _claude_binding_session(store: Store, project: str, lane: str, card: protocol.Card) -> str:
    """The raw binding of the done lane (no stale filter: a done card is always stale)."""
    try:
        binding = wake.load_binding(store, project, lane)
    except (wake.WakeError, CodedError, protocol.ProtocolError) as exc:
        raise ClaudeRefused("binding-missing") from exc
    if binding.host != wake.HOST_CLAUDE:
        raise ClaudeRefused("binding-missing")
    window = card.window
    if window and wake.SESSION_ID_RE.fullmatch(window) and window != binding.session_id:
        raise ClaudeRefused("session-identity-mismatch")
    return binding.session_id


def _claude_session_unshared(store: Store, project: str, lane: str, session_id: str) -> None:
    """Refuse a session that another lane, in any project, still uses (a stand-in main)."""
    try:
        cards_root = store.root / CARDS_DIR
        if is_link_or_reparse_point(cards_root):
            raise ClaudeRefused("card-evidence-incomplete")
        if cards_root.exists():
            for folder in cards_root.iterdir():
                if not folder.is_dir() or is_link_or_reparse_point(folder):
                    raise ClaudeRefused("card-evidence-incomplete")
                protocol.check_project_id(folder.name, "project")
                cards, diagnostics = store.scan_cards(folder.name)
                if diagnostics:
                    raise ClaudeRefused("card-evidence-incomplete")
                for other in cards:
                    if (
                        (other.project, other.lane) != (project, lane)
                        and other.window == session_id
                        and other.state != "done"
                    ):
                        raise ClaudeRefused("session-shared")
        wake_root = store.root / wake.WAKE_DIR
        if is_link_or_reparse_point(wake_root):
            raise ClaudeRefused("card-evidence-incomplete")
        if wake_root.is_dir():
            for folder in wake_root.iterdir():
                if is_link_or_reparse_point(folder):
                    raise ClaudeRefused("card-evidence-incomplete")
                if not folder.is_dir():
                    continue
                try:
                    protocol.check_project_id(folder.name, "project")
                except protocol.ProtocolError:
                    continue
                for binding in wake.list_bindings(store, folder.name):
                    if (binding.project, binding.lane) == (project, lane):
                        continue
                    if binding.session_id != session_id:
                        continue
                    # The one routing rule: a binding it does not rule out is live.
                    stale = wake.binding_stale_reason(store, binding.project, binding.lane, binding)
                    if stale is None:
                        raise ClaudeRefused("session-shared")
    except (CodedError, protocol.ProtocolError, OSError) as exc:
        raise ClaudeRefused("card-evidence-incomplete") from exc


def _claude_tree(root: Process, processes: list[Process], closed_at: datetime) -> list[Process]:
    """The launcher, exactly one leaf console host, and one Claude process with known children."""
    by_pid = {p.pid: p for p in processes}
    if len(by_pid) != len(processes):
        raise ClaudeRefused("ambiguous-process-snapshot")
    root_created = _utc(root.created)
    tree = [root]
    seen = {root.pid}
    consoles = 0
    claude_roots = 0
    while True:
        children = [p for p in processes if p.parent in seen and p.pid not in seen]
        if not children:
            break
        for child in children:
            name = child.name.lower()
            if child.parent == root.pid:
                if name == "conhost.exe":
                    consoles += 1
                    if consoles > 1:
                        raise ClaudeRefused("multiple-console-hosts")
                    if any(p.parent == child.pid for p in processes):
                        raise ClaudeRefused("unknown-child-process")
                elif name == "claude.exe" or (
                    name == "node.exe" and "claude" in child.command.lower()
                ):
                    claude_roots += 1
                    if claude_roots > 1:
                        raise ClaudeRefused("multiple-claude-processes")
                else:
                    raise ClaudeRefused("unknown-child-process")
            elif name not in CLAUDE_PROCESS_NAMES:
                raise ClaudeRefused("unknown-child-process")
            created = _utc(child.created)
            if created < root_created:
                raise ClaudeRefused("child-predates-launcher")
            # A child older than its own parent means that parent's pid was reused.
            if created < _utc(by_pid[child.parent].created):
                raise ClaudeRefused("child-predates-parent")
            if created > closed_at:
                raise ClaudeRefused("child-started-after-done")
            tree.append(child)
            seen.add(child.pid)
            if len(tree) > CLAUDE_TREE_LIMIT:
                raise ClaudeRefused("process-tree-too-large")
    if claude_roots != 1:
        raise ClaudeRefused("claude-process-missing")
    if consoles != 1:
        raise ClaudeRefused("console-host-missing")
    return tree


def assess_claude(
    store: Store,
    state_root: Path,
    project: str,
    lane: str,
    launcher: Path,
    root: Process,
    processes: list[Process],
    sessions: SessionLister,
) -> list[Process]:
    """Return a Claude lane-open window's exact tree only when every D66 check is proved."""
    card = _claude_card(store, project, lane)
    closed_at = _utc(card.updated_utc)
    expected_folder = state_root / project
    if (
        not launcher.is_absolute()
        or not _same_path(launcher.parent, expected_folder)
        or not re.fullmatch(re.escape(lane) + r"-\d{8}T\d{6}Z\.ps1", launcher.name)
    ):
        raise ClaudeRefused("launcher-path-unexpected")
    try:
        if (
            is_link_or_reparse_point(state_root)
            or is_link_or_reparse_point(expected_folder)
            or is_link_or_reparse_point(launcher)
            or not launcher.is_file()
            or launcher.stat().st_size > 65536
        ):
            raise ClaudeRefused("launcher-file-unverified")
        launcher_text = launcher.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ClaudeRefused("launcher-file-unverified") from exc
    if (
        not launcher_text.startswith("# Generated by the lane-open skill.")
        or _CLAUDE_COMMAND not in launcher_text
    ):
        raise ClaudeRefused("launcher-not-generated")
    record = _read_launch_record(launcher)
    matches = [p for p in processes if (arg := _launcher_arg(p)) and _same_path(arg, launcher)]
    if len(matches) != 1 or matches[0] != root:
        raise ClaudeRefused("launcher-process-ambiguous")
    title = str(record["title"])
    # A reused pid has another creation time; a hand rerun of the launcher has another pid.
    if (
        record["pid"] != root.pid
        or _utc(str(record["created_utc"])) != _utc(root.created).replace(microsecond=0)
        or not _same_path(str(record["launcher"]), launcher)
        or record["host"] != wake.HOST_CLAUDE
        or record["project"] != project
        or record["lane"] != lane
        or _CLAUDE_COMMAND + "'" + title.replace("'", "''") + "'" not in launcher_text
    ):
        raise ClaudeRefused("launch-record-mismatch")
    if closed_at < _utc(root.created):
        raise ClaudeRefused("card-done-before-launch")
    tree = _claude_tree(root, processes, closed_at)
    ancestry = _invoking_ancestry({p.pid: p for p in processes})
    if ancestry is None:
        raise ClaudeRefused("invoking-process-unknown")
    if ancestry & {p.pid for p in tree}:
        raise ClaudeRefused("invoking-window")
    session_id = _claude_binding_session(store, project, lane, card)
    _claude_session_unshared(store, project, lane, session_id)
    listed = [s for s in sessions() if s.session_id == session_id]
    if not listed:
        raise ClaudeRefused("session-not-listed")
    if len(listed) > 1:
        raise ClaudeRefused("session-ambiguous")
    session = listed[0]
    if session.status != wake.STATUS_IDLE:
        raise ClaudeRefused(
            "session-busy"
            if session.status == wake.STATUS_BUSY
            else "session-waiting"
            if session.status == wake.STATUS_WAITING
            else "session-not-idle"
        )
    claude_pids = {p.pid for p in tree if p.name.lower() in CLAUDE_PROCESS_NAMES}
    if session.pid is None or session.pid not in claude_pids:
        raise ClaudeRefused("session-not-in-tree")
    return tree


def _claude_public_reason(exc: BaseException) -> str:
    if isinstance(exc, ClaudeRefused):
        return exc.reason
    if isinstance(exc, (OSError, UnicodeError)):
        return "launcher-file-unverified"
    return "close-check-refused"


def _terminate_checked(tree: list[Process]) -> None:
    """Use process handles, so PID reuse between validation and termination is refused."""
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetProcessTimes.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    handles: list[tuple[Process, int]] = []
    try:
        for process in tree:
            handle = kernel.OpenProcess(0x0001 | 0x1000, 0, process.pid)
            if not handle:
                raise Refused("process exited or cannot be opened; nothing closed")
            handles.append((process, handle))
            created = ctypes.c_ulonglong()
            exited = ctypes.c_ulonglong()
            kernel_time = ctypes.c_ulonglong()
            user_time = ctypes.c_ulonglong()
            if not kernel.GetProcessTimes(
                handle,
                ctypes.byref(created),
                ctypes.byref(exited),
                ctypes.byref(kernel_time),
                ctypes.byref(user_time),
            ):
                raise Refused("cannot verify process creation time; nothing closed")
            unix_100ns = created.value - 116444736000000000
            actual = datetime.fromtimestamp(unix_100ns / 10_000_000, UTC)
            if abs((actual - _utc(process.created)).total_seconds()) > 0.001:
                raise Refused("process identity changed; nothing closed")
        for process, handle in reversed(handles):
            if not kernel.TerminateProcess(handle, 0):
                raise Refused(f"failed to close process {process.pid}; tree may be partly closed")
    finally:
        for _, handle in handles:
            kernel.CloseHandle(ctypes.c_void_p(handle))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", required=True)
    parser.add_argument("--lane")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--public-list", action="store_true")
    parser.add_argument("--public-inventory", action="store_true")
    parser.add_argument("--close", action="store_true")
    parser.add_argument("--schedule-own-close", action="store_true")
    parser.add_argument("--watch-own-close", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--pid", type=int)
    parser.add_argument("--created")
    parser.add_argument("--launcher", type=Path)
    args = parser.parse_args(argv)
    if (
        sum(
            (
                args.list,
                args.public_list,
                args.public_inventory,
                args.close,
                args.schedule_own_close,
                args.watch_own_close,
            )
        )
        != 1
        or (args.close and not all((args.lane, args.pid, args.created, args.launcher)))
        or (args.schedule_own_close and not args.lane)
        or (args.watch_own_close and not all((args.lane, args.pid, args.created, args.launcher)))
    ):
        parser.error(
            "choose --list, --public-list, --public-inventory, --schedule-own-close "
            "with lane, or --close with lane, pid, created and launcher"
        )
    try:
        protocol.check_project_id(args.project, "project")
        if args.lane:
            protocol.check_lane_id(args.lane, "lane")
        store = Store.open()
        state_root = Path(os.environ["LOCALAPPDATA"]) / "passing-notes-lanes"
        processes = _snapshot()
        if args.schedule_own_close:
            watcher_pid, _launcher = schedule_own_close(
                store, state_root, args.project, args.lane, processes
            )
            print(
                f"self-close scheduled {args.project}/{args.lane} "
                f"after {SELF_CLOSE_DELAY_SECONDS}s (watcher {watcher_pid})"
            )
            return 0
        if args.public_inventory:
            for row in _public_inventory(store, state_root, args.project, processes, args.lane):
                print(json.dumps(row))
            return 0
        if args.list or args.public_list:
            folder = state_root / args.project
            if is_link_or_reparse_point(state_root) or is_link_or_reparse_point(folder):
                raise Refused("launcher directory is linked")
            sessions = _cached(_claude_sessions)
            for process in processes:
                launcher_arg = _launcher_arg(process)
                if not launcher_arg:
                    continue
                launcher = Path(launcher_arg)
                match = re.fullmatch(r"([a-z0-9]+(?:-[a-z0-9]+)*)-\d{8}T\d{6}Z\.ps1", launcher.name)
                if not match or not _same_path(launcher.parent, folder):
                    continue
                lane = match.group(1)
                if args.lane and lane != args.lane:
                    continue
                try:
                    if _card_host(store, args.project, lane) == "claude":
                        tree = assess_claude(
                            store,
                            state_root,
                            args.project,
                            lane,
                            launcher,
                            process,
                            processes,
                            sessions,
                        )
                    else:
                        tree = assess(
                            store, state_root, args.project, lane, launcher, process, processes
                        )
                    if args.public_list:
                        print(
                            json.dumps(
                                {
                                    "project": args.project,
                                    "lane": lane,
                                    "closeable": True,
                                }
                            )
                        )
                    else:
                        print(
                            json.dumps(
                                {
                                    "lane": lane,
                                    "pid": process.pid,
                                    "created": process.created,
                                    "launcher": str(launcher),
                                    "processes": len(tree),
                                    "closeable": True,
                                }
                            )
                        )
                except (Refused, OSError, UnicodeError) as exc:
                    if not args.public_list:
                        print(
                            json.dumps(
                                {
                                    "lane": lane,
                                    "pid": process.pid,
                                    "created": process.created,
                                    "launcher": str(launcher),
                                    "closeable": False,
                                    "reason": str(exc),
                                }
                            )
                        )
            return 0
        if args.watch_own_close:
            time.sleep(SELF_CLOSE_DELAY_SECONDS)
            processes = _snapshot()
            if _read_launch_record(args.launcher)["close_policy"] != "local":
                raise Refused("launch close policy is not local")
        root = next((p for p in processes if p.pid == args.pid and p.created == args.created), None)
        if root is None:
            raise Refused("process PID and creation time no longer match")
        project, lane, launcher = args.project, args.lane, args.launcher
        check: Callable[[Process, list[Process]], list[Process]]
        if _card_host(store, project, lane) == "claude":
            # Each pass asks the host afresh, so a session that turned busy is refused.
            def check(current: Process, snapshot: list[Process]) -> list[Process]:
                return assess_claude(
                    store,
                    state_root,
                    project,
                    lane,
                    launcher,
                    current,
                    snapshot,
                    _cached(_claude_sessions),
                )
        else:

            def check(current: Process, snapshot: list[Process]) -> list[Process]:
                return assess(store, state_root, project, lane, launcher, current, snapshot)

        tree = check(root, processes)
        # A second snapshot catches a card/process change after the first inspection.
        fresh = _snapshot()
        current = next((p for p in fresh if p.pid == root.pid and p.created == root.created), None)
        if current is None or [(p.pid, p.created) for p in check(current, fresh)] != [
            (p.pid, p.created) for p in tree
        ]:
            raise Refused("process tree changed; nothing closed")
        _terminate_checked(tree)
        print(f"closed {args.project}/{args.lane} launcher pid {root.pid} ({len(tree)} processes)")
        return 0
    except (Refused, protocol.ProtocolError, CodedError, OSError, UnicodeError, KeyError) as exc:
        if "args" in locals() and args.watch_own_close and args.pid and args.lane:
            _mark_self_close_refused(args.pid, args.lane, str(exc))
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
