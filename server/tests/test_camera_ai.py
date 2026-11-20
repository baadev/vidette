"""The cameras' own detectors (ADR-0024): the Reolink client against a stub camera, the
evidence over a clip, the narrow rule, the watcher, and the pre-filter using it only when
`onboard_ai` says so."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_triage import ScriptedTriager, item

from vidette.cameraai.evidence import Sample, camera_rule, on_classes, summarize
from vidette.cameraai.reolink import (
    CameraApiError,
    Credentials,
    ReolinkApi,
    credentials_from_file,
)
from vidette.cameraai.watcher import CameraAiWatcher
from vidette.core.config import CameraAiConfig, ConfigError, VidetteConfig, VlmBackend
from vidette.core.events import InProcessEventBus
from vidette.db import Database
from vidette.events.intake import EventIntake
from vidette.triage.observe import Observation
from vidette.triage.rules import Decision, Facts, TriageClass
from vidette.verdicts.base import Case, PolicyText, Verdict
from vidette.verdicts.worker import VerdictWorker

SECRET = "s3cret-pass"


class StubCamera:
    """A Reolink-like /api.cgi: Login, GetAiState, GetDevInfo, Logout."""

    def __init__(self, *, state: dict[str, Any] | None = None, password: str = SECRET) -> None:
        self.password = password
        self.state = state or {}
        self.tokens = 0
        self.calls: list[str] = []
        self.expire_next = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        cmd = request.url.params["cmd"]
        self.calls.append(cmd)
        body = json.loads(request.content)[0]
        if cmd == "Login":
            user = body["param"]["User"]
            if user["password"] != self.password:
                return self._error(cmd, -7, "login failed")
            self.tokens += 1
            return self._ok(cmd, {"Token": {"leaseTime": 3600, "name": f"tok{self.tokens}"}})
        if request.url.params.get("token") != f"tok{self.tokens}" or self.expire_next:
            self.expire_next = False
            return self._error(cmd, -6, "please login first")
        if cmd == "GetAiState":
            return self._ok(cmd, {"channel": 0, **self.state})
        if cmd == "GetDevInfo":
            return self._ok(cmd, {"DevInfo": {"model": "RLC-TEST", "firmVer": "v1"}})
        if cmd == "Logout":
            return self._ok(cmd, {"rspCode": 200})
        return self._error(cmd, -9, "not supported")

    @staticmethod
    def _ok(cmd: str, value: dict[str, Any]) -> httpx.Response:
        return httpx.Response(200, json=[{"cmd": cmd, "code": 0, "value": value}])

    @staticmethod
    def _error(cmd: str, code: int, detail: str) -> httpx.Response:
        return httpx.Response(
            200, json=[{"cmd": cmd, "code": 1, "error": {"rspCode": code, "detail": detail}}]
        )

    def api(self, password: str = SECRET) -> ReolinkApi:
        return ReolinkApi(
            "cam.test", Credentials("viewer", password),
            transport=httpx.MockTransport(self.handle),
        )  # fmt: skip


ON = {"alarm_state": 1, "support": 1}
OFF = {"alarm_state": 0, "support": 1}


async def test_client_logs_in_reads_state_and_logs_in_again_on_a_stale_token() -> None:
    camera = StubCamera(state={"people": ON, "vehicle": OFF, "dog_cat": OFF})
    api = camera.api()
    state = await api.ai_state()
    assert on_classes(state) == frozenset({"people"})
    camera.expire_next = True
    assert (await api.device_info())["model"] == "RLC-TEST"
    assert camera.calls == ["Login", "GetAiState", "GetDevInfo", "Login", "GetDevInfo"]
    await api.aclose()
    assert camera.calls[-1] == "Logout"


async def test_a_refused_login_never_shows_the_password() -> None:
    api = StubCamera().api(password="wrong-" + SECRET)
    with pytest.raises(CameraApiError) as caught:
        await api.ai_state()
    assert "login" in str(caught.value) and SECRET not in str(caught.value)
    assert SECRET not in repr(Credentials("viewer", SECRET))
    await api.aclose()


def test_credentials_come_from_a_key_value_file(tmp_path: Path) -> None:
    path = tmp_path / "cam.env"
    path.write_text(f"REOLINK_USER=viewer\nREOLINK_PASS='{SECRET}'\n")
    assert credentials_from_file(path) == Credentials("viewer", SECRET)
    path.write_text("REOLINK_USER=viewer\n")
    with pytest.raises(CameraApiError, match="REOLINK_PASS"):
        credentials_from_file(path)


def test_summary_says_what_was_seen_how_long_and_whether_it_covers_the_clip() -> None:
    samples = [Sample(100.0 + i, frozenset({"dog_cat"} if 3 <= i <= 6 else ())) for i in range(10)]
    found = summarize(samples, 100.0, 110.0, every_s=1.0, source="reolink")
    assert found["dog_cat"] and not found["people"] and not found["vehicle"]
    assert found["seconds"] == {"dog_cat": 4.0} and found["covered"]
    sparse = summarize(samples[:3], 100.0, 110.0, every_s=1.0, source="reolink")
    assert not sparse["covered"], "three answers for ten seconds say nothing"


@pytest.mark.parametrize(
    ("record", "person", "expected"),
    [
        ({"people": True, "dog_cat": True, "covered": True}, 0.0, "camera_person"),
        ({"people": False, "dog_cat": True, "covered": True}, 0.1, "camera_animal"),
        ({"people": False, "dog_cat": True, "covered": True}, 0.5, None),  # ours saw someone
        ({"people": False, "dog_cat": True, "covered": False}, 0.0, None),  # gaps
        ({"people": False, "dog_cat": False, "vehicle": True, "covered": True}, 0.0, None),
        (None, 0.0, None),
    ],
)
def test_the_rule_is_narrow(record: dict[str, Any] | None, person: float, expected: str) -> None:
    rule = camera_rule(record, person, animal_max_person=0.35)
    assert (rule.reason if rule else None) == expected


def _settings(onboard_ai: bool = False, **extra: Any) -> CameraAiConfig:
    camera = {"host": "cam.test", "credentials_file": "/dev/null", "onboard_ai": onboard_ai}
    return CameraAiConfig.model_validate({"cameras": {"cam-now": camera}, **extra})


async def test_watcher_keeps_answers_and_a_dead_camera_never_raises() -> None:
    camera = StubCamera(state={"dog_cat": ON})
    now = [1000.0]
    watcher = CameraAiWatcher(_settings(), sources={"cam-now": camera.api()}, clock=lambda: now[0])
    for _ in range(5):
        await watcher.poll_once("cam-now")
        now[0] += 1.0
    found = await watcher.evidence("cam-now", 1001.0, 1003.0)
    assert found is not None and found["dog_cat"] and found["covered"]
    assert await watcher.evidence("other", 1001.0, 1003.0) is None
    assert not watcher.uses("cam-now")
    camera.password = "changed"  # the camera stops letting us in
    camera.expire_next = True
    with pytest.raises(CameraApiError):
        await watcher.poll_once("cam-now")
    await watcher.stop()


def test_config_refuses_a_url_or_user_in_the_host() -> None:
    with pytest.raises(ValueError, match="address or name only"):
        CameraAiConfig.model_validate(
            {"cameras": {"door": {"host": "admin@cam", "credentials_file": "/dev/null"}}}
        )
    with pytest.raises((ValueError, ConfigError)):
        _settings(poll_every="0.1s")


class FixedHint:
    def __init__(self, record: dict[str, Any] | None, *, use: bool) -> None:
        self.record = record
        self.use = use

    def uses(self, camera: str) -> bool:
        return self.use

    @property
    def animal_max_person(self) -> float:
        return 0.35

    async def evidence(
        self, camera: str, started_at: float, ended_at: float | None
    ) -> dict[str, Any] | None:
        return self.record


class PersonTriager(ScriptedTriager):
    """Says "a person" with a weak detector score (0.25): a cat the detector half-saw."""

    async def decide(
        self, case: Case, *, camera: str, partial: bool = False
    ) -> tuple[Decision, Observation]:
        decision, observation = await super().decide(case, camera=camera, partial=partial)
        return Decision(decision.klass, "maybe a person", "possible_person",
                        Facts(person=0.25)), observation  # fmt: skip


class AlertJudge:
    name = "vlm-local"
    description = "always a person at the house"

    def __init__(self) -> None:
        self.seen = 0

    async def judge(self, case: Case, policy: PolicyText) -> Verdict:
        self.seen += 1
        return Verdict(alert=True, confidence=0.9, rationale="a person", label="person")


async def _emit(kind: str, payload: dict[str, Any]) -> None:
    return None


async def _worker(
    tmp_path: Path, hint: FixedHint
) -> tuple[VerdictWorker, AlertJudge, Database, EventIntake]:
    cfg = VidetteConfig.model_validate(
        {
            "storage": {"media_dir": str(tmp_path / "media"), "database": str(tmp_path / "v.db")},
            "understanding": {"triage": {"enabled": True}},
            "policies": [{"name": "home", "description": "the house"}],
        }
    )
    db = Database(cfg.storage.database)
    await db.connect()
    bus = InProcessEventBus()
    intake = EventIntake(db, bus, media_dir=cfg.storage.media_dir)
    judge = AlertJudge()

    async def backend() -> VlmBackend:
        return VlmBackend.local

    worker = VerdictWorker(
        cfg, bus, db, emit=_emit, backend=backend, judges=lambda _b: judge,
        media_dir=cfg.storage.media_dir, triage=PersonTriager(), camera_ai=hint,
    )  # fmt: skip
    return worker, judge, db, intake


ANIMAL = {"people": False, "vehicle": False, "dog_cat": True, "covered": True, "polls": 12}


async def test_an_animal_the_camera_saw_is_not_judged_only_with_onboard_ai(
    tmp_path: Path,
) -> None:
    for use, judged in ((False, 1), (True, 0)):
        worker, judge, db, intake = await _worker(tmp_path / str(use), FixedHint(ANIMAL, use=use))
        clip = item("cam-now")
        await intake.handle("incident.closed", clip.model_dump(mode="json"))
        klass = await worker.triage(clip)
        if klass is not TriageClass.skip:  # as the worker's queue does
            await worker.handle(clip)
        row = await db.get_event_by_source(clip.source, clip.source_id)
        assert row is not None and row.intent is not None
        assert row.intent["camera_ai"]["dog_cat"], "the evidence is kept either way"
        assert judge.seen == judged
        if use:
            assert klass is TriageClass.skip and row.state == "observed"
            assert row.intent["triage"]["reason"] == "camera_animal"
            assert row.intent["triage"]["camera"]["class"] == "now"
        else:
            assert row.state == "confirmed"
        await db.close()


async def test_a_person_the_camera_saw_is_judged_first(tmp_path: Path) -> None:
    person = {**ANIMAL, "people": True}
    worker, _judge, db, intake = await _worker(tmp_path, FixedHint(person, use=True))
    clip = item("cam-later")
    await intake.handle("incident.closed", clip.model_dump(mode="json"))
    assert await worker.triage(clip) is TriageClass.now
    row = await db.get_event_by_source(clip.source, clip.source_id)
    assert row is not None and row.intent is not None
    assert row.intent["triage"]["reason"] == "camera_person"
    await db.close()


def test_no_camera_ai_without_cameras() -> None:
    assert VidetteConfig().understanding.camera_ai.cameras == {}
    assert time.time() > 0
