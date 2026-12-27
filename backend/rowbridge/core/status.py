"""The steps an import can go through, and the only moves allowed between them."""

from typing import Literal

type ImportStatus = Literal[
    "queued",
    "profiling",
    "mapping",
    "waiting",
    "applying",
    "ready",
    "loading",
    "loaded",
    "partly_loaded",
    "needs_mapping",
    "failed",
    "expired",
]

MOVES: dict[ImportStatus, frozenset[ImportStatus]] = {
    "queued": frozenset({"profiling", "failed", "expired"}),
    "profiling": frozenset({"mapping", "failed", "expired"}),
    "mapping": frozenset({"waiting", "applying", "needs_mapping", "failed", "expired"}),
    "waiting": frozenset({"mapping", "failed", "expired"}),
    "applying": frozenset({"ready", "failed", "expired"}),
    "needs_mapping": frozenset({"applying", "failed", "expired"}),
    "ready": frozenset({"applying", "loading", "expired"}),
    # A load that goes wrong keeps the clean rows, so it ends as partly loaded and can run again
    "loading": frozenset({"loaded", "partly_loaded", "expired"}),
    "loaded": frozenset({"loading", "expired"}),
    "partly_loaded": frozenset({"loading", "expired"}),
    "failed": frozenset({"expired"}),
    "expired": frozenset(),
}
WORKING: frozenset[ImportStatus] = frozenset(
    {"queued", "profiling", "mapping", "applying", "loading"}
)


class WrongMove(Exception):
    def __init__(self, old: ImportStatus, new: ImportStatus) -> None:
        super().__init__(f"an import cannot go from {old} to {new}")


def check_move(old: ImportStatus, new: ImportStatus) -> None:
    """Raises for a move that is not allowed. Staying put is fine, because jobs can run again."""
    if new != old and new not in MOVES[old]:
        raise WrongMove(old, new)
