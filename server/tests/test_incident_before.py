"""Incident mode keeps the minute before the alert, out of the cameras' rings (ADR-0048):
`record_from` beside `since`, the collectors' spans and what a clip says when its ring no
longer held all of it."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

import pytest
from test_incident import an_event, config

from vidette.collect.continuous import (
    BEFORE_ALERT,
    INCIDENT_KEPT,
    held_reason,
    incident_spans,
)
from vidette.core.config import VidetteConfig
from vidette.core.events import InProcessEventBus
from vidette.db import Database
from vidette.incident.mode import IncidentMode, end_incident, read_incident, write_incident
from vidette.incident.service import IncidentService


def test_record_from_travels_in_the_file_and_never_moves_since(tmp_path: Path) -> None:
    path = tmp_path / "incident-mode.json"
    first = IncidentMode(since=1000.0, until=1600.0, event_id="a", camera="door",
                         record_from=940.0)  # fmt: skip
    write_incident(path, first, now=1000.0)
    read = read_incident(path)
    assert read is not None and read.since == 1000.0 and read.record_from == 940.0
    assert read.keep_from == 940.0
    later = IncidentMode(since=1100.0, until=1700.0, event_id="b", camera="street",
                         record_from=1040.0)  # fmt: skip
    merged = write_incident(path, later, now=1100.0)
    assert (merged.since, merged.record_from, merged.event_id) == (1000.0, 940.0, "b")
    assert end_incident(path, "b", 1000.0, now=1200.0)
    ended = read_incident(path)
    assert ended is not None and ended.record_from == 940.0 and ended.until == 1200.0
    # a file written before ADR-0048: no record_from, the collectors keep from `since`
    old = {"since": 5.0, "until": 9.0, "event_id": "x", "camera": "door"}
    path.write_text(json.dumps(old))
    plain = read_incident(path)
    assert plain is not None and plain.record_from is None and plain.keep_from == 5.0


def test_the_minute_before_the_alert_is_its_own_clips() -> None:
    # motion clips cut 100–110 and 130–140; the alert's clip began at 150; kept from 90
    spans = incident_spans(90.0, 200.0, [(100.0, 110.0), (130.0, 140.0)], since=150.0,
                           chunk_s=30.0)  # fmt: skip
    assert spans == [
        (90.0, 100.0, BEFORE_ALERT),
        (110.0, 130.0, BEFORE_ALERT),
        (140.0, 150.0, BEFORE_ALERT),
        (150.0, 180.0, INCIDENT_KEPT),
        (180.0, 200.0, INCIDENT_KEPT),
    ]


def test_a_clip_whose_ring_no_longer_held_its_start_says_so() -> None:
    first = datetime(2026, 1, 15, 9, 12, 40).timestamp()
    said = held_reason(BEFORE_ALERT, first - 20.0, first)
    assert said == f"{BEFORE_ALERT}; the ring held it only from 09:12:40"
    assert held_reason(BEFORE_ALERT, first - 1.0, first) == BEFORE_ALERT, "a key frame early"
    assert held_reason(INCIDENT_KEPT, first - 20.0, first) == INCIDENT_KEPT


async def test_an_alert_keeps_from_a_minute_before_its_clip(tmp_path: Path) -> None:
    cfg = config(tmp_path, look=False)
    db = Database(cfg.storage.database)
    await db.connect()
    now = time.time()
    alert = await an_event(db, "street", "street", now - 30, state="confirmed",
                           label="door_or_gate_attempt", level="critical")  # fmt: skip
    service = IncidentService(cfg, db, InProcessEventBus(), clock=lambda: now)
    await service.for_alert(alert)
    mode = read_incident(service.mode_path)
    assert mode is not None
    assert mode.since == alert.started_at, "the judge's context and the merge are unchanged"
    assert mode.record_from == pytest.approx(alert.started_at - 60.0)
    before = service.context("street", alert.started_at - 20.0)
    assert before is not None and "shortly after this clip began" in before
    await db.close()


def test_keep_before_defaults_to_a_minute_and_is_capped(tmp_path: Path) -> None:
    storage = {"media_dir": str(tmp_path), "database": str(tmp_path / "v.db")}
    cfg = VidetteConfig.model_validate({"storage": storage})
    assert cfg.incident.seconds("keep_before") == 60.0
    with pytest.raises(ValueError, match="keep_before"):
        VidetteConfig.model_validate({"storage": storage, "incident": {"keep_before": "11m"}})
