# ADR-0050: A base station's camera records its picture alone in continuous mode

- **Status:** accepted, amends 0046 and 0049
- **Date:** 2026-12-01

## Context

ADR-0049 kept a waking camera's clips to their picture when the sound started more than
0.5 s before it. In continuous mode the same camera still missed early windows: a third
of a night's early windows of the yard held no picture at all, and their face checks
failed ("Failed to set value '0:v:0' for option 'map'"), while the clips cut a minute
later looked normal.

The cause is not a late picture but two clocks. A camera behind a base station stamps its
sound and its picture on clocks that drift apart while the session runs. In one ring
segment of the yard the sound runs 0–60 s and the picture of the same minute 143.8–203.8 s;
over half an hour the gap grew from 137 s to 146 s, and the clips of the night show it
growing from 18 s to 69 s. The segmenter resets both streams by the same amount, so the
gap stays in every segment. Two things followed:

1. The ring is cut by its container's time, which is the sound's. An early window of the
   last few seconds kept the sound and not one frame; a clip kept a picture from a
   different stretch of the stream than its window.
2. ADR-0049 measured the lead with the streams' `start_time`, which Matroska reports as 0
   for both here, so it never saw the gap.

The other continuous cameras (street, front door) keep sound and picture within 0.05 s.

## Decision

1. **With `--base-station`, the continuous ring records the picture alone**
   (`continuous_command(..., sound=False)`: `-allowed_media_types video`, no audio map).
   Cuts, early windows and clips then all run on the picture's clock. Such a camera's
   clips had no sound since ADR-0049 anyway.
2. **The lead is measured on the first packets** of the video and the audio stream
   (`first_packet_s`), not on the streams' `start_time`.
3. **An early window with no frame is not written**: the window is dropped with a warning
   and the clip follows as usual, instead of an early window that every check fails on.

## Consequences

- The yard's clips and early windows have no sound; the street and front door keep theirs.
- A camera that is not behind a base station but drifts the same way would show the same
  symptoms; the first-packet measure makes its clips keep their picture alone (ADR-0049),
  and the empty-window guard stops broken early windows. Tripwire: any camera whose
  segments show a growing gap between `first_packet_s(v:0)` and `first_packet_s(a:0)`.
- Segments recorded before the change rotate out of the ring within its size (about half
  an hour for the yard).

## Alternatives considered

- **Cut by the picture's time and keep the sound**: the sound of that window is from
  minutes away; it would be wrong sound, not none.
- **Stamp packets on arrival** (`-use_wallclock_as_timestamps`): fixes the gap but brings
  back the arrival jitter the camera's own clock avoids (ADR-0015), for a microphone
  nobody asked for.
