"""Two judges, the local model and a cloud model (docs/cloud-judge.md, ADR-0026, ADR-0027).

`understanding.judge.mode` says who judges which clip while the local model is the judge,
and `decides` who wins when both judged a clip and disagree:

    mode: cloud    candidate ── cloud ── answered ──────────▶ its verdict
                                  └ no answer ──▶ local, said in the log
    mode: compare  candidate ── cloud ── answered ──────────▶ its verdict now; the local
                                  │                           model's opinion follows (the
                                  │                           worker asks for it: a second
                                  │                           opinion, never waited for)
                                  └ no answer ──▶ local now
                   (decides: local: both at once, the local verdict is the one awaited)
    both modes     other clip ── local ── an alert ──▶ the cloud checks it ──▶ arbitrate
                                     └ no alert ──▶ its verdict

"Candidates" are clips the pre-filter judges first for one of `candidates` (`Case.triage`,
decided locally before any judge): without the pre-filter no clip is one, and the cloud
only checks local alerts. "No answer" is a call that failed (no key, no SDK, no network, a
timeout, a refusal, the day's budget spent): `Verdict.error`. A judge that answered
`unsure` did answer, but has no opinion either way.

`arbitrate` weighs two verdicts: with `decides: either` an alert from either one counts
(the higher level when both alert), with `decides: cloud` or `local` that judge's verdict
stands unless it has no opinion, then the other's. The verdict that counts keeps both
opinions (`Verdict.opinions`, the cloud's first) and what both spent; `Verdict.route` says
how it was reached. Nothing is ever left unjudged because the cloud could not be reached,
and a local alert the cloud could not check still goes out.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from vidette.core.config import Decides, JudgeMode, VidetteConfig, VlmBackend
from vidette.verdicts.base import Case, Judge, JudgeKind, Opinion, PolicyText, Verdict

logger = logging.getLogger(__name__)

WARN_EVERY_S = 600.0  # the same failure is logged as a warning at most this often
SWITCHED_OFF = "off"  # the household switched the paid model off (ADR-0028): one judge
PENDING = "local pending"  # in a route: the local model's opinion follows


def is_candidate(triage: Mapping[str, Any] | None, reasons: frozenset[str]) -> bool:
    """Whether the pre-filter judges this clip first for one of `reasons` (an early
    window's reason carried over to its whole clip counts too)."""
    if not isinstance(triage, Mapping) or triage.get("class") != "now":
        return False
    return str(triage.get("reason") or "").removeprefix("early_") in reasons


def says_alert(verdict: Verdict, policy: PolicyText) -> bool:
    """The judge answered alert, sure enough for the policy's sensitivity."""
    return (
        verdict.error is None
        and not verdict.abstained
        and verdict.alert
        and (verdict.confidence is None or verdict.confidence >= policy.min_confidence)
    )


def answered(verdict: Verdict) -> bool:
    """The judge said alert or not: no failed call, not unsure."""
    return verdict.error is None and not verdict.abstained


def opinion_of(judge: JudgeKind, verdict: Verdict, policy: PolicyText) -> Opinion:
    return Opinion(
        judge=judge,
        alert=says_alert(verdict, policy),
        abstained=verdict.abstained and verdict.error is None,
        error=verdict.error,
        label=verdict.label,
        level=verdict.level,
        confidence=verdict.confidence,
        persons=verdict.persons,
        rationale=(verdict.rationale or "")[:300] or None,
        model=verdict.model,
        owner_wants=verdict.owner_wants,
    )


def _rank(policy: PolicyText, level: str | None) -> int:
    names = [lv.name for lv in policy.levels]
    return names.index(level) if level in names else len(names)


def choose(cloud: Verdict, local: Verdict, decides: Decides, policy: PolicyText) -> JudgeKind:
    """Whose verdict counts (see the module docstring)."""
    if decides == "either":
        cloud_alert, local_alert = says_alert(cloud, policy), says_alert(local, policy)
        if cloud_alert and local_alert:
            return "local" if _rank(policy, local.level) < _rank(policy, cloud.level) else "cloud"
        if cloud_alert or local_alert:
            return "cloud" if cloud_alert else "local"
        if answered(cloud):
            return "cloud"
        if answered(local) or (cloud.error is not None and local.error is None):
            return "local"
        return "cloud"
    first, other = (cloud, local) if decides == "cloud" else (local, cloud)
    if answered(first):
        return decides
    if answered(other) or first.error is not None:
        return "local" if decides == "cloud" else "cloud"
    return decides


def _merge(chosen: Verdict, other: Verdict, route: str) -> Verdict:
    """`chosen`, with what both judges spent added up and how it was reached."""
    costs = [v.cost_usd for v in (chosen, other) if v.cost_usd is not None]
    tokens_in = [v.tokens_in for v in (chosen, other) if v.tokens_in is not None]
    tokens_out = [v.tokens_out for v in (chosen, other) if v.tokens_out is not None]
    return chosen.model_copy(
        update={
            "vlm_calls": chosen.vlm_calls + other.vlm_calls,
            "images_sent": chosen.images_sent + other.images_sent,
            "latency_s": round((chosen.latency_s or 0.0) + (other.latency_s or 0.0), 3),
            "cost_usd": sum(costs) if costs else None,
            "tokens_in": sum(tokens_in) if tokens_in else None,
            "tokens_out": sum(tokens_out) if tokens_out else None,
            "route": route,
        }
    )


def combine(
    cloud: Verdict, local: Verdict, chosen: JudgeKind, policy: PolicyText, route: str
) -> Verdict:
    """The chosen verdict with both opinions and what both spent."""
    winner, other = (cloud, local) if chosen == "cloud" else (local, cloud)
    opinions = [opinion_of("cloud", cloud, policy), opinion_of("local", local, policy)]
    return _merge(winner, other, route).model_copy(update={"opinions": opinions})


def arbitrate(cloud: Verdict, local: Verdict, decides: Decides, policy: PolicyText) -> Verdict:
    """Two verdicts on one clip, weighed as `decides` says (the module docstring)."""
    chosen = choose(cloud, local, decides, policy)
    return combine(cloud, local, chosen, policy, f"{chosen} (both judged, {decides} decides)")


def first_stands(cloud: Verdict, local: Verdict, policy: PolicyText) -> Verdict:
    """A late second opinion with `decides: cloud`: the first verdict (the cloud's)
    stands and the local model's opinion is kept on it for scoring. One alert per event:
    a second opinion never makes one (not even after an unsure cloud) and never raises
    one; it may only settle a clip the cloud could not decide as not an alert."""
    chosen: JudgeKind = "cloud"
    if not answered(cloud) and answered(local) and not says_alert(local, policy):
        chosen = "local"
    return combine(cloud, local, chosen, policy, f"{chosen} (both judged, the first stands)")


def with_pending(cloud: Verdict, policy: PolicyText) -> Verdict:
    """The cloud's verdict, the local model's opinion to follow."""
    return cloud.model_copy(
        update={
            "route": f"cloud ({PENDING})",
            "opinions": [opinion_of("cloud", cloud, policy), Opinion(judge="local", pending=True)],
        }
    )


def pending_local(verdict: Verdict) -> bool:
    found = verdict.opinion("local")
    return found is not None and found.pending


@dataclass
class RouteStatus:
    """Since the start: who judged, and how often the cloud could not."""

    cloud: int = 0  # verdicts the cloud gave
    local: int = 0  # verdicts the local model gave (fallbacks included)
    checked: int = 0  # local alerts the cloud checked
    second: int = 0  # second opinions the local model gave (mode compare)
    fallbacks: int = 0  # cloud calls that failed, judged locally instead
    last_failure: str | None = None


@dataclass
class RoutedJudge:
    """A `Judge` over two: see the module docstring."""

    local: Judge
    cloud: Judge
    candidates: frozenset[str]
    mode: JudgeMode = "cloud"
    decides: Decides = "either"
    clock: Callable[[], float] = time.monotonic
    status: RouteStatus = field(default_factory=RouteStatus)
    _warned: tuple[str, float] | None = field(default=None, repr=False)

    @property
    def name(self) -> str:
        return f"{self.local.name}+cloud"

    @property
    def description(self) -> str:
        who = "both judge" if self.mode == "compare" else "the cloud judges"
        return (
            f"{self.local.description}; candidates: {who} ({self.cloud.description}); "
            f"{self.decides} decides"
        )

    def candidate(self, case: Case) -> bool:
        return is_candidate(case.triage, self.candidates)

    async def judge(self, case: Case, policy: PolicyText) -> Verdict:
        if case.second_opinion:  # the worker asks the local model for its opinion
            verdict = await self.local.judge(case, policy)
            self.status.second += 1
            return verdict.model_copy(update={"route": "local: second opinion"})
        if not self.candidate(case):
            return await self._local_first(case, policy)
        if self.mode == "compare" and self.decides == "local":
            return await self._both_now(case, policy)
        verdict = await self.cloud.judge(case, policy)
        if verdict.error is not None:
            self._failed(verdict, case, "judged locally")
            local = await self.local.judge(case, policy)
            self.status.local += 1
            route = f"local: cloud {verdict.error}"
            if verdict.error == SWITCHED_OFF:  # nobody to compare with: no opinions line
                return _merge(local, verdict, route)
            return combine(verdict, local, "local", policy, route)
        self.status.cloud += 1
        if self.mode == "compare" and not case.incident.partial:
            return with_pending(verdict, policy)  # an early window: the whole clip gets both
        return verdict.model_copy(update={"route": "cloud"})

    async def _both_now(self, case: Case, policy: PolicyText) -> Verdict:
        """`decides: local`: the local verdict is awaited, the cloud's comes meanwhile."""
        asked = asyncio.ensure_future(self.cloud.judge(case, policy))
        try:
            local = await self.local.judge(case, policy)
        except BaseException:
            asked.cancel()
            raise
        cloud = await asked
        self.status.local += 1
        if cloud.error is not None:
            self._failed(cloud, case, "the local verdict stands")
            if cloud.error == SWITCHED_OFF:
                return _merge(local, cloud, f"local: cloud {cloud.error}")
        else:
            self.status.cloud += 1
        return arbitrate(cloud, local, self.decides, policy)

    async def _local_first(self, case: Case, policy: PolicyText) -> Verdict:
        verdict = await self.local.judge(case, policy)
        self.status.local += 1
        if not says_alert(verdict, policy):
            return verdict.model_copy(update={"route": "local"})
        checked = await self.cloud.judge(case, policy)
        if checked.error is not None:
            self._failed(checked, case, "the local alert stands")
            route = f"local: cloud check {checked.error}"
            if checked.error == SWITCHED_OFF:
                return _merge(verdict, checked, route)
            return combine(checked, verdict, "local", policy, route)
        self.status.checked += 1
        chosen = choose(checked, verdict, self.decides, policy)
        if chosen == "cloud":
            route = f"cloud: checked a local alert ({verdict.label or 'alert'})"
        elif checked.abstained:  # the cloud cannot tell: the alert is not taken back for that
            route = "local: cloud check unsure"
        elif says_alert(checked, policy):
            route = "local: cloud check agreed"
        else:
            route = f"local: cloud check disagreed ({checked.label or '-'})"
        return combine(checked, verdict, chosen, policy, route)

    def _failed(self, verdict: Verdict, case: Case, then: str) -> None:
        """Counted, and logged: a warning the first time and when the reason changes or
        `WARN_EVERY_S` passed, else at INFO, so a missing key does not flood the log."""
        self.status.fallbacks += 1
        reason = (verdict.rationale or verdict.error or "no answer")[:200]
        self.status.last_failure = reason
        now = self.clock()
        kind = verdict.error or ""
        loud = self._warned is None or self._warned[0] != kind
        loud = loud or (self._warned is not None and now - self._warned[1] >= WARN_EVERY_S)
        if loud:
            self._warned = (kind, now)
        logger.log(
            logging.WARNING if loud else logging.INFO,
            "cloud judge gave no answer on %s (%s): %s; %s [%d since start]",
            case.incident.key, case.incident.camera, reason, then, self.status.fallbacks,
        )  # fmt: skip


def routed(
    config: VidetteConfig, backend: VlmBackend, make: Callable[[VlmBackend], Judge]
) -> Judge:
    """The judge for `backend` as the config routes it: with `understanding.judge.mode`
    `cloud` or `compare` and the local model chosen, a `RoutedJudge` over `make(local)` and
    `make(cloud)`; else `make(backend)`. The service and `vidette eval alerts` both build
    it here, so an eval measures what runs."""
    route = config.understanding.judge
    if (
        backend is not VlmBackend.local
        or not route.two_judges
        or config.understanding.vlm.cloud is None
    ):
        return make(backend)
    return RoutedJudge(
        local=make(VlmBackend.local),
        cloud=make(VlmBackend.cloud),
        candidates=frozenset(route.candidates),
        mode=route.mode,
        decides=route.decides,
    )
