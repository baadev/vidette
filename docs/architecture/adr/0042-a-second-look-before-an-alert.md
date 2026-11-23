# ADR-0042: A stronger model looks again before an alert goes out

- **Status:** accepted, amends 0026 and 0027 (who judges a candidate)
- **Date:** 2026-11-23

## Context

The household's verdict on 23.11: the camera does not understand what happens; the alerts'
words do not match the video. A description-accuracy eval was built for it: 24 alerts of
15.11 to 23.11, the ground truth of each written by hand from its clip (who, what, any
contact with the household's car or house), each description scored correct, partly
right, wrong, or inventing an act.

| Judge, frames | correct | partly | wrong | invented | cost per clip | p50 |
|---|---|---|---|---|---|---|
| Live alerts (Haiku 5.5, 4 frames, old prompt) | 10 | 6 | 0 | 8 | $0.0007 | ~3 s |
| Haiku 5.5, same 4 frames, ADR-0041's prompt | 13 | 8 | 0 | 3 | $0.0006 | 2.8 s |
| Haiku 5.5, 8 frames over the whole clip | 17 | 7 | 0 | 0 | $0.0010 | 3.6 s |
| Sonnet 5.5, same 4 frames | 19 | 4 | 1 | 0 | $0.011 | 2.5 s |
| Sonnet 5.5, 8 frames over the whole clip | 21 | 3 | 0 | 0 | $0.017 | 3.3 s |

The cheap judge invents acts from single frames (a "courier filming", "leans into the
window", "a car hits the SUV"); a stronger model over more of the clip does not, but is
also more cautious about the real acts in frames centred on a person. Asked on every
candidate clip (over a thousand a day), the stronger model would cost tens of dollars a
day; on the alerts the cheap judge already found (about ten a day) it costs cents.

Replayed on the 62 alerts of 21.11 to 23.11 (the frames the live judge saw, plus each
alert's clip for the second look), with ADR-0041's policy: not useful still firing 20, 15
with a second look that stops an alert when it is at least 0.8 sure it is none (13 at 0.7;
at 0.6 it stops a useful one); useful still firing 4 of 5 either way.

## Decision

`understanding.judge.second_look` (off by default): `model`, `frames` (8), `veto_at`
(0.8), `prices`. Every alert of a whole clip, before it goes out, is judged again by that
model, on the understanding.vlm.cloud endpoint (its key, limits and budget, its calls
counted apart), over `frames` frames where the picture changed in the whole clip, with the
same policy and prompt:

- its "not an alert" at least `veto_at` sure stops the alert: the event is dismissed with
  its scenario and words, and keeps `second_look.vetoed` (the scenario it stopped);
- its alert keeps the first judge's scenario and level (the decision is not moved up or
  down) and lends the alert its description;
- no answer, an unsure one, a failure or a less sure "no": the alert as it was.

An early window is not looked at again (its clip is, seconds later, and an alert sent from
it is corrected then).

## Consequences

- Latency: about 5 to 7 s more for an alert of a whole clip (8 frames read from the clip,
  one call); none for early windows and for clips that are no alert.
- Cost: one stronger call per alert of a whole clip, about $0.017 with Sonnet 5.5 at 8
  frames of 1024 px: cents a day at today's alert counts.
- Privacy: no new destination: the same cloud vendor and key; the same frames policy.
- A real alert the stronger model is sure is none is lost. On the replays none was at
  0.8; the household's 👍 under the digest's dismissed events is the tripwire.
- The household's preferences (ADR-0033) still never lower a critical alert: the second
  look is a second reading of what the frames show, not a preference.

## Alternatives considered

- **The stronger model as the judge of every candidate.** Best descriptions, tens of
  dollars a day.
- **More frames for the cheap judge.** Fewer inventions (0 of 24 at 8 frames over the
  whole clip), but in the pipeline's own replay of 16 rated alerts only one fewer false
  alert than 4 frames, at 1.7 times the cost; kept as an option (`frames_per_call`).
- **A video-native model (the clip itself, not stills).** Not tested: the installation
  has no key for one. Worth measuring with the same eval.
