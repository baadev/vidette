# ADR-0024: A camera's own detector is evidence for the pre-filter, never a verdict

- **Status:** accepted, amends 0021
- **Date:** 2026-11-20

## Context

Many PoE cameras run a person / vehicle / animal detector on board (Reolink calls it AI
detection) and answer "what do you see right now" over their HTTP API. On a test
deployment the household rated 25 alerts in six days; three of the wrong ones were cats
the judge described as a person in the yard at night, and the pre-filter's detector
(ADR-0021) had scored those cats as a possible person, so nothing stopped them reaching
the judge. A second detector with a different model, running on the camera at full
resolution, is cheap evidence: one small HTTP request a second, no frames leave the LAN.

It is also a detector Vidette does not control: its thresholds, its firmware updates and
its clock are the vendor's.

## Decision

- Cameras listed under `understanding.camera_ai.cameras` are asked every `poll_every`
  (1 s) by `vidette serve`; the answers are kept for `keep` (15 min). For each clip, what
  the camera said from `pad` (3 s) before it to `pad` after it is kept on the event as
  `intent.camera_ai` (seen classes, seconds, how many answers, whether they cover the
  clip). Listing a camera changes nothing else.
- With `onboard_ai: true` on a camera, the pre-filter uses it, narrowly:
  - the camera saw a person: the clip is judged first (`now`, reason `camera_person`);
  - the camera saw an animal and no person at any moment, its answers cover the clip, and
    the pre-filter's own best person score is below `animal_max_person` (0.35): the clip
    is not judged (`skip`, reason `camera_animal`), so no alert can come from it;
  - anything else, or answers with gaps: nothing changes.
- Incident mode (ADR-0022) still wins: during it nothing is skipped.
- Credentials come from a KEY=VALUE file (`credentials_file`), never from the config; the
  password and the session token are never logged.
- `onboard_ai` ships off. It is turned on for a camera when `vidette eval alerts` on
  rated alerts *from that camera* shows wrong alerts removed and no right one lost.

## Consequences

- An animal-only clip on a camera with `onboard_ai: true` costs no model call and cannot
  wake anyone. A person is lost only if both detectors miss them while the camera reports
  an animal.
- Every listed camera gets one HTTPS request a second from the server (about 90 ms each on
  a test camera). A camera that stops answering only loses its evidence; it is retried
  with a growing pause and reported once as a system event.
- The rated alerts of the test deployment all came from cameras without an onboard
  detector, so the rule has no measured effect yet. Tripwire: a right alert in
  `vidette eval alerts` that the rule would have skipped turns it off.

## Alternatives considered

- **ONVIF events (pull-point subscription):** event-driven and standard, but needs a SOAP
  stack and per-vendor topic names; the vendor HTTP call is one request and covers the
  three classes. ONVIF can be another `kind` later.
- **Polling in the collector and writing the sidecar:** the collector already talks to the
  camera, but it is configured by launchd arguments per camera; the server already owns
  the policies and the pre-filter, and one place keeps the credentials.
- **Telling the judge what the camera saw:** changes the prompt for every clip and lets a
  vendor's detector argue with the model; kept as evidence on the event instead.
- **Veto after the judge:** costs the model call and still needs the same rule.
