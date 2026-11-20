# ADR-0034: One person, one identity per clip: faces follow the person's track, and a face too small to recognise again starts no identity

- **Status:** accepted, amends 0012 (what counts as one person), 0013 (the alert's "who"
  line), 0014 and 0016 (which faces start an identity)
- **Date:** 2026-11-20

## Context

On a test deployment a critical alert's "who" line read "one of us: Ada, Bob and
strangers: 10 (stranger #1545, 3rd time today; #3464, first time; … #3472 (small face),
first time)" (names replaced). All ten "strangers" were the two enrolled people it had
just recognised, in view for 85 seconds. It was rated "not useful, ours".

The face check had done what it was built to do, and that was the problem:

- the clip was 96 s long, so its first pass sampled a frame every 4 s; faces were 37 to
  64 px in the frames it looks at, mostly at an angle; each person was recognised in one
  frame only, at 0.41 against a threshold of 0.40;
- faces were grouped by likeness (an angled 40 px face matches nobody, not even the same
  person's other faces) and, for unreadable ones, by position over at most 0.8 s, which
  links the frames of one second look and nothing else. Every group that was not a
  recognised face was a person;
- since ADR-0016 every such group became an identity: readable ones a numbered one,
  unreadable ones a *weak* one. That day one camera alone made 502 identities (two others
  172 and 160); of that camera's identities made that day, 428 had no face clear enough
  to compare and all but 12 of the rest only faces under 64 px;
- the judge was told "faces matching nobody enrolled: 3" and that one unknown face was
  there "the 3rd time today", read the two enrolled people as someone trying a door, and
  the alert listed ten strangers.

The verdict worker already knows where people are: for a long clip it tracks the person
detector's boxes every second (ADR-0022) to judge windows around them, and the pre-filter
keeps its boxes on the event (ADR-0021). The face check used neither.

A related question was open since ADR-0030: should a small face next to a recognised
person count as that person? Being in the same clip is the wrong test: a stranger
standing beside them is beside them too. Being the same person over time is the right
one.

## Decision

1. **Faces are put on people.** The person detector's boxes over the clip are linked
   into tracks (`vidette.people.tracks`), and each face is put on the track whose box
   holds its centre, in the upper part of the box, at that moment (interpolated between
   the detector's frames). A track is one person:
   - a track with a face recognised as someone enrolled is that person, with every other
     face on it, readable or not, small or turned away;
   - a track with no recognised face is one person nobody enrolled ("unknown" with a
     readable face, "unclear" without);
   - a track with recognised faces of two enrolled people is not trusted: its other
     faces are grouped as before;
   - a face on no track, or inside two people's boxes about equally, is grouped as before
     (likeness, position over 0.8 s). Faces a person has only by their track lend that
     person nothing: no likeness or position link is made through them.

   This keeps ADR-0012's rule that an unreadable face is never assumed to be someone
   enrolled: a face is theirs only by being on the track of someone recognised, never by
   being in the same clip as them, so a third person whose face is never readable stays
   unknown and still wakes at an `unless_known` level.
2. **Linking is conservative.** A person moves at most 1.5 of their own heights a second
   (plus 0.6 for jitter) and may go unseen 2.5 s; one who stays in place (boxes
   overlapping by half) may go unseen 15 s. A box continues the track it is clearly
   closest to; a track no box continues is a person missed for a moment. A box two
   tracks could continue about equally, or a track two boxes continue, stops those
   tracks: two people crossing become four tracks, never two swapped ones. Two boxes at
   one moment sharing 70 % of the smaller are one person.
3. **Where the boxes come from.** The worker finds the person's track before the face
   check now (it used to after): a clip judged in windows hands its 1-second track over;
   otherwise the check asks for one only when it found faces in two frames or more, and
   the worker makes it then (one ffmpeg pass at 640 px, the detector every second); with
   no detector, the pre-filter's boxes kept on the event. No track: faces are grouped as
   before. `person_track` also gives a clip longer than its 150-frame cap the right times.
4. **A face too small or blurred to be recognised again starts no identity.** An
   unreadable face never starts or joins one (no more weak identities from live
   matching; a person can still make one by hand). A readable face joins an identity it
   clearly matches at any readable size, and starts one only at
   `people.identities.start_min_face_px` (64) or more. 64 is ADR-0014's own floor, where
   87 % of same-person pairs reached the join threshold (72 % from 40 px). Smaller, they
   are a stranger of that clip without a number. The floor is in the pixels of the frames
   the face check looks at, not scaled to the camera: the embedding is made from those
   pixels, whatever the sensor had.
5. **The alert counts people.** The "who" line is one short phrase: "our people: Ada,
   Bob", "one of us: Ada and 1 stranger (small face)", "stranger #12, 3rd time today" for
   one numbered stranger, "3 strangers" for more, never a list. Strangers are counted as
   the report's people, and never more than the judge counted beyond those recognised;
   anyone the household marked suspicious is still named. The judge's facts say how many
   faces were followed to the recognised people.
6. **Cleaning up.** `vidette people identities tidy [--since] [--camera] [--apply]` lists
   the identities today's rules would not have started (every face weak or under the
   floor) that nobody decided anything about (no name, mark, promotion, sighting added by
   hand or kept apart, or answer on a face in an event's or clip's report), and with
   `--apply` removes them after a backup of the database, as retention would within 30
   days. They are removed, not hidden: biometric data of passers-by that no rule needs;
   the backup restores them.

## Consequences

- ✅ The clip above, checked again with its stored 113 person boxes: two people, both
  recognised, 47 more faces followed to them, no stranger, no identity made; the line
  reads "our people: Ada, Bob".
- ✅ Far fewer identities: of the 485 identities that camera made that day, 473 would not
  have been started.
- ✅ A long clip costs nothing more (its track was being made anyway). A short clip with
  faces in two frames or more costs one more pass before the judge: decoding the clip at
  one frame a second and the detector on each frame (about 0.1 s a frame on an
  Apple-silicon CPU).
- ⚠️ **A swapped track would hand a stranger's faces to someone enrolled.** Linking stops
  where two people could be confused, a track with two enrolled people lends nothing,
  and a face is put on a track only inside one person's box. The judge's own count still
  guards the routing: everyone it counted must be recognised for `unless_known` to stay
  quiet, and `always` levels wake regardless. Tripwire: a missed alert where the report
  shows a stranger's faces on an enrolled person.
- ⚠️ **People seen only from afar get no number,** so a stranger who passes ten times at
  40 px is ten unnumbered strangers, and the recurrence rule cannot count them. That was
  already mostly true (small faces rarely matched each other); now it is honest instead
  of noisy. More pixels on faces (a camera, or a face check at the camera's full
  resolution) is the way to more numbers.
- ⚠️ A face in a stretch the detector missed, away from where its person stood, is grouped
  as before.
- No accuracy figure for tracking: one clip checked again and synthetic tests. The
  usefulness ratings (ADR-0033) will say whether alerts rated "ours" drop.

## Alternatives considered

- **A small face next to a recognised person is that person** (the question after
  ADR-0030): a stranger beside them is next to them too; it would weaken the fail-toward-
  alerting rule for the case it exists for.
- **The judge's person count alone** (two counted, two recognised: the rest are them):
  the judge counts what is in its few frames, not the whole clip, and miscounts
  (ADR-0030). It caps the alert's count; it does not decide who a face is.
- **Lower the face-match thresholds for small faces:** more joins, and joins of
  different people, which invent visits and quiet alerts.
- **Denser face sampling, so faces link by position alone:** several times the face
  check's cost on long clips, for what the detector's track already says.
- **Hide the old identities instead of removing them:** keeps biometric data no rule
  uses; retention would remove them anyway, and the backup restores them.
