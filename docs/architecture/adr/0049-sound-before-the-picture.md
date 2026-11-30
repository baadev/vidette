# ADR-0049: A recording whose sound came before its picture keeps the picture alone

- **Status:** accepted, amends 0046 (what a clip carries)
- **Date:** 2026-11-30

## Context

Since ADR-0046 the collectors record a camera's sound. A camera that sleeps behind a
battery base station wakes and sends its sound at once, and its first key frame seconds
later (18 s on one clip measured the day it shipped). Such a clip began with sound alone;
the container's time started at the sound. Its early window, the first 8 to 12 seconds,
had no picture at all: extracting a frame from it, the face check and the pre-filter
failed with "Output file does not contain any stream", twenty times in an evening.

Cutting the sound to the picture's start does not work for such a camera: its sound
timestamps jump, and a copy trimmed to the first key frame (on the output side, which is
accurate; on the input side a stream copy keeps sound from before the seek) had its sound
start 20 s after its picture. Re-encoding the sound to repair it would cost a decode and
an encode for a microphone nobody has asked to hear from that camera.

## Decision

1. **Sound more than 0.5 s before the first picture (`LEAD_S`) marks a waking camera's
   recording: it keeps its picture alone**, a stream copy from its first frame, and the
   clip's start time moves by that lead, so frame times and the timeline are the
   picture's. Early windows are cut from the picture-only copy. A camera whose sound and
   picture start together keeps both, as in ADR-0046. If the picture-only copy fails, the
   recording is kept as it is.
2. **Every frame extraction maps the video stream explicitly** (`-map 0:v:0 -an`): the
   judge's frames, the key frames of a clip, the face check's samples, the pre-filter's
   thumbnails and the image helpers, whatever stream comes first in the file.

## Consequences

- A waking camera's clips have no sound again, as before ADR-0046; the continuous cameras
  keep theirs.
- Clips already written with sound before their picture stay as they are; frame
  extraction reads their picture (the first frame at or after the time asked for).
- Tripwire: if such a camera's sound is wanted, it needs its timestamps repaired (or the
  sound re-encoded against the picture's clock); measure how its timestamps jump first.

## Alternatives considered

- **Trim the sound to the picture** — unreliable for this camera's jumping timestamps.
- **Make the early window longer** — a window that waits for the picture waits as long as
  the camera does: the early alert would no longer be early.
