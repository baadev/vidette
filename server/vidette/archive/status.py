"""The archive and vacation lines of the bot's /status (ADR-0035)."""

from __future__ import annotations

from datetime import datetime
from html import escape
from typing import Any

from vidette.archive.engine import read_state
from vidette.core.config import VidetteConfig
from vidette.telegram.i18n import t
from vidette.telegram.text import clock, plural
from vidette.units import format_size
from vidette.vacation import Vacation, read_vacation, vacation_path


def vacation_of(config: VidetteConfig) -> Vacation | None:
    return read_vacation(vacation_path(config.storage.database))


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def status_lines(config: VidetteConfig, now: float) -> list[str]:
    """Vacation, then the last archive run: what it copied, what is there, what failed."""
    lines: list[str] = []
    vacation = vacation_of(config)
    if vacation is not None:
        since = clock(vacation.since, now=now) if vacation.since > 0 else "?"
        lines.append(t("storage.vacation", since=since))
    archive = config.archive
    if not archive.enabled:
        return lines
    state = read_state(config)
    started = _number(state.get("started"))
    last = state.get("last") if isinstance(state.get("last"), dict) else None
    if state.get("running") and started is not None and now - started < 12 * 3600:
        lines.append(t("storage.running", since=clock(started, now=now)))
    elif last is None:
        lines.append(t("storage.never", window=archive.window))
    if last is None:
        return lines
    ended = _number(last.get("ended")) or _number(last.get("started")) or now
    copied = int(last.get("copied") or 0)
    left = int(last.get("left") or 0)
    if not state.get("running"):
        early = [str(c) for c in last.get("early") or [] if isinstance(c, str)]
        freed = int(last.get("local_freed") or 0) + int(last.get("made_room_bytes") or 0)
        lines.append(
            t(
                "storage.archive",
                when=clock(ended, now=now)
                + (t("storage.early", cameras=", ".join(_names(config, early))) if early else ""),
                clips=plural(copied, "n.clips"),
                size=format_size(int(last.get("copied_bytes") or 0)),
                left=(t("storage.left", n=left) if left else "")
                + (t("storage.freed", size=format_size(freed)) if early and freed else ""),
            )
        )
    if last.get("target_bytes") is not None:
        lines.append(
            t(
                "storage.there",
                days=_days(last.get("oldest_day"), ended),
                size=format_size(int(last.get("target_bytes") or 0)),
                free=format_size(int(last.get("target_free") or 0)),
            )
        )
    problem = last.get("error") or (
        last.get("stopped") if "failures" in str(last.get("stopped") or "") else None
    )
    if problem:
        lines.append(t("storage.problem", what=escape(str(problem))[:200]))
    return lines


def _names(config: VidetteConfig, cameras: list[str]) -> list[str]:
    """The bot's names for the cameras (ADR-0039's early runs say which called them)."""
    telegram = config.notifications.telegram
    names = telegram.camera_names if telegram is not None else {}
    return [escape(names.get(camera, camera)) for camera in cameras]


def _days(oldest: Any, at: float) -> int:
    if not isinstance(oldest, str):
        return 0
    try:
        first = datetime.strptime(oldest, "%Y-%m-%d").date()
    except ValueError:
        return 0
    return (datetime.fromtimestamp(at).date() - first).days + 1
