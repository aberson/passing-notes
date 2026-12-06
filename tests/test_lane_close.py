from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "lane-close"
SCRIPT = SKILL / "scripts" / "close_sequence.py"


def _load_sequence_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("lane_close_sequence", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_one_step_sequence_preserves_close_artifacts_without_wrap() -> None:
    sequence = _load_sequence_module().close_sequence("one-step")

    assert sequence == (
        "confirm-close",
        "inventory",
        "release-holds",
        "decide-shipper",
        "write-handover",
        "mark-card-done",
        "ring-successor",
        "answer-close-request",
        "finish-or-self-close-window",
        "report",
    )
    assert "session-wrap" not in sequence


def test_multi_step_sequence_retains_wrap() -> None:
    sequence = _load_sequence_module().close_sequence("multi-step")

    assert sequence.index("session-wrap") == sequence.index("decide-shipper") + 1
    assert sequence.index("session-wrap") < sequence.index("write-handover")


def test_one_step_eligibility_and_provider_overlays_are_fail_closed() -> None:
    core = (SKILL / "core.md").read_text(encoding="utf-8")
    eligibility = core.split("**One-step eligibility is explicit and fail-closed.**", 1)[1]
    eligibility = eligibility.split("After classifying the lane", 1)[0]

    for required in (
        "opening brief names exactly one scoped deliverable",
        "classified that sole item as a Direct task",
        "that item is complete and this close will write its required finished-item handoff",
        "commit and shipping obligations are already satisfied",
        "no relay, coordinator assignment or operator message added another item",
        "If any fact is missing or uncertain, the lane is multi-step",
    ):
        assert required in eligibility

    assert "do not call, load or run `session-wrap`" in core
    assert "wrap skipped (one-step lane)" in core
    for provider in ("claude", "codex"):
        text = (SKILL / "providers" / f"{provider}.md").read_text(encoding="utf-8")
        assert "do not load or call `session-wrap`" in text
        assert "For a multi-step lane" in text
