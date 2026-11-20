# ADR-0037: Only the household in view: `known_people: quiet` sends an alert of any level to the digest when the face check is sure

- **Status:** accepted, amends 0012 (decision 6: an alert is never overruled because a known
  face was in the clip) and 0013 (a `wake: always` level wakes whoever is seen)
- **Date:** 2026-11-21

## Context

On a test deployment, late in the evening, two people of the household stood at their own
street gate. The judge read it as `door_or_gate_attempt`, a scenario of the critical level
(`wake: always`), and woke the owner with an alert whose person line said "our people:
Ada, Bob" (names replaced). The household decided: when everyone in view is recognised as
one of us, wake nobody, put it in the evening digest. Staged tests of the alerts (one of us
trying the gate on purpose) have their own switch since the day before: test mode,
`/test` in the bot, where the household counts as strangers.

`known_people: quiet` already existed, as a sentence told to the judge of a policy without
levels: "people recognized as known never need an alert by themselves" (ADR-0012). With
levels (ADR-0013) it did nothing: a level says it with `wake: unless_known`, and a
`wake: always` level wakes whoever is seen. The household's policy has levels, so setting
`known_people: quiet` on it changed nothing, and moving the critical scenarios to an
`unless_known` level would quiet them for a familiar neighbour and for any recognition, at
any score, with no look at people the face check did not see.

Since ADR-0034 the face check knows more than "these faces matched": the person detector's
tracks over the clip, which faces are whose, how many tracks there were. What it still
cannot know is a person whose face never shows, and how sure a match is near its threshold.
The scores of the same deployment (its events database up to 20.11; the identity merge
pass's dry run of 21.11):

- readable faces that matched nobody enrolled: 413 people, median best score for anyone
  0.29, 90th percentile 0.37, highest 0.400; 22 of them between 0.38 and 0.40. There is no
  gap below the 0.40 threshold, so a match just above it comes from where the two kinds of
  score overlap;
- recognitions (best score per recognised person and event): 57, median 0.43; 21 of them
  (37 %) under 0.42, 10 (18 %) at 0.50 or more;
- different anonymous identities, best score of their clear faces: 3003 pairs; 89 (3.0 %)
  reached 0.40, 32 (1.1 %) 0.45, 8 (0.27 %) 0.50, 1 (0.03 %) 0.55.

A gallery match is the best of many comparisons (up to 60 references of a person against
every readable face of the clip), so its tail above any score is fatter than a pair's.

The clip that started it, checked again with today's face check and its stored person
boxes: Ada 0.41 and Bob 0.409 against 0.40, each recognised in one frame and followed through
20 and 27 more faces on their tracks; the detector made five tracks, the last three (82 to
85 s into the clip) finding the same two people again without a face.

## Decision

1. **A rule after the judge, at every level.** An alert of a policy with
   `known_people: quiet` goes to the evening digest instead of waking anyone when the face
   check is sure that everyone present is someone enrolled (`vidette.people.quiet`). It
   applies to `wake: always` levels too, and to a policy without levels. The event stays
   confirmed, keeps its verdict and level, and keeps why on `intent.lowered`, where a
   learned preference keeps its own (ADR-0033):
   `{"by": "household", "scenario", "level", "wake", "people", "score"}`. The bot routes it
   to the digest, as for a preference; webhooks, Apprise, push and MQTT still get it. The
   digest line names the scenario, not the level: «пытается открыть, свои: Ada, Bob
   (тревога не нужна)».
2. **"Sure" is narrow.** All of:
   - everyone the face check saw is enrolled: no readable face matching nobody, no face too
     small to tell that is not on a recognised person's track, no familiar neighbour or
     other numbered identity (they are not the household); a report listing the most people
     it can (12) does not count as complete;
   - the judge counted people, at least one, and no more than were recognised; a verdict
     with nobody in it is about something the household did not do;
   - the person detector's tracks were there, and every track carries a face recognised as
     one of them: a person whose face never turned to the camera is a track without one;
   - every recognition is at least **0.10 above** that person's threshold: 0.50 with the
     global 0.40, more for someone whose threshold "not them" answers raised. The report now
     keeps the threshold each recognition cleared.
3. **Never** in test mode (the household counts as strangers), never on a verdict the
   recurrence rule or the household-vehicles rule raised for a stranger, never for a
   scenario or level named in `understanding.preferences.protect` or `calibration.protect`
   (the lists of what never leaves the alerts). When the rule asks (a quiet policy, an
   alert, someone enrolled recognised) and something keeps the alert waking, the record
   says which (`kept`: `others`, `count`, `tracks`, `borderline`, `protected`, `raised`),
   unless a rule or a preference sends that alert to the digest anyway.
4. **Order.** The rule comes before calibration steps (ADR-0020) and learned preferences
   (ADR-0033). An early window's alert that the rule would quiet is not sent; the whole
   clip decides. With several policies, an alert of a policy the rule does not quiet goes
   first.
5. **The judge hears nothing new.** A policy without levels keeps its sentence; a judge
   with levels is not told the rule, because a hint makes it pick a lower scenario also
   where the face check was not sure.
6. **The margin is 0.10**, from the scores above: 0.27 % of pairs of different identities
   reached 0.50 before the best-of-many effect, and 0.50 is the score at which Vidette
   already takes two faces for one person (`people.identities.match`). A constant, not a
   setting: one deployment's number, until another measures otherwise.

## Consequences

- ✅ The household at its own door, gate or car, recognised for sure, wakes nobody at any
  level; one line in the digest says it was them. The household-vehicles rule is unchanged
  (one of us at our own car is still `car_use`, at any score above the threshold).
- ⚠️ **The clip that started it still wakes.** Replayed through the pipeline its
  recognitions are 0.41 and 0.409, under 0.50, and three of its five tracks carry no face.
  Most of the household's events will wake until its scores rise: of the 57 recognitions in
  that database, 10 reached 0.50 (and those checked before ADR-0034 had no tracks). An
  "ours" answer on a face adds it to the person's references, which raises the scores of the
  next clips; `kept` on each event says what stopped the rule, so the reasons can be
  counted before anything is loosened.
- ⚠️ **Whatever happens while only the household is in view goes to the digest**: a car
  bumping theirs as it passes, at a critical level. One of them was there. A scenario that
  must wake regardless goes in `calibration.protect` or `understanding.preferences.protect`.
- ⚠️ **The bet:** a stranger recognised as one of us at 0.50 or more, with nobody else in
  view, every track named and the judge counting no more than that, is quieted. Tripwire: an
  event with `lowered.by: household` whose face the household marks as not that person, or
  rates "not us"; then the margin goes up.
- ⚠️ A track the detector splits (the person lost for more than 2.5 s, or for more than 15 s
  standing still) leaves a fragment without a face, which keeps the alert waking. That is
  the fail-toward-alerting side of ADR-0034's conservative linking, and it is the common
  case in the clip above.
- Budgets: no compute, storage or latency to speak of (one parse of the stored report per
  alert of a quiet policy).
- No accuracy figure: one deployment's score distribution, synthetic tests and one replayed
  clip.

## Alternatives considered

- **Tell the judge, with levels too:** it would pick a lower scenario on the hint even when
  the face check was not sure; the conditions above need the report, not the model.
- **Routing's `known_only`** (as `wake: unless_known` uses): it counts a familiar neighbour
  as the household, has no margin over the threshold and does not look at tracks; fine for
  a level that is not critical, too little for one that is.
- **Move the critical scenarios to an `unless_known` level:** the same, and it would quiet
  them for any policy using that level's rule.
- **Link faceless track fragments to the named tracks by place:** exactly the loose linking
  ADR-0034 refused, because a wrong link hands a stranger to someone enrolled.
- **A margin of 0.05:** 1.1 % of pairs of different identities reach 0.45 before the
  best-of-many effect.
- **A setting for the margin:** one number from one deployment; a constant until a second
  deployment's scores say otherwise.
