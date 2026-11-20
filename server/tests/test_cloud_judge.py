"""The cloud judge (docs/cloud-judge.md, ADR-0026): the Claude client, the router "local
filters, cloud judges candidates", the privacy rules for a cloud judge, and `vidette eval
alerts --cloud-judge`.

Every Anthropic client here is `StubAnthropic`: it records the request the SDK would send
and answers from a script. No test opens a connection to Anthropic or needs a key.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest
from anthropic.types import Message
from test_clipfolder import collected_clip
from test_eval_alerts import config as alerts_config
from test_eval_alerts import seeded

from vidette.__main__ import main
from vidette.clipfolder import clip_incident
from vidette.core.config import (
    ClipFolderConfig,
    VidetteConfig,
    VlmBackend,
    designed_feature_warnings,
)
from vidette.core.events import InProcessEventBus
from vidette.db import Database
from vidette.eval.dataset import load_dataset
from vidette.events.intake import EventIntake
from vidette.people.report import PeopleReport, SeenPerson
from vidette.verdicts.base import Case, LevelText, PolicyText, Verdict
from vidette.verdicts.frames import frame_set, to_jpegs
from vidette.verdicts.routed import RoutedJudge, is_candidate, routed
from vidette.verdicts.vlm import VlmJudge
from vidette.verdicts.worker import VerdictWorker
from vidette.vlm import claude
from vidette.vlm.budget import MemoryLedger
from vidette.vlm.claude import ClaudeClient, sdk_client
from vidette.vlm.client import VlmError
from vidette.vlm.clients import make_client
from vidette.vlm.endpoint import VlmEndpoint, endpoint_for

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE = REPO_ROOT / "datasets" / "synthetic-sample"
KEY = "sk-ant-test-0123456789abcdef"
PRICES = {
    "usd_per_mtok_in": 0.10, "usd_per_mtok_out": 0.50,
    "usd_per_mtok_cache_read": 0.01, "usd_per_mtok_cache_write": 0.125,
}  # fmt: skip
REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


# --- the stub SDK ------------------------------------------------------------------------


def message(
    data: dict[str, Any] | str,
    *,
    stop: str = "end_turn",
    usage: tuple[int, int, int, int] = (900, 60, 0, 0),  # in, out, cache read, cache write
    category: str | None = None,
) -> Message:
    text = data if isinstance(data, str) else json.dumps(data)
    content: list[dict[str, Any]] = [{"type": "thinking", "thinking": "", "signature": "s"}]
    if text:
        content.append({"type": "text", "text": text})
    return Message.model_validate(
        {
            "id": "msg_test", "type": "message", "role": "assistant",
            "model": "claude-haiku-5-5", "content": content, "stop_reason": stop,
            "stop_sequence": None,
            "stop_details": (
                {"type": "refusal", "category": category, "explanation": None}
                if stop == "refusal" else None
            ),
            "usage": {
                "input_tokens": usage[0], "output_tokens": usage[1],
                "cache_read_input_tokens": usage[2], "cache_creation_input_tokens": usage[3],
            },
        }
    )  # fmt: skip


Script = Callable[[dict[str, Any]], Message | BaseException]


def silent(_params: dict[str, Any]) -> Message:
    return message({"decision": "silent", "label": "nothing", "description": "-",
                    "confidence": 0.7})  # fmt: skip


@dataclass
class StubAnthropic:
    """Plays `anthropic.AsyncAnthropic`: `messages.create(**params)` and `close()`."""

    script: Script = silent
    requests: list[dict[str, Any]] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    closed: bool = False

    @property
    def messages(self) -> StubAnthropic:
        return self

    async def create(self, **params: Any) -> Message:
        self.requests.append(params)
        found = self.script(params)
        if isinstance(found, BaseException):
            raise found
        return found

    async def close(self) -> None:
        self.closed = True

    def factory(self, endpoint: VlmEndpoint, key: str) -> Any:
        self.keys.append(key)
        return self


def texts(params: dict[str, Any]) -> str:
    blocks = params["messages"][0]["content"]
    return params["system"] + "".join(b["text"] for b in blocks if b["type"] == "text")


def images(params: dict[str, Any]) -> list[bytes]:
    blocks = params["messages"][0]["content"]
    return [base64.b64decode(b["source"]["data"]) for b in blocks if b["type"] == "image"]


def cloud_config(**cloud: Any) -> VidetteConfig:
    values: dict[str, Any] = {"preset": "anthropic", "prices": PRICES}
    values.update(cloud)
    return VidetteConfig.model_validate({"understanding": {"vlm": {"cloud": values}}})


def claude_endpoint(**cloud: Any) -> VlmEndpoint:
    return endpoint_for(cloud_config(**cloud), VlmBackend.cloud)


def claude_client(
    stub: StubAnthropic, endpoint: VlmEndpoint | None = None, ledger: Any = None
) -> ClaudeClient:
    return ClaudeClient(
        endpoint or claude_endpoint(api_key=KEY), ledger=ledger or MemoryLedger(),
        sdk=stub.factory,
    )  # fmt: skip


SCHEMA = {"type": "object", "properties": {"x": {"type": "number"}}, "required": ["x"],
          "additionalProperties": False}  # fmt: skip


async def ask(client: ClaudeClient, **extra: Any) -> Any:
    values: dict[str, Any] = {
        "system": "sys", "text": "POLICY\n\nfacts", "images": [b"\xff\xd8one", b"\xff\xd8two"],
        "schema": SCHEMA, "schema_name": "t",
    }  # fmt: skip
    values.update(extra)
    return await client.ask(**values)


# --- config ------------------------------------------------------------------------------


def test_the_anthropic_preset_needs_no_key_at_start_and_has_its_own_defaults() -> None:
    cloud = cloud_config().understanding.vlm.cloud
    assert cloud is not None and cloud.api == "anthropic"
    assert cloud.resolved_model == "claude-haiku-5-5"
    assert cloud.resolved_base_url == "https://api.anthropic.com"
    assert (cloud.max_output_tokens, cloud.timeout_s, cloud.effort) == (2048, 30.0, "low")
    mine = cloud_config(max_output_tokens=900, effort="medium").understanding.vlm.cloud
    assert mine is not None and (mine.max_output_tokens, mine.effort) == (900, "medium")
    endpoint = claude_endpoint(api_key_file="~/k.key", max_usd_per_day=2)
    assert endpoint.api == "anthropic" and endpoint.vendor == "Anthropic"
    assert endpoint.api_key_file == Path("~/k.key").expanduser()
    assert endpoint.max_usd_per_day == 2 and endpoint.max_retries == 2


@pytest.mark.parametrize(
    ("data", "error"),
    [
        ({"understanding": {"vlm": {"cloud": {"preset": "openai"}}}}, "api_key is required"),
        ({"understanding": {"vlm": {"cloud": {"preset": "openai", "api_key": "k",
                                              "api_key_file": "/k"}}}}, "anthropic preset only"),
        ({"understanding": {"vlm": {"cloud": {"preset": "gemini", "api_key": "k",
                                              "effort": "low"}}}}, "anthropic preset only"),
        ({"understanding": {"judge": {"mode": "cloud"}}}, "no cloud: section"),
        ({"understanding": {"judge": {"mode": "compare"}}}, "no cloud: section"),
        ({"understanding": {"judge": {"cloud_for": "candidates"}}}, "cloud_for became mode"),
        ({"understanding": {"judge": {"escalate": False}}}, "escalate became decides"),
        ({"understanding": {"vlm": {"cloud": {"preset": "anthropic"}},
                            "judge": {"candidates": ["persons"]}}}, "not pre-filter reasons"),
        ({"understanding": {"vlm": {"cloud": {"preset": "anthropic"}}},
          "assistant": {"backend": "cloud"}}, "use assistant.backend: local"),
    ],
)  # fmt: skip
def test_config_mistakes_name_the_fix(data: dict[str, Any], error: str) -> None:
    with pytest.raises(ValueError, match=error):
        VidetteConfig.model_validate(data)


def test_validate_says_what_leaves_and_what_is_missing(tmp_path: Path) -> None:
    key_file = tmp_path / "anthropic.key"
    config = VidetteConfig.model_validate(
        {
            "understanding": {
                "vlm": {"backend": "local",
                        "cloud": {"preset": "anthropic", "api_key_file": str(key_file)}},
                "judge": {"mode": "cloud"},
            }
        }
    )  # fmt: skip
    said = " | ".join(designed_feature_warnings(config))
    assert "does not exist yet" in said and "names of known people never go" in said
    assert "needs understanding.triage" in said
    key_file.write_text(KEY)
    key_file.chmod(0o644)
    said = " | ".join(designed_feature_warnings(config))
    assert "chmod 600" in said and KEY not in said


# --- the Claude client ---------------------------------------------------------------------


async def test_request_shape_cache_tokens_cost_and_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stub = StubAnthropic(lambda _p: message({"x": 1}, usage=(300, 80, 600, 0)))
    ledger = MemoryLedger()
    client = claude_client(stub, ledger=ledger)
    with caplog.at_level(logging.INFO, logger="vidette.vlm.claude"):
        answer = await ask(client, cache_prefix="POLICY\n\n")
    params = stub.requests[0]
    assert params["model"] == "claude-haiku-5-5" and params["max_tokens"] == 2048
    assert params["system"] == "sys"
    assert params["output_config"] == {
        "format": {"type": "json_schema", "schema": SCHEMA},
        "effort": "low",
    }
    blocks = params["messages"][0]["content"]
    assert blocks[0] == {"type": "text", "text": "POLICY\n\n",
                         "cache_control": {"type": "ephemeral"}}  # fmt: skip
    assert blocks[1] == {"type": "text", "text": "facts"}
    assert images(params) == [b"\xff\xd8one", b"\xff\xd8two"]
    assert blocks[2]["source"]["media_type"] == "image/jpeg"
    assert "temperature" not in params and "thinking" not in params
    assert answer.data == {"x": 1} and answer.calls == 1 and answer.images == 2
    assert (answer.tokens_in, answer.tokens_cached, answer.tokens_out) == (900, 600, 80)
    assert answer.usd == pytest.approx(300 * 0.10e-6 + 600 * 0.01e-6 + 80 * 0.50e-6)
    today = await ledger.today("cloud")
    assert today.calls == 1 and today.usd == pytest.approx(answer.usd)
    logged = caplog.text
    assert "claude claude-haiku-5-5: 900 tokens in (600 from cache" in logged
    assert KEY not in logged and stub.keys == [KEY]


async def test_without_a_matching_prefix_the_text_is_one_block() -> None:
    stub = StubAnthropic(lambda _p: message({"x": 1}))
    await ask(claude_client(stub), cache_prefix="something else")
    blocks = stub.requests[0]["messages"][0]["content"]
    assert blocks[0] == {"type": "text", "text": "POLICY\n\nfacts"}


async def test_the_key_comes_from_the_file_then_the_environment_and_is_never_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    key_file = tmp_path / "anthropic.key"
    stub = StubAnthropic(lambda _p: message({"x": 1}))
    ledger = MemoryLedger()
    client = claude_client(stub, claude_endpoint(api_key_file=str(key_file)), ledger)
    with pytest.raises(VlmError) as missing:
        await ask(client)
    assert missing.value.kind == "auth" and not missing.value.sent
    assert str(key_file) in str(missing.value)
    assert stub.requests == [] and (await ledger.today("cloud")).calls == 0
    key_file.write_text(f"{KEY}\n")
    key_file.chmod(0o640)
    with caplog.at_level(logging.WARNING, logger="vidette.vlm.claude"):
        await ask(client)
        await ask(client)
    assert stub.keys == [KEY]  # one SDK client while the key stays the same
    assert caplog.text.count("chmod 600") == 1 and KEY not in caplog.text
    key_file.unlink()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-env")
    await ask(client)
    assert stub.keys == [KEY, "sk-ant-from-env"]


def _status(cls: type[anthropic.APIStatusError], code: int) -> anthropic.APIStatusError:
    response = httpx2.Response(code, request=REQUEST)
    return cls(f"failed with key {KEY}", response=response, body=None)


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (anthropic.APITimeoutError(request=REQUEST), "timeout"),
        (anthropic.APIConnectionError(request=REQUEST), "network"),
        (_status(anthropic.AuthenticationError, 401), "auth"),
        (_status(anthropic.PermissionDeniedError, 403), "auth"),
        (_status(anthropic.NotFoundError, 404), "not_found"),
        (_status(anthropic.RateLimitError, 429), "rate_limited"),
        (_status(anthropic.InternalServerError, 529), "server"),
        (_status(anthropic.BadRequestError, 400), "server"),
    ],
)
async def test_sdk_errors_become_typed_errors_that_never_carry_the_key(
    error: BaseException, kind: str
) -> None:
    ledger = MemoryLedger()
    client = claude_client(StubAnthropic(lambda _p: error), ledger=ledger)
    with pytest.raises(VlmError) as found:
        await ask(client)
    assert found.value.kind == kind and found.value.sent
    assert KEY not in str(found.value)
    assert (await ledger.today("cloud")).calls == 1  # a request that went out counts


async def test_a_refusal_and_a_cut_answer_are_errors_not_answers() -> None:
    refused = StubAnthropic(lambda _p: message("", stop="refusal", category="cyber"))
    with pytest.raises(VlmError, match="cyber") as found:
        await ask(claude_client(refused))
    assert found.value.kind == "refused"
    cut = StubAnthropic(lambda _p: message("", stop="max_tokens"))
    with pytest.raises(VlmError, match="max_output_tokens 2048") as found:
        await ask(claude_client(cut))
    assert found.value.kind == "bad_answer"


async def test_the_day_stops_at_its_dollar_cap_before_any_request() -> None:
    ledger = MemoryLedger()
    await ledger.add("cloud", calls=3, usd=2.5)
    stub = StubAnthropic()
    client = claude_client(stub, claude_endpoint(api_key=KEY, max_usd_per_day=2.5), ledger)
    with pytest.raises(VlmError, match="daily VLM spend reached") as found:
        await ask(client)
    assert found.value.kind == "budget" and stub.requests == []


def test_without_the_sdk_the_client_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(__import__("sys").modules, "anthropic", None)
    with pytest.raises(VlmError, match=r"vidette\[anthropic\]") as found:
        sdk_client(claude_endpoint(api_key=KEY), KEY)
    assert found.value.kind == "unavailable" and not found.value.sent


def test_the_factory_picks_the_client_by_the_endpoint() -> None:
    assert isinstance(make_client(claude_endpoint(), ledger=MemoryLedger()), ClaudeClient)
    local = endpoint_for(VidetteConfig(), VlmBackend.local)
    assert not isinstance(make_client(local, ledger=MemoryLedger()), ClaudeClient)


# --- the router ----------------------------------------------------------------------------


@dataclass
class FakeJudge:
    name: str
    answer: Callable[[Case], Verdict]
    seen: list[Case] = field(default_factory=list)

    @property
    def description(self) -> str:
        return self.name

    async def judge(self, case: Case, policy: PolicyText) -> Verdict:
        self.seen.append(case)
        return self.answer(case)


def said(label: str, *, alert: bool, cost: float | None = 0.0, calls: int = 1) -> Verdict:
    return Verdict(alert=alert, label=label, confidence=0.9, vlm_calls=calls,
                   cost_usd=cost, rationale=label)  # fmt: skip


def failed(kind: str) -> Verdict:
    return Verdict(alert=False, abstained=True, error=kind, rationale=f"{kind}: no answer")


PERSON = {"class": "now", "reason": "person", "why": "a person"}
CAR = {"class": "now", "reason": "vehicle", "why": "a vehicle moves"}
POLICY = PolicyText("home", "a house")


def a_case(triage: dict[str, Any] | None) -> Case:
    dataset = load_dataset(SAMPLE)
    return dataclasses.replace(dataset.case(dataset.labels.entries[0]), triage=triage)


def test_candidates_are_what_the_pre_filter_judges_first_for_a_listed_reason() -> None:
    reasons = frozenset({"person", "possible_person"})
    assert is_candidate(PERSON, reasons)
    assert is_candidate({"class": "now", "reason": "early_possible_person"}, reasons)
    assert not is_candidate(CAR, reasons)
    assert not is_candidate({"class": "later", "reason": "person"}, reasons)
    assert not is_candidate(None, reasons)


async def test_candidates_go_to_the_cloud_and_other_clips_to_the_local_model() -> None:
    local = FakeJudge("vlm-local", lambda _c: said("passer_by", alert=False))
    cloud = FakeJudge("vlm-cloud", lambda _c: said("door_try", alert=True, cost=0.0007))
    judge = RoutedJudge(local, cloud, frozenset({"person"}))
    verdict = await judge.judge(a_case(PERSON), POLICY)
    assert verdict.label == "door_try" and verdict.route == "cloud" and not local.seen
    verdict = await judge.judge(a_case(CAR), POLICY)
    assert verdict.label == "passer_by" and verdict.route == "local" and len(cloud.seen) == 1
    verdict = await judge.judge(a_case(None), POLICY)
    assert verdict.route == "local" and len(cloud.seen) == 1
    assert (judge.status.cloud, judge.status.local) == (1, 2)
    assert judge.name == "vlm-local+cloud"


async def test_a_local_alert_on_another_clip_is_checked_by_the_cloud() -> None:
    local = FakeJudge("vlm-local", lambda _c: said("car_tampering", alert=True, cost=0.0))
    cloud = FakeJudge("vlm-cloud", lambda _c: said("passer_by", alert=False, cost=0.0008))
    judge = RoutedJudge(local, cloud, frozenset({"person"}), decides="cloud")
    verdict = await judge.judge(a_case(CAR), POLICY)
    assert not verdict.alert and verdict.label == "passer_by"
    assert verdict.route == "cloud: checked a local alert (car_tampering)"
    assert verdict.vlm_calls == 2 and verdict.cost_usd == pytest.approx(0.0008)
    assert [(o.judge, o.alert) for o in verdict.opinions] == [("cloud", False), ("local", True)]
    # decides: either (the default): the cloud's "no" does not stop the local alert
    either = RoutedJudge(local, cloud, frozenset({"person"}))
    kept_alert = await either.judge(a_case(CAR), POLICY)
    assert kept_alert.alert and kept_alert.label == "car_tampering" and len(cloud.seen) == 2
    assert kept_alert.route == "local: cloud check disagreed (passer_by)"
    unsure = FakeJudge("vlm-cloud", lambda _c: Verdict(alert=False, abstained=True))
    kept = await RoutedJudge(local, unsure, frozenset()).judge(a_case(CAR), POLICY)
    assert kept.alert and kept.route == "local: cloud check unsure"


async def test_when_the_cloud_cannot_answer_the_local_model_judges_and_says_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    local = FakeJudge("vlm-local", lambda _c: said("door_try", alert=True))
    cloud = FakeJudge("vlm-cloud", lambda _c: failed("auth"))
    times = iter([0.0, 10.0, 700.0, 710.0])
    judge = RoutedJudge(local, cloud, frozenset({"person"}), clock=lambda: next(times))
    with caplog.at_level(logging.INFO, logger="vidette.verdicts.routed"):
        first = await judge.judge(a_case(PERSON), POLICY)
        await judge.judge(a_case(PERSON), POLICY)
        await judge.judge(a_case(PERSON), POLICY)
    assert first.alert and first.label == "door_try" and first.route == "local: cloud auth"
    assert first.vlm_calls == 1  # the failed call was never sent: nothing counted
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2 and len(caplog.records) == 3  # first, then after 10 minutes
    assert judge.status.fallbacks == 3 and judge.status.last_failure == "auth: no answer"
    # a local alert the cloud cannot check still goes out
    car = await judge.judge(a_case(CAR), POLICY)
    assert car.alert and car.route == "local: cloud check auth"


def test_the_router_is_built_only_for_the_local_backend_with_candidates() -> None:
    made: list[VlmBackend] = []

    def make(backend: VlmBackend) -> FakeJudge:
        made.append(backend)
        return FakeJudge(f"vlm-{backend.value}", lambda _c: said("x", alert=False))

    plain = cloud_config()
    assert isinstance(routed(plain, VlmBackend.local, make), FakeJudge)
    on = plain.model_copy(deep=True)
    on.understanding.judge.mode = "cloud"
    judge = routed(on, VlmBackend.local, make)
    assert isinstance(judge, RoutedJudge) and judge.candidates == frozenset(
        {"person", "possible_person", "light_motion", "camera_person"}
    )
    assert isinstance(routed(on, VlmBackend.cloud, make), FakeJudge)
    assert made == [VlmBackend.local, VlmBackend.local, VlmBackend.cloud, VlmBackend.cloud]


# --- privacy: what a cloud judge is sent ---------------------------------------------------


def known_alice(frames: int) -> PeopleReport:
    return PeopleReport(
        checked_at=datetime(2026, 11, 20, tzinfo=UTC), engine="test", threshold=0.4,
        enrolled=2, frames_checked=frames, frames_with_readable_faces=1,
        seen=[SeenPerson(n=1, status="known", person="p1", name="Alice", score=0.62,
                         frames=[0], face_px=120)],
    )  # fmt: skip


LEVEL_POLICY = PolicyText(
    "home", "a house",
    levels=(LevelText("critical", True, (("door_try", "someone tries the door"),)),
            LevelText("none", False, (("passer_by", "someone walks past"),))),
)  # fmt: skip


async def test_a_cloud_judge_never_hears_a_name_and_sees_only_the_clip_frames(
    tmp_path: Path,
) -> None:
    dataset = load_dataset(SAMPLE)
    entry = next(e for e in dataset.labels.entries if e.id == "door-handle-night")
    case = dataset.case(entry)
    # an enrolled person's reference photo: it must never be what a judge is sent
    people_dir = tmp_path / "people" / "p1"
    people_dir.mkdir(parents=True)
    (people_dir / "ref.jpg").write_bytes(b"\xff\xd8reference-photo")
    case = dataclasses.replace(case, people=known_alice(3), triage=PERSON)
    stub = StubAnthropic(
        lambda _p: message({"scenario": "door_try", "description": "A person pulls the door.",
                            "persons": 1, "first_person_frame": 1, "subject_frames": [1],
                            "confidence": 0.9})
    )  # fmt: skip
    client = claude_client(stub)
    cloud = VlmJudge(client=client, frames_per_call=2)
    verdict = await cloud.judge(case, LEVEL_POLICY)
    assert verdict.alert and verdict.label == "door_try"
    params = stub.requests[0]
    told = texts(params)
    assert "Alice" not in told and "p1" not in told
    assert "1 person the household enrolled as known" in told
    sent = images(params)
    assert len(sent) == 2  # frames_per_call: only the frames the decision needs
    chosen = await frame_set(case, 2, work_dir=tmp_path / "frames")
    expected = await to_jpegs(chosen.paths, max_side=client.endpoint.max_image_side)
    assert sent == expected
    assert b"reference-photo" not in b"".join(sent)
    # the same words to a local model name the person: the rule above is not vacuous
    local_stub = StubAnthropic(stub.script)
    local = ClaudeClient(
        dataclasses.replace(client.endpoint, backend=VlmBackend.local), ledger=MemoryLedger(),
        sdk=local_stub.factory,
    )  # fmt: skip
    await VlmJudge(client=local, frames_per_call=2).judge(case, LEVEL_POLICY)
    assert "Alice" in texts(local_stub.requests[0])
    # the policy (the part every call shares) is what is cached, nothing of the clip
    prefix = params["messages"][0]["content"][0]
    assert prefix["cache_control"] == {"type": "ephemeral"}
    assert prefix["text"].startswith('Policy "home"') and "Camera:" not in prefix["text"]


# --- the worker and `vidette eval alerts` ------------------------------------------------


async def test_the_worker_routes_by_the_pre_filter_and_keeps_the_route(tmp_path: Path) -> None:
    cfg = alerts_config(tmp_path)
    data = cfg.model_dump(mode="json", exclude_none=True)
    data["understanding"]["vlm"]["cloud"] = {"preset": "anthropic", "prices": PRICES}
    data["understanding"]["judge"] = {"mode": "cloud"}
    cfg = VidetteConfig.model_validate(data)
    db = Database(cfg.storage.database)
    await db.connect()
    try:
        bus = InProcessEventBus()
        intake = EventIntake(db, bus, media_dir=cfg.storage.media_dir)
        folder = ClipFolderConfig(path=tmp_path / "porch", camera="porch")
        incident = clip_incident(folder, collected_clip(tmp_path / "porch", "c1", camera="porch"))
        await intake.handle("incident.closed", incident.model_dump(mode="json"))
        row = await db.get_event_by_source(incident.source, incident.source_id)
        assert row is not None
        await db.update_event(row.id, intent={"triage": PERSON})
        local = FakeJudge("vlm-local", lambda _c: said("passer_by", alert=False))
        cloud = FakeJudge(
            "vlm-cloud",
            lambda _c: Verdict(alert=True, label="door_try", level="critical", confidence=0.9,
                               persons=1, vlm_calls=1, cost_usd=0.0006, tokens_in=3000,
                               tokens_out=90),
        )  # fmt: skip

        def make(backend: VlmBackend) -> FakeJudge:
            return local if backend is VlmBackend.local else cloud

        async def backend() -> VlmBackend:
            return VlmBackend.local

        async def emit(_kind: str, _payload: dict[str, Any]) -> None:
            return None

        worker = VerdictWorker(
            cfg, bus, db, emit=emit, backend=backend,
            judges=lambda b: routed(cfg, b, make), media_dir=cfg.storage.media_dir,
            max_age_s=math.inf,
        )  # fmt: skip
        judged = await worker.handle(incident)
    finally:
        await db.close()
    assert judged is not None and judged.state == "confirmed"
    record = (judged.intent or {})["verdicts"][0]
    assert record["route"] == "cloud" and record["cost_usd"] == pytest.approx(0.0006)
    assert (record["tokens_in"], record["tokens_out"], record["calls"]) == (3000, 90, 1)
    assert not local.seen and len(cloud.seen) == 1
    assert cloud.seen[0].triage == PERSON


def test_eval_alerts_runs_with_a_stub_cloud_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--cloud-judge MODEL`: the candidates go to Claude (a stub here), nothing else is
    called, the report says who judged and what it cost, and the replay is cached apart."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # the default key file: none
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))  # the eval's own ledger
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    stub = StubAnthropic(
        lambda _p: message({"scenario": "door_try", "description": "A person pulls the door.",
                            "persons": 1, "first_person_frame": 1, "subject_frames": [1],
                            "confidence": 0.9}, usage=(1200, 70, 0, 900))
    )  # fmt: skip
    monkeypatch.setattr(claude, "sdk_client", stub.factory)
    database = asyncio.run(
        seeded(tmp_path, {"door": [{"answer": "right"}],
                          "walk": [{"answer": "wrong", "reason": "passing"}]})
    )  # fmt: skip
    cfg = alerts_config(tmp_path, understanding={"triage": {"enabled": True, "detector": "none"}})
    cfg_file = tmp_path / "serve.yaml"
    cfg_file.write_text(json.dumps(cfg.model_dump(mode="json", exclude_none=True)))
    out = tmp_path / "eval"
    base = ["eval", "alerts", "--config", str(cfg_file), "--db", str(database), "--dir", str(out)]
    code = main([*base, "--cloud-judge", "claude-haiku-5-5",
                 # without a detector every clip is `unchecked`; here those are candidates
                 "--set", "understanding.judge.candidates=[unchecked]",
                 "--set", f"understanding.vlm.cloud.prices={json.dumps(PRICES)}"])  # fmt: skip
    assert code == 0
    report = capsys.readouterr().out
    assert "candidates cloud:claude-haiku-5-5" in report
    assert "who judged (per policy verdict): cloud 2" in report
    assert "cost of these verdicts: $0.000" in report
    assert "right alerts that would still fire (recall):   1/1" in report
    assert len(stub.requests) == 2 and stub.keys == [KEY]
    assert all(r["model"] == "claude-haiku-5-5" for r in stub.requests)
    stem = {p.name for p in (out / "replays").iterdir()}
    assert len(stem) == 1
    pipeline = (out / "replays" / stem.pop() / "pipeline.txt").read_text()
    assert "cloud judge: claude-haiku-5-5" in pipeline and KEY not in pipeline
    assert not (tmp_path / "home" / ".config").exists()  # nothing written to the key's home
