"""Who is woken for a verdict: the level's `wake` rule, the face check and quiet hours.

    always        → now, also in quiet hours and when only known people are seen
    unless_quiet  → now, except in quiet hours (then the digest)
    unless_known  → now, unless quiet, or the face check recognized everyone the judge saw
    never         → not an alert: the digest

"Recognized everyone" is deliberately narrow, so that a doubt wakes someone: at least one
known or familiar face, no other face, and the judge counted no more people than were
recognized. No face check, a face too small to tell, or a judge that did not count people
all mean "not known", which wakes (the fail-toward-alerting rule of ADR-0012).

What the worker decided after the judge comes on top, at any level: `intent.lowered`
sends the alert to the digest when a `known_people: quiet` policy's face check was sure
only the household was there (vidette.people.quiet, ADR-0037), or a `digest_only` rule
or a learned preference asked (ADR-0033).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Literal

from vidette.core.config import PolicyConfig, Wake

Route = Literal["alert", "digest"]


def _familiar(person: Mapping[str, Any]) -> bool:
    identity = person.get("identity")
    return isinstance(identity, Mapping) and identity.get("status") == "familiar"


def known_only(people: Mapping[str, Any] | None, persons: int | None) -> bool:
    """Everyone the judge counted was recognized as household (enrolled) or familiar
    (an anonymous identity the household marked so, ADR-0016), and no other face."""
    if people is None or persons is None:
        return False
    seen = [p for p in people.get("seen") or [] if isinstance(p, Mapping)]
    ours = [p for p in seen if p.get("status") == "known" or _familiar(p)]
    others = [p for p in seen if p not in ours]
    return bool(ours) and not others and persons <= len(ours)


def decide(
    wake: Wake, people: Mapping[str, Any] | None, persons: int | None, *, quiet: bool
) -> Route:
    if wake is Wake.never:
        return "digest"
    if wake is Wake.always:
        return "alert"
    if quiet:
        return "digest"
    if wake is Wake.unless_known and known_only(people, persons):
        return "digest"
    return "alert"


def level_rank(policy: PolicyConfig | None, level: str | None) -> int:
    """0 for a policy's first (highest) level; policies without levels rank below them."""
    if policy is None or not policy.levels or level is None:
        return 99
    names = list(policy.levels)
    return names.index(level) if level in names else 99


# How the VLM judge writes an "unsure" verdict (vidette.verdicts.vlm): a fixed prefix, an
# internal note when it named a scenario without a frame, then the model's own words, or
# an English stand-in when it gave none. Only the model's own words may be shown.
_UNSURE = re.compile(
    r"^unsure: (?:named \S+ but pointed at no frame that shows it(?:; |$))?(?P<words>.*)$", re.S
)
_NO_WORDS = "the frames do not show enough"


def said(verdict: Mapping[str, Any] | None) -> str | None:
    """What the judge said about the event, fit to show a person; None for no verdict or
    one that abstained. An abstaining verdict's rationale is a reason for the log (an
    unreachable model, a timeout, no frames: «network: cannot reach …»), never text for
    an alert, a digest or a reply: those say it plainly (`unjudged_reason`)."""
    if not verdict or verdict.get("abstained"):
        return None
    text = verdict.get("rationale")
    return text.strip() or None if isinstance(text, str) else None


def unsure_words(verdict: Mapping[str, Any] | None) -> str | None:
    """The model's own words when it was not sure ("unsure: <words>"), without the
    judge's internal note; None for any other abstention or when it wrote none."""
    if not verdict or not verdict.get("abstained"):
        return None
    match = _UNSURE.match(str(verdict.get("rationale") or ""))
    words = match.group("words").strip() if match else ""
    return words if words and words != _NO_WORDS else None


def alerting_verdict(intent: Mapping[str, Any] | None, policy: str | None) -> dict[str, Any]:
    """The verdict that confirmed the event (or the first one), from `intent.verdicts`."""
    verdicts = [v for v in (intent or {}).get("verdicts") or [] if isinstance(v, dict)]
    for verdict in verdicts:
        if verdict.get("policy") == policy and verdict.get("alert"):
            return verdict
    alerting = [v for v in verdicts if v.get("alert")]
    return (alerting or verdicts or [{}])[0]
