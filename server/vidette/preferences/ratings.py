"""One rating of an alert: was it useful, and what that says about the verdict.

Since ADR-0033 the buttons under an alert ask "useful / not useful", and "not useful"
asks why, one tap: the description was wrong ("error"), right but not needed
("unimportant"), one of us, an animal, passers-by, other. Two questions live in one
rating, and both are kept:

| Rating | `useful` | `answer` (correctness, what `vidette eval alerts` scores) |
|---|---|---|
| 👍 useful | true | `right` |
| 👎 not useful, error | false | `wrong` |
| 👎 not useful, right but not needed | false | `right` |
| 👎 not useful, ours, animal, passers-by, other | false | `wrong`, as before |
| 👎 not useful, no reason | false | none: not known |

Answers given before (👍 right, 👎 false alarm with a reason) have no `useful`: they are
read as they were stored for correctness, and as useful (right) or not useful (wrong),
marked inferred. The event's `feedback` column is the usefulness: `up` useful, `down`
not useful, which is what calibration (ADR-0020) and the digest count.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal

from vidette import testmode

Correctness = Literal["right", "wrong"]

# The follow-up under 👎 "not useful", in the order offered (vidette.telegram.reasons)
NOT_USEFUL_REASONS: tuple[str, ...] = ("error", "unimportant", "ours", "animal", "passing", "other")
# Not useful, but the judge described it right
RIGHT_BUT_NOT_NEEDED = frozenset({"unimportant"})
# Not useful, and the judge's description is about what the household does not need: a
# "not needed" example for the judges. Never "error" (a wrong description would teach the
# wrong thing), never "ours" (a stranger looks the same to the judge: the face check
# tells them apart), never an animal or the light (the description was wrong).
NOT_NEEDED_EXAMPLE = frozenset({"unimportant", "passing", "car_use", "vehicle"})


@dataclass(frozen=True)
class Rating:
    useful: bool | None  # None: not said (an old "not sure")
    correct: bool | None  # the verdict was right; None: not known
    reason: str | None = None
    said: bool = True  # False: inferred from an answer given before ADR-0033
    test: bool = False  # staged by one of us (ADR-0022): kept apart from the numbers
    at: float | None = None  # when it was given

    @property
    def example(self) -> Literal["useful", "not_needed"] | None:
        """Which kind of example this rating makes for the judges, if any."""
        if self.test or self.useful is None:
            return None
        if self.useful:
            return "useful" if self.correct is not False else None
        return "not_needed" if self.reason in NOT_NEEDED_EXAMPLE else None


def correctness(useful: bool, reason: str | None) -> Correctness | None:
    """What a usefulness rating says about the verdict (see the module docs)."""
    if useful:
        return "right"
    if reason is None:
        return None
    return "right" if reason in RIGHT_BUT_NOT_NEEDED else "wrong"


def of_event(intent: Mapping[str, Any] | None, feedback: str | None) -> Rating | None:
    """The rating kept on an event (`intent.review`, then the `feedback` column). An
    event of test mode (vidette.testmode) is a staged test's, whatever was answered and
    wherever (the bot, the web app)."""
    review = (intent or {}).get("review")
    rating = read(review if isinstance(review, Mapping) else None, feedback)
    if rating is not None and not rating.test and testmode.is_test(intent):
        return replace(rating, test=True)
    return rating


def read(review: Mapping[str, Any] | None, feedback: str | None = None) -> Rating | None:
    """A rating from an event's `intent.review` or an alert message's data (they share
    the keys), with the event's `feedback` as the last resort; None when there is none."""
    review = review if isinstance(review, Mapping) else {}
    answer = review.get("answer")
    reason = review.get("reason") if isinstance(review.get("reason"), str) else None
    at = review.get("at") if isinstance(review.get("at"), int | float) else None
    correct = True if answer == "right" else False if answer == "wrong" else None
    test = review.get("test") is True
    useful = review.get("useful")
    if isinstance(useful, bool):
        return Rating(useful, correct, reason, said=True, test=test, at=at)
    if answer in ("right", "wrong"):
        return Rating(answer == "right", correct, reason, said=False, test=test, at=at)
    if feedback in ("up", "down"):
        return Rating(feedback == "up", None, reason, said=False, test=test, at=at)
    return None
