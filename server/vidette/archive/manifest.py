"""What of a dataset is copied: `<dataset>/.vidette/archive.jsonl`, one line per copy.

A line is written only after the copy's SHA-256 matched on the target. The local
retention (`keep_local`) and the collectors' pruner (a copied clip goes first) read it;
`fingerprint` says which target a copy is on, so a new target starts from nothing.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

MANIFEST_FILE = "archive.jsonl"
STATE_DIR = ".vidette"  # vidette.collect.collector.STATE_DIR


@dataclass(frozen=True)
class Copied:
    id: str  # the clip id
    rel: str  # where it is on the target, relative to its root
    bytes: int
    sha256: str  # of what was sent (the ciphertext)
    at: float  # when the copy was verified
    target: str  # the target's fingerprint

    @property
    def day(self) -> str:
        return self.rel.split("/")[-2] if self.rel.count("/") >= 2 else ""


def manifest_path(dataset: Path) -> Path:
    return dataset / STATE_DIR / MANIFEST_FILE


def load(dataset: Path, *, target: str | None = None) -> dict[str, Copied]:
    """clip id → its copy (the latest line wins); bad lines are skipped."""
    found: dict[str, Copied] = {}
    try:
        lines = manifest_path(dataset).read_text(encoding="utf-8").splitlines()
    except OSError:
        return found
    for line in lines:
        try:
            data = json.loads(line)
            copied = Copied(
                id=str(data["id"]), rel=str(data["rel"]), bytes=int(data["bytes"]),
                sha256=str(data["sha256"]), at=float(data["at"]), target=str(data["target"]),
            )  # fmt: skip
        except (ValueError, KeyError, TypeError):
            continue
        if target is None or copied.target == target:
            found[copied.id] = copied
    return found


def copied_ids(dataset: Path) -> set[str]:
    """Clips with a verified copy on any target (the pruner's preference)."""
    return set(load(dataset))


def add(dataset: Path, copied: Copied) -> None:
    path = manifest_path(dataset)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(asdict(copied), separators=(",", ":")) + "\n")


def compact(dataset: Path, keep: Callable[[Copied], bool]) -> int:
    """Rewrite with only the lines `keep` wants (atomically); returns how many went."""
    path = manifest_path(dataset)
    entries = load(dataset)
    kept = [entry for entry in entries.values() if keep(entry)]
    try:
        total = len(path.read_text(encoding="utf-8").splitlines())
    except OSError:
        return 0
    if total == len(kept):
        return 0
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        "".join(json.dumps(asdict(e), separators=(",", ":")) + "\n" for e in kept),
        encoding="utf-8",
    )
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    tmp.replace(path)
    return total - len(kept)
