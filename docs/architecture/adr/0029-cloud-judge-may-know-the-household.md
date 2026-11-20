# ADR-0029: Opt-in: the cloud judge may know the household's names and faces

- **Status:** accepted, amends 0012 (known people stay local) and 0026 (what a cloud judge
  is sent)
- **Date:** 2026-11-20

## Context

With the cloud judge on (ADR-0026), a test deployment's household rated 25 of its alerts
and `vidette eval alerts` replayed them: the cloud judge still sent 4 of the 21 alerts
marked wrong, and all 4 were the household itself, coming home or leaving, on cameras
high up and far away where the local face check found no readable face. The cloud judge
was told "nobody recognized" and saw a person at the door; it could not do better.

Until now a cloud judge never heard a name and never saw a reference photo, by design:
known people are local (ADR-0012), and CLAUDE.md lists "no cloud biometrics" among the
privacy promises. The household of that deployment asked for the opposite for itself: to
send its own names and faces to the vendor so the judge can tell them from strangers.
Other users will not want that, and some may not be allowed to.

## Decision

- **One switch, off by default:** `understanding.vlm.cloud.share_identities: false`.
  Turned on, the cloud judge (and only the judge: not deep analysis, the assistant or the
  "same person" check of ADR-0023) is told, with every clip it judges:
  - the names of the people the face check recognized in the clip, as a local model
    hears them ("recognized Sam (0.62)");
  - the names of the people enrolled in `people.dir`, next to `reference_faces` (default
    2, at most 2) of their reference face crops each, at most 6 in all (one of everyone
    before anyone's second).
- **Which crops:** the aligned 112 × 112 JPEG crops the store cut from the photos the
  household enrolled (`faces/<id>.jpg` of kind `enrolled`), the largest source face
  first. Never a crop confirmed from footage, a whole photo, an embedding, the store's
  JSON, anything of a folder without `person.json`, or anything of an anonymous identity
  (ADR-0014): no name someone gave one, familiar or not, and no crop. The crops are read
  as they are; nothing new is written.
- **Where they go in the request:** after the clip's frames, with one line saying which
  images are whose and that frame numbers in the answer count the clip's frames only, so
  `subject_frames` and `first_person_frame` keep their meaning; a number past the clip's
  frames is ignored as before.
- **Said where it is decided:** `vidette validate` says what goes to which vendor when
  it is on, and that there is nobody to share when known people are off. The eval's
  fingerprint includes the switch, so replays with and without it are kept apart.
- CLAUDE.md's prime directive 4 names this as the second opt-in exception, next to
  ADR-0022's clothing colours.

## Consequences

- With it on, the household's names and a few face crops leave the house with every
  candidate clip (about 1,200 calls a day on the test deployment): six 112 px crops are
  about 100 to 150 image tokens a call, about 3 % more input with Haiku.
- The vendor's terms for API data apply to faces as to frames; in some places sharing
  biometric data of the household needs everyone's consent. The docs say so; the switch
  is per deployment, not per person: enroll only people who agreed.
- Nothing changes for anyone who leaves it off: the existing tests that pin "no name, no
  reference photo, only the clip's frames" still run against the default.
- Tripwire: if `vidette eval alerts` with it on does not remove "one of ours" alerts
  without losing a right one, it is not worth what it sends; say so in the docs and
  recommend it off.

## Alternatives considered

- **Per-person consent flags in the store.** Finer, but every person enrolled is someone
  the household chose to enroll; one switch per deployment is simpler to reason about
  and to audit. Can be added later without changing this one.
- **Embeddings instead of crops.** A vendor's model cannot use an SFace embedding, and an
  embedding is the more sensitive template.
- **Whole reference photos.** More pixels of the person (and of whoever else is in the
  photo) for no better judgment than an aligned crop.
- **Names only, no faces.** Kept as `reference_faces: 0`; a name alone does not help a
  judge that cannot read the face.
