# ADR-0048: Incident mode keeps the minute before the alert, out of the rings

- **Status:** accepted, amends 0022 (what incident mode keeps)
- **Date:** 2026-11-30

## Context

A whole stay (ADR-0046) of a person who stood at a window for several minutes had a 19 s hole
just before the first alert: he stood still, the motion gate cut nothing, and incident
mode, which keeps everything a continuous camera sees, began only at the alert's clip.
The video of those seconds existed: the continuous cameras record into a ring that holds
minutes. Nothing asked for it before the ring was trimmed.

The incident's start (`since`) cannot simply move earlier: it is also the moment the
judge is told about ("a camera alerted at 09:13") and the key that merges two alerts and
lets a taken-back early alert end the mode it alone started (ADR-0038).

## Decision

1. **A separate field, `record_from`.** When an alert starts incident mode, serve writes
   `record_from` = the alert's clip start − `incident.keep_before` (1 minute, at most 10)
   beside `since`. Only the collectors read it; `since`, the judge's line and the merge
   rules are unchanged. Two alerts merged keep the earlier `record_from`; a file from
   before this ADR has none and the collectors keep from `since` as before.
2. **The collectors keep from it.** A continuous camera's incident cursor starts at
   `record_from` (and never before its own stream session); the stretches no motion clip
   covers are queued as clips like the rest of incident mode, the part before the alert
   as its own clips with the reason "incident mode: before the alert, from the ring". The
   pending clips hold the ring's segments from being trimmed from that moment on.
3. **What the ring no longer holds is said, not invented.** A clip from before the alert
   whose ring starts later says "the ring held it only from 09:12:40" (its sidecar's
   stop reason, and a log line); one with nothing left in the ring is logged and skipped.
4. **The judge's line for such a clip** says the alert came "shortly after this clip
   began", not "minutes before" it.

## Consequences

- A whole stay starts where the person was first recorded, without a hole, whenever the
  alert came while the ring still held that minute.
- Ring math on the test deployment (measured from complete 60 s segments in the
  RAM rings): front door 0.81 MB/s (6.5 Mbit/s) in a 250 MB ring, about 5 min held;
  street 1.10 MB/s (8.8 Mbit/s) in 300 MB, about 4.5 min (233 s at the moment of the
  measurement, one segment being written); yard 0.04 MB/s in 100 MB, about 40 min. The
  minute before an alert is still there when the alert comes within about 3 minutes of its
  clip's start on the front cameras: an early alert (seconds) always, an alert on a long
  clip judged after a queue not always. Covering the worst case seen (a 2 min clip judged
  2 min later, the minute before it 5 min old) needs about 350 MB for the front door and
  400 MB for the street ring, 200 MB more of the 1.4 GB RAM disk, which had 835 MB free:
  the household agreed, and the two rings were raised the same day (about 7 and 6 min).
- Storage: at most a minute more per camera per incident (about 50 to 65 MB on the front
  cameras), pruned like any clip.
- Compute: a stream copy out of the ring, as for every clip.

## Alternatives considered

- **Move `since` earlier** — it would tell the judge the alert came a minute before it
  did, and break the merge and the early-alert end.
- **Grow every clip's post-roll** — the motion gate has no idea a person is still there;
  a long post-roll keeps empty minutes of every passer-by.
- **Cut the hole out of the ring when a whole stay is asked for** — the ring is gone by
  then on the front cameras; an incident is the moment to keep it.
