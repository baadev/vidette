# ADR-0038: Our car needs someone at it, and the act that matters gets judged and shown

- **Status:** accepted, amends 0032 (the household-vehicles rule), 0017 (what an early
  window may wake for) and 0022 (incident mode)
- **Date:** 2026-11-22

## Context

The household asked for fewer false alerts: its goal is at most one a day. Its own ratings
of the alerts sent from 15.11 17:30 to 22.11 17:30 (88 alerts, 76 rated): 69 not useful, 7
useful, 12 not rated. Since the household-vehicles rule went live (ADR-0032, 20.11 19:10)
the front door camera made most of them: on 21.11 and 22.11 (to 17:30), 41 alerts, 36 not
useful, 2 useful, 3 not rated. Of those 36, the rule had raised 22 to `car_tampering`
(critical, `wake: always`, so no learned preference could lower them; the cloud judge's own
`owner_wants` said "no" on most), 4 more were `car_damage` from the first seconds of a clip
with nobody in it, and the household in its own yard (faces unreadable) made 5.

What the judge itself had said under all the alerts the rule raised since it went live
(`Verdict.named`, 20.11 19:10 to 22.11 17:30):

| The judge said | raised alerts | useful | what the frames show |
|---|---|---|---|
| nobody in view (`persons: 0`): an animal, the car moving | 7 | 0 | a cat on the car's roof, our own car parking or driving off |
| `passer_by` (walks past, "not touching") with a household vehicle | 11 | 1 | people walking along the parked car by day; the useful one after dark, someone crouching by it |
| `household_member` (the cloud judge's own guess from the reference photos) | 1 | 0 | someone walking past with a bag |
| `car_use` (opens, loads, gets in) | 8 | 1 | the household loading its own car, faces unreadable from the high camera |

The answer field asks for the vehicle "a person touches, opens, leans into, looks inside,
sits on or hits; not just walking by", and the cloud judge still names the car for
people who walk past it: the field and the scenario contradict each other, and the rule
believed the field. A verdict with nobody counted cannot have a stranger at the car, yet
`household_only` read "no persons" as "not the household" and raised it.

`car_damage` from an early window (the first 12 s of a recording) with nobody counted, at
confidence 0.5 to 0.6, went out 4 times on 21.11 and 22.11; each time the whole clip, judged
seconds later, said a car drove past or parked without touching anything.

## Decision

1. **Nobody counted, nothing raised.** When the judge counted nobody (`persons: 0`), the
   household-vehicles rule raises nothing: the verdict stays as the judge said it and keeps
   `vehicle_rule: nobody`. The judge's own critical scenario (a car hit while parking,
   `car_damage`) still counts as it always did; the rule only ever decided who a person at
   the car was. A judge that did not say how many (`persons` missing) is read as before.
2. **The judge's "walked past" stands by day.** `household_vehicles.trust` lists scenarios
   whose own words say nobody touched a car (`passer_by`, `car_passing`), and
   `trust_hours` the local hours when the judge's reading of them stands (none: always).
   Within them the rule raises nothing (`vehicle_rule: trusted`); outside them, after dark,
   anyone not recognised that close to a household vehicle is still the `stranger`
   scenario. An unknown clip time is not trusted. The stranger scenario cannot be trusted.
   Nothing is trusted by default: a config without `trust` behaves as before.
3. **An early window with nobody counted waits for the whole clip.** An early window's
   alert (a `wake: always` level, ADR-0017) wakes at once only when the judge counted
   someone, or did not say; with `persons: 0` the whole clip decides, seconds later. With
   nobody in view nobody is getting away on foot, and the whole clip shows whether the car
   touched.

4. **An alert taken back ends the incident mode it alone started.** Incident mode
   (ADR-0022) keeps everything on every camera for `keep_for` after an alert, and the
   pre-filter skips nothing then. When the whole clip dismisses an early alert, the mode
   that alert alone started ends at once: there is no incident to keep evidence of. A mode
   another alert started or extended runs on.

5. **A stretch kept only for incident mode is evidence, not a clip to judge.** In incident
   mode a collector also keeps the stretches no motion clip covers, in 30 s pieces
   (`stop_reason: incident mode: everything is kept`; nothing moved enough to start a
   clip). They stay on disk and in the events list, marked `incident_stretch`, and are
   neither pre-filtered nor judged; the pre-filter takes any clip that moved before them.
   On 22.11 (to 19:00) such stretches were 1 447 of 3 122 clips with a sidecar, took 1 206
   pre-filter runs and 234 verdicts, while 67 clips that moved were never looked at in
   time: among them, the minutes after the 18:33 alert on the front door.
6. **A later act joins the alert with its own frame and clip.** A second alert on the same
   camera within `collapse` used to add only a line to the first alert. When the later one
   is at a level that wakes anyone, its best frame (with the line) and its clip now go as
   silent replies under the alert, at most two per alert: the first clip of a visit may
   not show what it was about.

On the test deployment the household also said what counts at its cars (22.11): passing by
or standing near a car is not an alert; looking into it (a light shone in), photographing
it or the house, touching its handles or doors is. That is policy wording, in its own
config: `car_tampering` and `passer_by` say so, a `casing` scenario covers photographing
the house, and `trust` there has no `trust_hours` (the judge's "walked past" stands at any
hour).

What is not changed: `car_use` by someone not recognised is still raised at any hour (the
household's stated priority: anyone using its cars), the critical levels and the
protections of ADR-0033 are untouched, and a household recognised by the face check is
read as before.

## Consequences

- Measured on the test deployment (not a named public dataset; the household's own
  ratings):
  - the stored verdicts of 15.11 17:30 to 22.11 17:30 re-decided with points 1 to 3 by
    day only (`trust_hours: 07:00-17:00`) and no model call: alerts 88 → 69, not useful
    69 → 52, useful kept 7 of 7; on 21.11 and 22.11 alone 41 → 22, not useful 36 → 19;
  - the frames the live judge saw for each of the 92 alerts sent 15.11 17:30 to 22.11
    19:00, judged again by the same cloud judge under the old and the new policy (the
    owner's wording and `trust` at any hour), twice for the 50 alerts of 21.11 and 22.11
    and the useful ones: not useful still firing 17.0 → 12.5 on average over the two days,
    useful still firing 2.0 → 3.0 of 8; the 18:33 visit fires both times under the new
    policy, with the light shone into the car as its description. Asked again, the judge
    sends only about a third of the alerts it once sent: most were borderline;
  - still far from one a day: what is left is mostly the household itself (its own car,
    its own yard) with faces the face check cannot read.
- A `passer_by` next to a household vehicle by day no longer wakes anyone. Someone who
  stops and handles the car is `car_use` or worse in the judge's words and still raised;
  someone the judge wrongly calls a passer-by by day is now missed until the evening
  digest. The household's 👍 on such an event is the tripwire.
- `trust_hours` is local clock time, not dusk: on the test deployment 07:00-17:00 in
  November; it should follow the season.
- An early `car_damage` with nobody in view alerts about 10 to 30 s later (the whole clip's
  verdict), never not at all: the whole clip is judged as every clip is.
- Incident mode, which every alert starts for 10 minutes on every camera, ran about 3
  hours a day on 21.11 and 22.11 (30 and 34 starts), and its clips were 35 to 39 % of all
  clips: 3 359 clips since 21.11, none of them an alert, 2 916 never judged at all (they
  aged out of the queue). It is a consequence of the false alerts, not a source of them:
  re-decided with points 1 to 3, the starts on those days fall from 30 and 34 to 18 and
  22 and the time from 3.0 and 3.3 hours to 1.6 and 2.0; point 4 takes off the rest of
  what an alert the whole clip took back would have kept.
- Compute: less, through less incident mode (the Mac decodes and pre-filters every clip
  kept then). Storage: less, the same way. Latency: as above, only for early windows with
  nobody counted.

## Alternatives considered

- **A confidence floor for critical alerts.** The clearest useful alert of these days (a
  man handling the car's door) came at confidence 0.5; a floor would lose it.
- **Wait for the local model's agreement before a critical alert.** It called that same
  event a passer-by at 0.95, and costs 30 to 60 s per alert.
- **Trust `car_use` by day too.** It would remove about 3 more a day on these days (the
  household loading its own car), and a car opened in daylight by someone not recognised
  would only reach the digest. That is the household's call, not a default.
- **Lower the raised alerts to the digest instead.** A `wake: always` alert is never
  lowered (ADR-0033); the rule should not have raised them in the first place.
