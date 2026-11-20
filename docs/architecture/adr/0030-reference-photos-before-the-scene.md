# ADR-0030: Reference photos come before the scene, each labelled, and a late opinion never alerts with `decides: cloud`

- **Status:** accepted, amends 0029 (where the reference photos go in the request) and
  carries out 0027 (`decides: cloud` keeps a late local alert only)
- **Date:** 2026-11-20

## Context

ADR-0029 put the household's reference face crops after the clip's frames, with one line
saying which image numbers were references and that frame numbers count the clip's frames
only. On a test deployment, from the first hour with `share_identities` on, the cloud
judge answered `persons: 2` on almost every clip with a person, and on clips with nobody
in them: two people were enrolled, and their reference crops were counted as people
present. One household member alone in the yard became "a person and two more people",
the routing rule "everyone the judge counted was recognized" (ADR-0013) could not hold,
and an alert went out. A line of text far from the pictures did not keep the model from
reading every picture as part of the scene.

On the same day a second alert for one event came from the local model's late opinion
(mode `compare`, ADR-0027) after the cloud had said no. The household's rule: one alert per
event, the first verdict stands, the second judge is kept for scoring only. ADR-0027 says
so for `decides: cloud`, but the code let a late local alert through when the cloud had
answered "unsure".

## Decision

1. **The reference photos come first, apart from the scene.** A request with references
   is: the policy, the clip's facts and one paragraph saying that the photos before the
   scene are the household's own people, not from this camera, never people present and
   never frames; then the photos, each right after a line naming it ("Reference photo 1 of
   3: Alice (not in the scene; never count as a person present)", the first one under a
   heading); then "THE SCENE: the camera's N frame(s) of the event", each frame right after
   "Scene frame n of N". The answer's `persons` is asked for "in the scene frames only,
   never the reference photos"; frame numbers are the scene's (1 to N), as before.
2. Clients take an optional caption per image (`captions`), sent as a text part right
   before it; without references nothing changes.
3. **With `decides: cloud` a late second opinion never alerts and never raises an
   alert.** The first verdict stands, the local opinion is kept on it (the alert's opinion
   line is edited, which does not notify). An undecided clip (the cloud unsure) the local
   model calls quiet is settled as dismissed; one it calls an alert stays undecided, with
   both opinions kept. `decides: either` keeps its late alerts (ADR-0027).

## Consequences

- ✅ Replayed on the three yard clips of that afternoon: `persons` 1 on each (2 before);
  the clip of the household member on the stairs became `household_member`, no alert.
- ⚠️ The other two still alert, by rule, not by the miscount: the face check saw only a
  face of 18 px it could not read (or that one next to the recognised face), and an
  uncertain match never silences an alert (ADR-0012). Treating an unreadable face that never
  shares a frame with the recognised one as the same person would remove such alerts; that
  weakens a privacy-and-safety rule and is left to the household's decision.
- ⚠️ A few more text tokens per call (one caption per image, about 100 tokens with six
  references); the prompt cache is unchanged (the cached part is the policy).
- ⚠️ With `decides: cloud`, a real event the cloud could not tell and the local model saw
  sends nothing; the local opinion is on the event for `vidette eval alerts --opinions`.
  That is the household's choice of one alert per event; `decides: either` is the
  louder product default.
- Tripwire: if the judge still counts the references (a `persons` above the faces it
  describes on clips with one person), stop sending reference photos and keep the names
  only (`reference_faces: 0`).

## Alternatives considered

- **Keep them after the frames with a better numbering line**: the line existed; the
  model counted anyway. Labels next to each picture are what a model reads.
- **Send each reference as a separate earlier message turn**: the API allows it, but one
  user turn with labelled parts keeps the prompt cache and the clients simple.
- **Drop reference photos, names only**: loses what the opt-in was for (recognising the
  household when the local face check cannot read a face); kept as the tripwire.
