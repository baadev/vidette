"""The whole clip an early alert promised («весь ролик пришлю в это сообщение», 18.11)
goes before every other clip, is never dropped as too old, and is released as it is when
the judge does not deliver it in time."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from test_verdicts_worker import ALERT, incident, observed
from test_verdicts_worker import setup as worker_setup

from vidette.core.events import EventState
from vidette.core.incidents import Incident
from vidette.verdicts.base import Verdict


async def early_alert(tmp_path: Path, **worker: Any) -> tuple[Any, Any, Any, Any, Incident]:
    w, judge, db, bus, intake = await worker_setup(tmp_path, ALERT)
    for key, value in worker.items():
        setattr(w, key, value)
    whole = incident()
    early = whole.model_copy(update={"partial": True})
    await intake.handle("incident.updated", early.model_dump(mode="json"))
    row = await w.handle(early)
    assert row is not None and row.state == "confirmed"
    await observed(intake, whole)
    return w, judge, db, bus, whole


async def test_the_promised_clip_goes_before_newer_clips_and_never_expires(
    tmp_path: Path,
) -> None:
    w, _judge, db, _bus, whole = await early_alert(tmp_path)
    assert await w._sent_early(whole)
    newer = [incident(ended_ago=1.0), incident(ended_ago=0.5)]
    w._alert_clips[whole.key] = whole
    w._enqueue(whole, -1)
    for other in newer:
        w._enqueue(other, 0)
    w._clock = lambda: time.time() + 3600  # an hour later: everything else is too old
    taken = w.next_incident(w._pending)
    assert taken is not None and taken.key == whole.key, "first, and not expired"
    await db.close()


async def test_a_busy_judge_releases_the_promised_clip_in_time(tmp_path: Path) -> None:
    w, _judge, db, bus, whole = await early_alert(tmp_path, _alert_clip_wait_s=0.05)
    updated = bus.subscribe("event.updated")
    w._enqueue(whole, -1)
    w._watch_alert_clip(whole)  # the judge never gets to it: busy with other clips
    topic, payload = await asyncio.wait_for(updated.get(), 2)
    assert topic == "event.updated"
    row = await db.get_event(payload["id"])
    assert row is not None and row.state == EventState.confirmed.value and row.intent is not None
    assert row.intent["phase"] == "final" and "within" in row.intent["final"]["why"]
    assert whole.key not in w._pending and w.status.released == 1
    await db.close()


async def test_a_promised_clip_the_judge_skips_is_released(tmp_path: Path) -> None:
    w, _judge, db, bus, whole = await early_alert(tmp_path)
    updated = bus.subscribe("event.updated")
    w._alert_clips[whole.key] = whole
    w._max_age_s = 0.0  # the judge finds it too old and returns without a verdict
    assert await w.handle(whole) is None
    await w._release(whole, "the judge gave it no verdict")
    topic, _payload = await asyncio.wait_for(updated.get(), 2)
    assert topic == "event.updated" and w.status.released == 1
    await w._release(whole, "again")
    assert w.status.released == 1, "released once"
    await db.close()


async def test_the_judged_clip_is_not_released_again(tmp_path: Path) -> None:
    w, judge, db, _bus, whole = await early_alert(tmp_path)
    w._alert_clips[whole.key] = whole
    judge.verdict = Verdict(alert=False, confidence=0.8, rationale="A courier.")
    row = await w.handle(whole)
    assert row is not None and row.state == "dismissed"
    await w._release(whole, "the judge gave it no verdict")
    assert w.status.released == 0, "the judge delivered it: nothing to release"
    await db.close()
