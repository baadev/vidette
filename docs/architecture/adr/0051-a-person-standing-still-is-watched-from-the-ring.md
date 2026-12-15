# ADR-0051: A person who stands still is watched from the ring, kept on video and judged as a stay

- **Status:** accepted, amends 0011 (the ring gets a second reader) and supplements 0046
  (the whole stay) and 0022/0048 (what a continuous camera keeps)
- **Date:** 2026-12-15

## Context

On 15.12 at 22:26:30 a man walked in and stopped by a fence across from the front door,
in view of the street camera. Its motion clip (22:26:25–22:26:37) showed him arrive and
stop; the next one (22:28:02, someone else walking past) showed him still standing at
22:28:05. Between 22:26:37 and 22:28:02 nothing was recorded: a person standing still
makes no motion, so the clip ended while he was there. The camera's RAM ring (about six
minutes of ~60 s segments) had rotated by the time anyone asked. The judge called both
clips passers-by, correctly for what each showed; the stay itself was never seen.

Measured on those two clips and on the live ring:

- **YOLOX-S on the whole picture barely sees him.** At night, under infrared, a still
  figure at the left edge, about a tenth of the frame wide: on 1 fps frames of both clips
  the pre-filter's detector gave him 0.11 to 0.22 (mostly nothing above 0.3) on the whole
  picture, and **0.65 to 0.86 on a square around the place he stood** (all 14 frames of
  the second clip; in the first, from the moment he stopped). Through this decision's own
  square, following him from the pre-filter's last sighting of him walking in: 0.40 to
  0.85 on every frame from 22:26:35, when he had stopped, and the man walking past at
  22:28:03 outside it.
- **The ring is fresh enough.** The collector writes the open segment in half-second
  clusters. A frame read 1 s behind its last write took 0.2 to 0.4 s to decode (4K H.265,
  a key frame every 1.9 s) and was 1.4 to 2.9 s old when asked for; a segment's name puts
  it within about a second of the camera's on-screen clock. The detection stream is not
  needed.
- **The camera's own AI did not see him either** (ADR-0024: people false in all three
  street clips of those minutes, 18 to 33 polls each).

ADR-0011 made the ring a lookback buffer with one consumer, the clip cutter, and named
"object detection" and "running inside `vidette serve`" as the line to Frigate. ADR-0046
chains a person's events into a whole stay, but only from what was recorded; ADR-0048
keeps the minute before an alert, but only once there is an alert.

## Decision

1. **A clip with a person starts a watch** (`presence.cameras`, off by default; a camera
   with a ring). When the pre-filter saw a person in a finished clip of a watched camera
   (a score from `possible_person`, not only a shape that is always there), `vidette
   serve` looks at that camera's ring every `presence.every` (15 s), at the place the
   person was last seen in the clip. It uses the pre-filter's detector already loaded in
   serve; never a model. One watch per camera: a clip with a person while a stay goes on
   changes nothing; a newer clip replaces a watch that has not found its person yet. A
   clip that ended more than two minutes ago starts none.
2. **A look is one frame and one detection on a square around the place**: the newest
   frame of the ring (1 s behind its last write), turned upright with the camera's
   rotation, cut to a square three times the person's larger side (at least a fifth of
   the picture's shorter side), at the detector's 640 pixels.
3. **"The same person" is only a box at about the same place**: centres at most 1.5
   widths apart across and 0.75 heights up or down (the larger box's), areas within three
   times, a score of at least `presence.min_score` (0.35). The nearest such box moves the
   place on. Any person elsewhere does not count, so passers-by never chain into a stay.
   Nothing about how anyone looks is used (ADR-0014): two people in turn at one spot are
   one stay of "a person", never "the same person".
4. **What was already there is never the person.** Before the first look, the frame one
   second before the clip began is looked at the same way; person-like shapes there
   (from `possible_person`: a post, a statue) are never taken for the person
   (ADR-0021's same-spot rule). The pre-filter's memory of such shapes is not used: it
   learns from clips while a stay goes on and could take the standing person into it.
5. **A stay ends** after `presence.empty_looks` (3) looks in a row without the person
   (about 45 s), or when the ring gives no picture that often, and a watch never runs
   longer than `presence.max_watch` (20 min). A clip with a person after that starts a
   watch again only for someone who was not already there.
6. **The collector keeps the stay on video.** While the watch finds the person, serve
   writes `presence.json` next to its database (like incident mode's file, ADR-0022):
   that camera, the stay, keep from the end of the clip that started it, until a lease
   two looks ahead. The camera's collector keeps the stretches its motion gate did not
   cut out of the ring as clips of `presence.chunk` (60 s), stop reason "presence watch: a
   person standing still"; when the stay ends serve sets the lease back to a look after
   the last sighting and the collector keeps the rest up to it. If serve stops, the
   lease runs out by itself. A stretch incident mode keeps already is not kept twice.
7. **A stay is judged as a stay, through the usual path.** A kept clip of a stay is an
   event like any clip. It is judged only when the stay has lasted `presence.judge_after`
   (60 s), the person was at the place during it, and no clip of that stay was judged
   within `presence.rejudge_every` (5 min); the others are evidence, never judged on
   their own, and count as person events for the whole stay. The judged clip goes to the
   judge that takes a person (the cloud judge first, as a candidate), one call: frames
   spread over the clip, frame 1 whole and the others enlarged on where the person stood,
   and one line: the person stood still about N minutes since HH:MM:SS, kept because a
   motion camera records nothing then, say what they are doing (waiting at a door, for a
   ride or a delivery, a neighbour or the household, or watching this house). Then the
   rules every alert goes through: only the household (ADR-0037), the second look
   (ADR-0042), the bot's collapse of repeated alerts, incident mode, the links. The event
   keeps `intent.presence` (the stay, since, minutes) and the alert says how long.
8. **The whole stay includes it.** The kept clips are person events of the camera, so
   ADR-0046's chain (`STAY_GAP_S`) runs through the minutes nobody moved.

## Consequences

- Tonight's case: the clip of 22:26:25 is picked up about 20 s after it ends; the first
  look finds him at the fence; the collector keeps 22:26:37 onwards; the first kept clip
  ends about a minute after he stopped and is judged with "stood about 1 min". Whether
  that alerts is the policy's call: with the test deployment's policy, "standing on the
  street, even along the house wall" is `passer_by`. A scenario for someone standing for
  minutes watching the house is the household's to add (docs/presence.md).
- Compute: a look is a frame decoded out of the ring (0.2 to 0.4 s, hardware decoding)
  and one detection (about 0.1 s); a watch with nobody left costs three looks. A street
  camera with a hundred clips with people a day: a few minutes of CPU a day. A stay of
  20 minutes: 80 looks.
- Model calls: one per judged clip of a stay (at most one per 5 minutes of it, four for
  the longest), plus the second look when it alerts.
- Storage: a stay is kept whole, about 65 MB a minute on a 4K street camera (1.3 GB for
  20 minutes), pruned like any clip.
- Latency: the first judged clip ends about a minute after the person stopped and is
  judged 20 to 40 s later (the folder's poll and settle, the judge).
- Privacy: nothing new is stored about anyone; the place is a box, compared only with
  the boxes of the same watch, and forgotten an hour after the stay.
- ⚠️ The worst case for YOLOX-S: a still figure far away at night. The enlarged square
  is what makes it work; a figure smaller than the measured one, or half hidden, ends the
  stay early (three empty looks) and the motion clips stay as before.
- ⚠️ A passer-by at the very place at the moment of a look continues the stay for one
  look; a busy pavement could stretch a stay a little. Two people in turn at one spot are
  one stay, and say so only as "a person".

### The tripwire of ADR-0011, moved

The ring gets a second reader: serve, read-only, a frame every 15 s, only for a watch a
clip with a person started, never longer than 20 minutes, and object detection runs on
those frames. Still stop, and use Frigate, if any of these is ever needed: watching the
ring without a clip that saw a person, detection on every frame or all the time,
browsing or searching the ring, a timeline, a restream. And if watches run for more than
an hour a day on a camera, they are starting on something that is always there: fix
that first.

## Alternatives considered

- **The camera's own AI as the trigger or the "still there"** (ADR-0024): it said no
  person in all three clips of those minutes.
- **The detector on the whole picture**: 0.11 to 0.22 for the standing man; the square
  around him gave 0.65 to 0.86.
- **The detection (sub) stream instead of the ring**: a second RTSP session per camera,
  a smaller picture where the person is smaller still, and the ring is already 1.4 to
  2.9 s fresh.
- **Any person in the picture continues the stay**: a stream of passers-by on a street
  becomes one long stay.
- **Link people by clothes or appearance** (ADR-0022's cue): ruled out by ADR-0014
  outside its one narrow use.
- **A longer motion post-roll** (ADR-0048 rejected it too): the gate has no idea a
  person is there; it keeps empty minutes of every passer-by.
- **Judge every look** (a call every 15 s): 80 calls for a 20-minute stay; one call a
  stay, again every 5 minutes, sees the same.
- **Serve cuts the clips out of the ring itself**: the collector owns the ring and the
  dataset (one writer), and already keeps incident mode's stretches the same way.
