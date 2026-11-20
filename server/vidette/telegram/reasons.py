"""Why an alert was not useful: the one follow-up question under 👎 (ADR-0033).

A person who taps 👎 "not useful" gets six buttons, always in the same order so a thumb
learns them: the description is wrong, right but not needed, ours, an animal, passers-by,
other (other asks for a few words). The chosen one is stored on the event
(`intent.review`) and in the clip's dataset entry (`reason`, with the truth label it
implies when the policy has that scenario), so the analysis can count what actually
goes wrong instead of only how often, and `vidette.preferences.ratings` reads from it
whether the verdict itself was right.

Answers given before ADR-0033 used a longer list (their own car, a car drove past, the
light, the recording froze, wrong camera); those reasons stay readable and count as
they did, they are only no longer offered.
"""

from __future__ import annotations

from dataclasses import dataclass

from vidette.label.feedback import JUDGES_SCENARIO
from vidette.preferences.ratings import NOT_USEFUL_REASONS
from vidette.telegram.i18n import t


@dataclass(frozen=True)
class Reason:
    code: str  # stored on the event and in the dataset
    truth: tuple[str, ...] = ()  # scenarios it stands for, the first the policy knows wins

    @property
    def button(self) -> str:
        """On the button under the alert (`reason.<code>.button` in the catalog)."""
        return t(f"reason.{self.code}.button")

    @property
    def short(self) -> str:
        """On the one line left after the answer ("not useful, passers-by")."""
        return t(f"reason.{self.code}.short")


REASONS: tuple[Reason, ...] = (
    Reason("error", ()),
    Reason("unimportant", (JUDGES_SCENARIO,)),
    Reason("ours", ("household_member",)),
    Reason("animal", ("animal",)),
    Reason("passing", ("passer_by",)),
    Reason("other", ()),
    # offered before ADR-0033: kept so the answers given with them read as they did
    Reason("car_use", ("car_use", "car_passing")),
    Reason("vehicle", ("car_passing",)),
    Reason("light", ()),
    Reason("stalled", ()),
    Reason("camera", ()),
)
BY_CODE: dict[str, Reason] = {reason.code: reason for reason in REASONS}
# under 👎, in this order always: the same place for the same answer is faster on a
# phone than a guess at the most likely one; "other" last (it asks for a typed answer)
OFFERED: tuple[Reason, ...] = tuple(BY_CODE[code] for code in NOT_USEFUL_REASONS)
