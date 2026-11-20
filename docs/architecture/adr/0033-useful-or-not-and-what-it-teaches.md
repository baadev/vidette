# ADR-0033: Useful or not, and what it teaches: examples for the judges, a digest at most, rules on a tap

- **Status:** accepted, amends 0013 (the buttons) and 0020 (what a 👎 means)
- **Date:** 2026-11-20

## Context

Since ADR-0013 every alert asks "👍 right / 👎 false alarm", and a 👎 asks why. On a test
deployment, of 47 rated alerts 7 were 👍 and 40 👎; the reasons were mostly "one of ours"
(17), "walked past" (7), "an animal" (6) and "right, but not important" (4). The last one
shows the flaw: the household was asked whether the model was right, and answered
whether it wanted the alert. A correct description of something nobody needs to be woken
for is not a false alarm, and "right / wrong" alone cannot tell a badly configured
scenario from one the household does not care about.

The household asked for the question it actually answers, "useful or not", and for the
system to learn from it what is useful beyond the written rules, within safe bounds.

Three earlier decisions frame this:

- ADR-0020 (calibration) already moves a noisy scenario on one camera a step quieter after
  a few 👎, never past a floor, and rejected two things: editing the policy automatically
  ("takes the person's words away"), and few-shot examples in the judge's prompt ("costs
  tokens on a 2048-token slot on every call, and its effect cannot be shown before it
  acts").
- ADR-0026/0027 added a cloud judge with a large context next to the local one; the local
  one's slot is still small.
- `vidette eval alerts` scores rated alerts as right or wrong; the two-judge comparison
  (`--opinions`) too. Both must keep their numbers comparable across the change.

## Decision

**1. The rating is "useful / not useful", and correctness stays derivable.** Under an
alert: 👍 useful, 👎 not useful. 👎 asks one thing with one tap, always in the same order:
the description is wrong (`error`), right but not needed (`unimportant`), ours, an
animal, passers-by, other (typed), or no reason. Both readings are stored:

| Rating | `useful` | `answer` (correctness) |
|---|---|---|
| useful | true | right |
| not useful: error | false | wrong |
| not useful: right but not needed | false | right |
| not useful: ours, animal, passers-by, other | false | wrong, as before |
| not useful, no reason | false | not known |

The event's `feedback` (`up`/`down`) becomes the usefulness, which is what calibration
(ADR-0020) and the digest count; the label in the clip's dataset follows the correctness,
as before. Answers given before keep their stored form: eval reads them for correctness as
they were, and as useful (right) or not useful (wrong) for usefulness, marked inferred. A
rated alert keeps one button, ↩️ correct, which brings the two back; the new answer
replaces the old one exactly. Old alerts keep their old one-button form.

**2. The numbers.** `/status` and `vidette eval alerts` show the useful rate of rated
alerts, in all, by camera, by scenario and by time of day, over 24 hours and 7 days (eval
also over the whole set). Eval scores right/wrong exactly as before, adds an `unknown`
truth for "not useful, no reason" (left out of right and wrong), and scores usefulness
next to it: useful alerts still firing, not useful ones still firing, and the two-judge
rules by usefulness.

**3. Examples for the judges** (`understanding.preferences.enabled`). Per camera, at most
`examples` (3) of each kind, newest first, within `recency` (30 d): the judge's own
one-line description of an alert rated useful, and of one rated not useful *because it was
not needed* (right but not needed, passers-by; from older answers, their own car, a car
driving past), each with "day" or "night", each at most `example_chars` (90). Never a
description the household called wrong (it would teach the wrong thing), never "ours" (a
stranger looks the same to a judge; the face check tells them apart), never a staged
test, never an image. Enrolled names, named identities, the household vehicles' plates
and anything shaped like a plate are replaced, so a judge never hears a name it is not
told already. Both judges hear them after the clip's facts, under their own heading, "The
owner's preferences learned from feedback (… examples, not rules: they never change the
scenario)", within a budget per judge (`local_chars` 240, `cloud_chars` 900), and answer
one more field, `owner_wants`: no only if the event is like a not-needed example and
unlike every useful one, else yes, or unsure. It is kept on the verdict (and on each of
two judges' opinions).

**4. What a preference may do: send an alert to the digest, nothing else.** With `lower`
(default true once enabled), a "no" from the judge that decided puts `intent.lowered:
{by: preference}` on the event: it stays confirmed, keeps its verdict and labels, wakes
nobody, and the evening digest lists it ("in the digest: like the ones you did not
need"). No scenario changes, no level is raised, nothing is dropped. **Protected**,
checked again for every alert whatever is written: a scenario of a `wake: always` level
(or a verdict raised to one), a scenario or level in `preferences.protect` or
`calibration.protect`, a level raised by the recurrence rule or the household-vehicles
rule for a stranger, and someone the face check did not recognise during `night`
(21:00 to 07:00: a judge that counted people and not all were recognised, or did not say
how many). A protected alert keeps `intent.lowered` with `kept` and wakes as the policy
says.

**5. Rules the household applies.** A policy's `digest_only` lists a scenario, optional
cameras and hours that go to the digest; the same protections hold, and a `wake: always`
scenario is refused. When one scenario on one camera, by day or at night, has in
`suggest_window` (30 d) not one alert rated useful and `suggest_after` (8) rated not
needed (right but not needed, passers-by; older: their own car, a car driving past) that a
rule could act on (not protected), the bot proposes it once, silently, to the first chat, between 09:00
and 22:00, one open proposal at a time: "Street, by day 07:00-21:00: person at house. Rated
11 in 30 days, none useful (not needed 8, ours 3). [✅ Apply] [Not needed]". A wrong
description, an animal or "ours" neither count nor stop it: they say the judge or the face
check was wrong, and a rule on the scenario would hide the real thing too.
Vidette never writes the config on its own. **Apply** writes one line under the policy's
`digest_only`: a copy of the file first (`<name>.bak-<time>-preference`), a text edit that
keeps comments, the new file parsed and validated as a whole with the process's
environment, then an atomic replace; the running config gets the rule at once; the log
and a `preferences.rule_applied` system event record it; the message keeps ↩️ Undo, which
takes the line out the same way. **Not needed** is kept, and the same suggestion returns
only when twice as many ratings say the same.

**6. Default off.** `understanding.preferences.enabled: false` for a new install:

- it acts on a model's reading of a handful of examples, and no named dataset measures it
  yet (prime directive 2). `vidette eval alerts` cannot replay it: the examples come from
  the same ratings it would be scored on;
- it costs tokens on every call, and on a small local slot it can push the frames to a
  smaller size on a retry;
- it sends descriptions of past events to a cloud judge, which a household should choose
  knowingly;
- a fresh install has no ratings, so it would do nothing at first anyway.

The household that asked for it runs it on; `lower: false` keeps the judges' answer
without acting on it, to measure first. Calibration (ADR-0020) stays on by default: its
steps are per key, said one by one and undone with a tap.

## Consequences

- **Compute.** No new model calls. Each judge call carries the examples: up to about 100
  to 150 tokens with the heading on a local judge, up to about 300 to 400 on a cloud judge
  (at Haiku-class prices a few hundredths of a cent per call). On a shared llama.cpp slot
  of 2048 tokens that already holds most prompts near its limit, the examples can make a
  call overflow; the judge then retries once with frames 0.8 times smaller
  (`smaller_side`), as for any overflow. `local_chars: 0` keeps the examples to the cloud
  judge only. Reading the examples is one indexed query a minute at most.
- **Storage.** A few bytes per rating (`useful`), one small record per suggestion in
  `meta`, a copy of the config per Apply or Undo.
- **Latency.** None on the alert path: the examples are read before the judge is asked,
  from a cache.
- **What can go wrong.** A judge may read the examples too broadly and lower an alert the
  household wanted; the floors cover the dangerous cases, the digest lists every lowered
  one, and a 👍 in the web app or a rating in the bot changes the examples at once. A
  scenario lowered every time is never rated again in the bot (it no longer alerts), so
  its examples age out after `recency`; the digest is where to look.
- **Calibration and preferences overlap** on purpose: calibration acts per scenario and
  camera on counts, preferences per event on its description. Both only lower, both stop
  at the same floor.
- Tripwires: if `/status` shows alerts lowered that the household later rates useful, or
  the useful rate does not move in two weeks of ratings, turn `lower` off and look at the
  examples (`intent.verdicts[].owner_wants`). If the local judge's context retries climb
  after enabling, set `local_chars: 0`.

## Alternatives considered

- **Keep right/wrong and add "useful" as a third button.** Two questions under every
  alert, and the household answers usefulness either way.
- **Let a preference raise an alert or change the scenario.** A handful of examples is not
  evidence enough to wake someone the policy would not, and a changed scenario would make
  the labels and eval lie.
- **Drop not-useful alerts instead of the digest.** An event nobody sees cannot be
  corrected; the digest keeps it in sight.
- **Edit the policy automatically when the pattern is clear.** ADR-0020's reason stands:
  the person's words stay theirs. A proposal with Apply and Undo keeps the decision with
  them and the change visible in their own file.
- **Train a classifier on the ratings.** Dozens of ratings a week are not training data,
  and its reasons could not be said in one line.
- **Send example frames instead of descriptions.** Images cost ten times the tokens, carry
  faces and plates, and the judge's own words already say what it saw.
