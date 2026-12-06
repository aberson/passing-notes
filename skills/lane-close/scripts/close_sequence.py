"""Emit the authoritative SELF-mode action sequence for lane-close."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

COMMON_PREFIX = (
    "confirm-close",
    "inventory",
    "release-holds",
    "decide-shipper",
)
COMMON_SUFFIX = (
    "write-handover",
    "mark-card-done",
    "ring-successor",
    "answer-close-request",
    "finish-or-self-close-window",
    "report",
)


def close_sequence(kind: str) -> tuple[str, ...]:
    """Return the ordered close actions for a one-step or multi-step lane."""
    if kind == "one-step":
        return COMMON_PREFIX + COMMON_SUFFIX
    if kind == "multi-step":
        return COMMON_PREFIX + ("session-wrap",) + COMMON_SUFFIX
    raise ValueError(f"unknown close kind: {kind}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=("one-step", "multi-step"))
    args = parser.parse_args(argv)
    print("\n".join(close_sequence(args.kind)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
