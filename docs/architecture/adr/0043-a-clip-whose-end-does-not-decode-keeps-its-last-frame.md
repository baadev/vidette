# ADR-0043: A clip whose end does not decode keeps its last frame

- **Status:** accepted, amends 0015 (frames from a clip)
- **Date:** 2026-11-25

## Context

From 24.11 a test deployment's collectors logged "key frames for … incomplete: cannot
extract a frame at 8.2 s … Nothing was written into output file" for about 2 to 3 % of
clips. The clip kept 3 key frames instead of 4, and the judge's frames from the clip
failed as a whole and fell back to those 3: `vidette serve` logged the failure 3 to 35
times a day before, 84 times on 24.11 and 131 on 25.11 by 16:47.

What such a clip holds (9.4 s, H.265 3840×2160 at 25 fps, a key frame every 2 s): the
key frame at 8.00 s is whole (parameter sets and both slices, 707 kB like the others; an
IDR, not a CRA). The packet after it holds the first slice of picture 1 and the second
slice of picture 5: pictures 2 to 4 never arrived. Every later picture references one that
is missing ("Could not find ref with POC …"), so nothing after 8.11 s decodes. The ring
segments clips are cut from have the same holes before any cut (8 of 20 GOPs in a minute
of one camera, 7 of 31 of another), so it is the stream, not the cut, the remux or the
archive reading the files.

Why only the end of a clip: a frame at an instant is the first one at or after it that
decodes (an accurate seek). A broken GOP in the middle is made up for by the next key
frame, a picture up to one GOP later; after the clip's last key frame there is none, and
ffmpeg writes nothing. The collector's last instant is at 7/8 of the clip, inside its
last GOP. An older, rarer case fails the same way: a clip shorter than eight frame
intervals (wake clips of 0.33 to 0.47 s at 15 fps) puts that instant after its last frame.

Why from 24.11: neither Vidette, ffmpeg nor the cameras' streams changed (GOP, frame rate
and size are as before). The machine receiving the cameras lost its Wi-Fi at 12:28 on 24.11
and came back on 2.4 GHz, 20 MHz wide, instead of 5 GHz, 80 MHz wide. Two 4K cameras at 6
to 9 Mbit/s, whose key frames arrive as 0.6 to 0.8 MB bursts every 2 s, and the archive's
uploads at 3 MB/s share that link, and frames go missing right after key frames. Decoded
in full, 29 % of one camera's clips and 45 % of the other's since then have a GOP that
does not decode (5 % and 9 % of their frames), against 1.6 % and 0 % in the days on
5 GHz (63 and 44 clips); during archive runs the warning came 3.6 to 5.6 times as often
as outside them. A busy link will lose frames again; a clip should not lose its last
picture for it.

## Decision

- A frame at an instant is still the first one at or after it that decodes. When none
  does up to the end of the clip, it is the last one before the instant that does
  (`vidette.ffmpeg.extract_frame_at`): found by decoding on the CPU from the key frame
  before the instant (from the start of the clip when not even that one decodes), then
  extracted like any other, and marked as earlier with its own time. That time is what
  the sidecar's `frame_times_s` and the judge's frame times say.
- Instants that land on the same earlier frame keep it once.
- A command that fails with the hardware decoder and again on the CPU is the file's
  fault: it no longer counts towards turning the hardware decoder off for the process.
- Clips are cut as before.

## Consequences

- A clip keeps its 4 to 8 key frames. The last one is the last moment its video shows, at
  most one GOP before the instant asked for. On 9 real clips that had lost one, each got
  it back (8.23 s asked, 8.11 s given; 12.08 s, 12.00 s; …); a clip of which only its
  first key frame decodes gets that one frame instead of none.
- Compute: nothing more for a clip whose end decodes. For one that does not, about one
  GOP decoded on the CPU and one more seek: the whole key-frame extraction of such a 4K
  H.265 clip took 0.5 to 1.5 s on an M-series Mac. Latency of the judge's frames grows by
  the same for those clips; storage is unchanged.
- Unchanged: an instant inside a broken GOP in the middle of a clip still gets the next
  key frame, labelled with the instant's time (off by up to one GOP). Knowing every
  frame's time would take a full decode of every clip. Tripwire: a judge's or reviewer's
  mistake traced to such a label.
- The holes themselves are not Vidette's to fix: on a link that loses frames, a third of
  the 4K clips have some. The stream health block does not count them (they are shorter
  than its 0.5 s pause).

## Alternatives considered

- **Cut clips at key frames so the end is whole.** The end is not cut short; it lost
  frames on the way. Cutting before the last key frame drops up to 2 s, often the moment
  someone leaves.
- **Catch the error and keep the frames that worked.** What happened: one frame fewer,
  and the judge's frames from the clip failed as a whole.
- **Decode every clip and pick frames only from those that decode.** Right times
  everywhere, at two to four times the decoding for every clip, healthy or not.
- **Find the holes from packet timestamps.** A gap is also a camera's pause, which
  decodes fine.
