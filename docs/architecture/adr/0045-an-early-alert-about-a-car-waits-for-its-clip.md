# ADR-0045: An early alert about a car waits for its whole clip

- **Status:** accepted, amends 0017 (what an early window may wake for), 0038 and 0041
- **Date:** 2026-11-29

## Context

On 29.11 the household said again that there were too many false alerts. The test
deployment sent 145 alerts from 22.11 13:00 to 29.11 13:00 (staged tests left out). The
household rated 65 of them: 8 useful, 57 not useful (reasons: passers-by at the front
door 24, the household itself in the yard 23 and elsewhere 5, a wrong description 3,
other 2). For the 16 unrated alerts of 28.11 13:00 to 29.11 13:00 the clips were looked
at by hand: all 16 were not useful (passers-by and cars passing the household's car, the
household itself, neighbours at their own cars).

41 of the 145 alerts (28 %) went out from an early window (the first 8 to 12 seconds of a
recording, ADR-0017). The whole clip, judged seconds later, took 25 of them back: 12 rated
not useful, 13 unrated, none useful; in 18 of the 25 the recording had already ended when
the early alert went out. 34 of the 41 were about a car (`car_tampering` 17, `car_damage`
17), and 23 of those 34 were taken back. The early frames of a high camera over a narrow
street read a person stepping past a parked car, or a car driving past it, as a lean or a
near miss; the whole clip shows them walking on. An alert taken back still woke the
household.

Measured from the verdicts the service kept (the early window's and the whole clip's, for
each of these alerts):

- the recording ended a median 1 s before the early verdict (latest: 27 s after it); the
  whole clip's verdict came a median 31 s after the early one (90th percentile 120 s);
- of the 11 early alerts about a car the whole clip kept, 2 were rated not useful, 9 were
  unrated, none useful.

## Decision

1. **A policy's `early_waits` lists scenarios whose early alert waits for the whole
   clip.** Such an alert is kept on the event (`intent.held`), the event stays observed and
   nobody is woken. Its whole clip is judged first of all, like the clip of an alert sent
   from its first seconds, with the second look (ADR-0042):
   - the clip's alert goes out as a new alert (`event.confirmed`), with its own words;
   - the clip's "no" dismisses the event: nobody was woken;
   - no verdict for the clip: what the first seconds saw goes out (`intent.final`).
2. **A held alert is never lost.** It goes out as an early alert (its clip completes it
   later, as before) when the recording is still going on `60 s` after the early verdict;
   as it is when its clip cannot be judged within `alert_clip_wait_s` (2 minutes) or the
   pre-filter leaves the clip out; and as it is after a restart that left it waiting (the
   last 15 minutes).
3. On the test deployment the home policy lists `early_waits: [car_tampering, car_damage]`.
   Scenarios where seconds matter (someone at the door or the gate, a window, climbing)
   still wake from the first seconds.

`vidette eval alerts` replays now include the second look when the config has one: the
replay is the pipeline the service runs.

## Consequences

- Measured on the stored verdicts of the same 145 alerts (the household's ratings, plus
  the 16 clips looked at by hand), with no model call: alerts 145 → 122, not useful
  73 → 58, unrated 64 → 56, useful 8 → 8. Three of the 23 alerts taken back had their
  whole clip judged more than two minutes after it ended: under point 2 they would still
  go out, late, so the expected saving is 20 to 23 a week.
- `vidette eval alerts` cannot show it: a replay judges whole clips only (no early
  window ever alerts there), which is also why replays understate live false alerts.
  Replayed for the record (the week's 66 rated alerts and the 16 looked at by hand, the
  cloud judge and the second look asked again, the pre-filter's candidates all sent to
  the cloud, $0.74 in 213 calls): useful 4 of 7 still firing, not useful 29 of 75, the
  same before and after this change; the three useful ones that did not fire again
  (a near miss, someone crouching at the car the judge was now unsure about, a hand at
  the panel) did not in either.
- Latency: an alert about a car that is real comes with its whole clip instead of the
  first seconds: for the 11 such alerts of the week, a median 38 s later (13 s to 101 s).
  A near miss with the household's car (ADR-0041) still alerts; its early moment is still
  judged again first with the whole clip.
- Incident mode (ADR-0022) no longer starts for an early alert the clip takes back: less
  decoding and storage on every camera for ten minutes each time.
- What is not changed: the cloud judge's reading of a whole clip. The front door's
  remaining false alerts are mostly whole-clip `car_tampering` at the household's car
  (people walking past it, read as leaning to it), and the yard's are the household
  itself with faces too small to read.
- The tripwire: a 👍 on an alert about a car that came "late", or a dismissed event at
  the car in the digest that should have woken someone.

## Alternatives considered

Measured on the same 7 days (stored verdicts and opinions; no model call unless said):

- **`decides`: the local model's "no" stops the cloud's alert** (both must agree): kept 2
  of 7 useful alerts with both opinions (`vidette eval alerts --opinions`, 78 rated);
  `either` and `cloud` were the same (7 of 7 useful, 56 of 70 not useful firing).
- **Two of three (cloud, second look, local)** when the cloud and the second look disagree:
  31 fewer alerts, but the useful one of 24.11 04:34 (someone crouching at the household's
  car at night) is lost: both the second look and the local model called it a passer-by.
- **A stranger at our car must have stopped** (the person detector's track at two frames a
  second, the longest time anyone stayed in one place): the four useful alerts at the
  car had someone stay 6.5 s to 14.5 s, most false ones 1 s to 3.5 s; 4 s would have
  taken 15 whole-clip alerts and kept every rated useful one. Rejected: one of the 15 was
  the unrated 25.11 04:42 (the same
  scene as the useful 24.11 04:34: someone lingering at the car's rear corner at night,
  half hidden by it) the detector saw the person only now and then, and the measured stop
  was 3 s. The rule would drop exactly the alert that matters most. A gap-tolerant
  measure, checked on more of these night scenes, may be worth it later.
- **The second look stops an alert from 0.7 instead of 0.8** (configuration, not code):
  on the stored second looks it stops 9 more of the week's alerts (5 rated not useful, 4
  unrated that were looked at by hand: all not useful) and no useful one; the two useful
  alerts it disagreed with it was 0.6 sure about. On the replay above, scored on the same
  second looks, not useful firing 29 → 27 and useful 4 → 4; the most sure "no" about a
  useful alert was again 0.6. Left to the configuration: the margin is one step of the
  model's confidence.
- **Larger frames for the local judge** now that its slot holds 32 768 tokens: measured on
  two clips, 1024 px instead of 512 px took a call from about 1 950 to 2 830 tokens in and
  from 76 s to 88 s (queueing on the shared slot included). The alerts the household sees
  are decided by the cloud judge (`decides: cloud`); the local model's frames change its
  opinion, not the alerts.
