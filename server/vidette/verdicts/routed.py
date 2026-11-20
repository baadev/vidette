"""Local filters, cloud judges candidates (docs/cloud-judge.md, ADR-0026).

With `understanding.judge.cloud_for: candidates` and the local model as the judge, each
call goes to one of two judges:

    pre-filter: now, for a candidate reason ── cloud judge ── answered ──▶ its verdict
    (a person, by default)                        │
                                                  └ failed ──▶ local judge, said in the log
    any other clip ── local judge ── an alert ─(escalate)─▶ cloud judge ── answered ──▶ its
                                   │                            │              verdict
                                   └ no alert ──▶ its verdict   └ failed or unsure ──▶ the
                                                                              local alert

"Failed" is a call that got no answer (no key, no SDK, no network, a timeout, a refusal,
the day's budget spent): `Verdict.error`. A judge that answered `unsure` did answer.
Nothing is ever left unjudged because the cloud could not be reached, and a local alert
the cloud could not check still goes out. Each verdict says how it was reached
(`Verdict.route`); the calls and costs of both judges add up on it.

Which clips are candidates is the pre-filter's call (`Case.triage`), made locally before
any judge: without the pre-filter no clip is one, and the cloud only checks local alerts.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from vidette.core.config import VidetteConfig, VlmBackend
from vidette.verdicts.base import Case, Judge, PolicyText, Verdict

logger = logging.getLogger(__name__)

WARN_EVERY_S = 600.0  # the same failure is logged as a warning at most this often


def is_candidate(triage: Mapping[str, Any] | None, reasons: frozenset[str]) -> bool:
    """Whether the pre-filter judges this clip first for one of `reasons` (an early
    window's reason carried over to its whole clip counts too)."""
    if not isinstance(triage, Mapping) or triage.get("class") != "now":
        return False
    return str(triage.get("reason") or "").removeprefix("early_") in reasons


@dataclass
class RouteStatus:
    """Since the start: who judged, and how often the cloud could not."""

    cloud: int = 0  # verdicts the cloud gave
    local: int = 0  # verdicts the local model gave (fallbacks included)
    checked: int = 0  # local alerts the cloud checked
    fallbacks: int = 0  # cloud calls that failed, judged locally instead
    last_failure: str | None = None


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


@dataclass
class RoutedJudge:
    """A `Judge` over two: see the module docstring."""

    local: Judge
    cloud: Judge
    candidates: frozenset[str]
    escalate: bool = True
    clock: Callable[[], float] = time.monotonic
    status: RouteStatus = field(default_factory=RouteStatus)
    _warned: tuple[str, float] | None = field(default=None, repr=False)

    @property
    def name(self) -> str:
        return f"{self.local.name}+cloud"

    @property
    def description(self) -> str:
        return f"{self.local.description}; candidates: {self.cloud.description}"

    def candidate(self, case: Case) -> bool:
        return is_candidate(case.triage, self.candidates)

    async def judge(self, case: Case, policy: PolicyText) -> Verdict:
        if self.candidate(case):
            verdict = await self.cloud.judge(case, policy)
            if verdict.error is None:
                self.status.cloud += 1
                return verdict.model_copy(update={"route": "cloud"})
            self._failed(verdict, case, "judged locally")
            local = await self.local.judge(case, policy)
            self.status.local += 1
            return _merge(local, verdict, f"local: cloud {verdict.error}")
        verdict = await self.local.judge(case, policy)
        self.status.local += 1
        if not (self.escalate and verdict.alert and not verdict.abstained):
            return verdict.model_copy(update={"route": "local"})
        checked = await self.cloud.judge(case, policy)
        if checked.error is not None:
            self._failed(checked, case, "the local alert stands")
            return _merge(verdict, checked, f"local: cloud check {checked.error}")
        self.status.checked += 1
        if checked.abstained:  # the cloud cannot tell: the alert is not taken back for that
            return _merge(verdict, checked, "local: cloud check unsure")
        said = verdict.label or ("alert" if verdict.alert else "-")
        return _merge(checked, verdict, f"cloud: checked a local alert ({said})")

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
    """The judge for `backend` as the config routes it: with `understanding.judge.cloud_for:
    candidates` and the local model chosen, a `RoutedJudge` over `make(local)` and
    `make(cloud)`; else `make(backend)`. The service and `vidette eval alerts` both build
    it here, so an eval measures what runs."""
    route = config.understanding.judge
    if (
        backend is not VlmBackend.local
        or route.cloud_for != "candidates"
        or config.understanding.vlm.cloud is None
    ):
        return make(backend)
    return RoutedJudge(
        local=make(VlmBackend.local),
        cloud=make(VlmBackend.cloud),
        candidates=frozenset(route.candidates),
        escalate=route.escalate,
    )
