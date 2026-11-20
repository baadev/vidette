# ADR-0031: Pruning: a new clip beats an old one nobody needs, and faces keep their video within a quarter of the cap

- **Status:** accepted
- **Date:** 2026-11-20

## Context

`vidette collect --prune-oldest` makes room under `--max-size` by deleting the oldest
clips nothing needs. Until now it never touched a clip younger than `--prune-min-age`
(24 h) or any clip with faces: a sighting of an anonymous identity (ADR-0014) or a face
decision about a known person (ADR-0016). Both rules assumed a camera fills its cap in
days.

On a test deployment a street camera was replaced by a 4K one that writes about 0.55 GB
of clips an hour. Its folder reached its 15 GB cap with 735 clips younger than 24 h and
547 clips kept for faces (passers-by, seen all day). Nothing was left to prune, and from
11:11 to 15:02 the collector dropped 182 motion clips. A dropped clip is never judged:
for four hours the camera had only its 8-second early windows. The collector logged each
drop, but the log line carried no level and nothing else said so.

The 24 h rule was meant to give a verdict, an answer in Telegram or a label time to
arrive. The live verdict comes within minutes, and a clip it alerts on is kept as an
alert; Telegram answers are about alerts; labels and drafts keep their clips the moment
they exist. Deep analysis (ADR-0019) is best effort and its queue can be days long, so
it cannot be what holds clips. The face rule kept the whole clip for as long as the
identity's retention (30 days): on that camera, more than the cap within a week.

## Decision

1. **A new clip beats an old one nobody needs.** When room is needed, the oldest clip
   that no reason keeps goes, however young, before a new clip is dropped. Only the last
   hour is protected by age (`--prune-min-age`, default `1h`, was `24h`): time for the
   live verdict. Labelled clips, alerts and marks, and clips near an alert on any camera
   stay as before.
2. **Faces keep their video within a quarter of the cap.** Of the clips kept only for
   faces, the newest keep their video while the videos fit in `FACE_SHARE` (25 %) of
   `--max-size`. Older ones, when room is needed, lose their video and early window,
   oldest first in the same order as any clip; their sidecar (with the face report a
   decision is taken back from), key frames and face crops stay, under 1 MB a clip, for
   as long as the faces need them (an anonymous identity's sightings end with its
   retention). A clip kept for faces and for a stronger reason (a label, an alert or
   mark, the moment of an alert) is kept whole for that reason.
3. **The same for every camera.** The rules live in the pruner every collector uses
   (Eufy cameras behind a base station and continuous RTSP cameras alike); the defaults
   above need no flag.
4. **A lost clip is never silent.** Every motion clip that is not kept is a `WARNING`
   line in the collector's log, and the log now shows the level of warnings and errors.
   The collector keeps the times of its lost clips of the last 24 hours, and since when
   its disk guard stops recording, in its state file; `vidette serve` reads them for
   `/status` in Telegram (the camera's line gets "⚠️ N clips not kept in 24 h").
5. A prune that finds nothing to free is tried again after a minute, not ten: on a busy
   camera a clip turns old enough every few seconds.

## Consequences

- A busy camera keeps its newest clips instead of a day of old ones: the folder holds as
  many hours as the cap allows, oldest uninteresting ones first out. A quiet camera is
  unchanged: it rarely reaches the cap, and when it does the oldest go as before.
- Unlabelled clips may now be gone before anyone drafts labels for them (`label draft`
  works on the clips that are there). Clips worth keeping for evaluation must be drafted
  or labelled while they are in the folder, as before; there are simply fewer old ones.
- Deep analysis may find the clip of a queued event already pruned; it skips such events
  as it does any missing clip.
- A clip with faces past the share shows "Clip not available" in serve, like any pruned
  clip; the face report, key frames and crops remain, so face decisions can still be
  changed or taken back. Re-running a face check on such a clip is no longer possible.
- Budgets: a prune additionally reads the size of each face clip's video (a `stat` per
  file); a futile prune runs at most once a minute instead of once every ten. No change
  to latency or compute of the live path. `/status` reads one small file per clip folder.
- Tripwire: if the face-only remnants (key frames and reports) ever take a noticeable part
  of a cap, or a camera loses clips while "faces (key frames only)" grows, revisit the
  share or cap the remnants by count.

## Alternatives considered

- **Derive the age protection from the folder's hourly volume** (protect only as many
  hours as fit in part of the cap). It keeps a number that has no reason left once alerts,
  marks and labels protect themselves; "new beats uninteresting" is the same thing
  without the arithmetic.
- **Keep the newest N clips with faces per camera.** A count means very different sizes on
  a 4K camera and a battery camera; a share of the cap follows the camera's bitrate.
- **Drop face protection entirely after a few days.** The face report is what a decision
  is taken back from, and it costs almost nothing; only the video is expensive.
- **Raise `--max-size`.** It moves the wall without changing what hits it, and on a disk
  with little free space it trades a full folder for a full disk (the free-space floor
  stops every camera, and pruning never runs for it).
