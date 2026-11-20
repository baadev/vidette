# ADR-0032: The household's own vehicles: the judges know them, and a policy rule says who may touch them

- **Status:** accepted, amends 0029 (what `share_identities` sends) and 0030 (what the
  reference block holds)
- **Date:** 2026-11-20

## Context

On a test deployment the household parks its cars in view of a camera, along a narrow
shared driveway where others park, load and drive all day. The household's request: what matters
most is anyone interacting with *its* cars; other cars are secondary.

The policies could not say that. A scenario such as `car_tampering` ("forces or tries a car
that stays shut") or `car_use` ("gets in, loads, drives off") is about any car, and the
judge had no way to know which cars are the household's: every car in the driveway looked
alike to it. Ordinary use of the household's car by someone who is not the household (a
door opened, someone leaning in) read as `car_use`, the same as a neighbour getting into
their own car.

Who is "the household" is already settled for people: the local face check recognises
enrolled people (ADR-0012), an unreadable face is never assumed to be one of them, and a
cloud judge may be told the household's names and see its face crops only with
`share_identities` (ADR-0029), in a labelled block before the scene (ADR-0030).

## Decision

1. **`understanding.household.vehicles`**: up to 6 vehicles, each an `id` (never told to a
   model), a `description` in the judge's words, an optional `title` for alerts, an
   optional `plate`, an optional `reference` photo (a local file, typically cut from one of
   the cameras' frames) and the `cameras` where it usually stands (default all).
2. **Both judges hear them.** On a clip from one of its cameras, the facts get one line
   listing that camera's vehicles by number ("The household's own vehicles …: 1: white
   hatchback with a roof box; 2: …"), and a policy with levels asks for one more answer
   field, `household_vehicle`: the number of a household vehicle a person touches, opens,
   leans into, looks inside, sits on or hits, 0 for none; just walking by is not. The
   verdict keeps the vehicle's `id`.
3. **What goes where.** The description goes to every judge: it says no more than the
   frames show. A plate goes to a local model always and to a cloud judge only with
   `share_identities`. The reference photos go only to a cloud judge with
   `share_identities`, shrunk to 384 px, after the household's face crops in the reference
   block, each right after a line naming it ("Reference photo 4 of 5: household vehicle 1,
   white hatchback with a roof box (taken earlier, not in the scene)"); with no face to
   share they stand alone. A local model never gets them: its shared slot has no room.
4. **The rule is the policy's, `household_vehicles: {stranger, household}`.** When the
   judge names a household vehicle:
   - the person is *household* only when the local face check recognised everyone the
     judge counted as someone enrolled, and saw no other face. Anyone else is a
     *stranger*: no face check, a face too small to read, a familiar neighbour
     (ADR-0016), a second person nobody recognised. The cloud judge's own recognition
     from the reference photos does not count: an uncertain match never silences an alert
     (ADR-0012);
   - a stranger's verdict below the `stranger` scenario's level is raised to it, only when
     the judge pointed at a frame of its subject (an alert without one is an assumption,
     ADR-0017); one already at that level or higher (`car_damage`) stays;
   - the household's verdict that named `stranger` is lowered to `household`; anything
     else the policy alerts on still counts whoever does it;
   - an abstention, and a verdict without a household vehicle, are left as they were.
   The verdict keeps how the rule read the person (`vehicle_rule`) and the scenario the
   judge named when the rule replaced it (`named`). The rule runs inside the judge, so
   `vidette eval alerts` replays it, and both judges' opinions (ADR-0027) carry it.
5. **The alert says so** in one line: "🚗 Our vehicle: white hatchback · the person is not
   recognised as one of us".

## Consequences

- ✅ Any interaction with the household's vehicles by someone the face check did not
  recognise becomes the alerting scenario, whatever the judge called it. The household
  getting in, loading or driving with a readable face goes to the digest.
- ⚠️ **Louder for the household itself.** Getting into one's own car is mostly done with
  the back to the camera; when the face check cannot read the face, the household's own
  use alerts. That is the household's choice (an unreadable face is never assumed ours);
  the 👎 reason "ours" and calibration (ADR-0020) record it, and a scenario of a `wake:
  always` level never leaves the alerts.
- ⚠️ A judge that reports a household vehicle for a passer-by brushing past it raises a
  false alert; the answer field excludes "just walking by" in words, and the household's
  👎 are the measure.
- Compute: one line of facts (about 15 tokens a vehicle) and one answer field on clips of
  the vehicles' cameras. For a local model with a 2048-token slot that holds the answer too,
  it is tight: on the test deployment a clip of that camera came to 1925 prompt tokens with
  the first wording (answers up to about 115), so the wording was shortened; a long answer
  cut at the slot's end is an abstention, never a wrong alert. With `share_identities`, a 384 px photo is about 150 to 200 image
  tokens per vehicle on each cloud call of those cameras. Storage: three short fields on a
  verdict that names a vehicle. Latency: none (the photos are read and shrunk once a
  minute at most).
- Privacy: a plate is personal data. It stays in the local config, goes to a local model,
  and leaves the house only with `share_identities`; `vidette validate` says what goes.
  Deep analysis, the assistant and the "same person" check do not hear about the vehicles.
- Tripwire: if over a week of the household's marks more than half of the alerts the rule
  raised are the household itself, add a quieter path (a level that wakes `unless_known`
  for the household's own vehicles) instead of loosening "an unreadable face is not ours".

## Alternatives considered

- **Describe the cars in the policy's words.** Every policy repeats them, the plate goes
  wherever the policy goes, and nothing makes the judge say which car it was.
- **Let the cloud judge decide who is the household from the reference photos.** It sees
  faces too small for the local check, but an uncertain match would then silence an alert,
  which ADR-0012 rules out.
- **A vehicle detector and plate reader.** A model and a dependency for what the judge
  already sees in the frames it is sent; plates are unreadable on most of a test
  deployment's footage anyway.
- **A new scenario for "someone at our car".** The policy already has the words for what
  happened; the rule only decides whose act it was, which is a fact about the household,
  not a new kind of event.
