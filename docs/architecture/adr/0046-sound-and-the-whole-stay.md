# ADR-0046: Clips keep the camera's sound, and the bot sends a person's whole stay as one video

- **Status:** accepted, amends 0017 (the video the bot sends) and 0035 (what the ring holds)
- **Date:** 2026-11-30

## Context

A person stood at a window for several minutes. Asked in the bot
for the full video of him, from start to end, the assistant sent the alert camera's own
recordings over a window of three minutes, one video per clip: six pieces, the last
ending three and a half minutes before he left. None of them had sound.

Two causes:

- **The window.** A video in the bot was always a fixed window around the alert's moment
  (`cross_camera.before`/`.after`, at most 300 s each way when asked for more), whatever
  the person did. A person who stands still stops the motion detector; the next movement
  starts a new event, so one stay is a chain of events with short breaks, and nothing
  followed the chain.
- **The sound.** All cameras of the test deployment send AAC (16 kHz, mono) over RTSP,
  but the collector asked the camera for video only (`-allowed_media_types video`) and
  mapped the picture alone into the ring and every clip; the excerpts and the mosaic
  dropped sound again (`-an`). Nothing recorded could have had sound.

## Decision

1. **The collector records the camera's sound when it sends any.** The RTSP session asks
   for video and audio; the ring, the cut clips, the early window and the MP4 copy the
   first sound stream as it came (`-map 0:a:0?`: a camera without sound records as
   before). The motion branch and the detection stream still decode the picture only;
   stream health counts video packets as before. A sound MP4 cannot hold (G.711 from
   some cameras) is dropped on a second try of the remux rather than losing the clip.
   Review excerpts keep the sound (AAC, 48 kbit/s), alert excerpts and each camera's own
   recording keep it as recorded.
2. **The mosaic carries one camera's sound:** the alert's camera when it recorded any,
   else the first that did, silence where that camera recorded nothing or recorded
   without sound. Sound of several cameras mixed would be noise.
3. **"The whole video" is the whole stay.** `send_clips` takes `whole`; the bot's quick
   answer catches «полное видео», «от начала до конца», «целиком», «всё время» and their
   English equivalents for an alert being replied to. The stay is the alert camera's
   events with a person (the judge counted one, or saw one in a frame), chained while each
   starts within 60 s of the latest end so far, from 5 s before the first to 30 s after
   the last (someone standing still), at most 20 minutes around the alert. Other cameras
   join only with the same face (ADR-0014, ADR-0016); a person at the same time is not
   the same person. Nothing says the chain is one person: the message says "the whole
   time a person was in view, with no break longer than a minute".
4. **One video of what was recorded, back to back:** one camera alone at 1080 pixels
   (1920×1080, 608×1080 on its side), its recorded pieces joined with a hard cut and no
   filler between them: the camera's own on-screen clock tells the time across a cut, and
   each piece's sound goes into the join with its picture, so they stay together. Several
   cameras are a mosaic at 1.5 times its size, in which a camera with nothing while
   another records is dark (the video never stalls), and stretches no camera recorded are
   cut out. 15 frames a second, H.264 CRF 27, a key frame every 6 s (every 2 s made the
   same seven minutes 143 MB instead of 108 MB), the alert camera's sound. Over 49 MB
   (Telegram's limit for a bot) it is cut into consecutive parts of equal length, each
   under the limit, never encoded again smaller; each part's caption says «часть 1/3,
   09:12–09:14», the clock time it shows. One message says which cameras, the span, what
   was skipped when longer than 2 s («пропущено 09:12:58–09:13:17, камера ничего не
   записала»), and "no sound" when there is none. (The first version, the same day, filled
   the stretches with dark frames and silence; the owner did not want a video that
   alternates between picture and grey.)

## Consequences

- Storage: sound adds about 16 to 32 kbit/s to a camera, under 0.3 MB a minute against
  about 30 MB a minute of 4K H.265: below 1 %. The ring and the clips' caps are unchanged.
- Compute: the collector copies the sound, it does not decode it. A whole stay is encoded
  on request: seven minutes of one 4K H.265 camera took 57 s on an Apple-silicon Mac
  (software decoding, about four cores), 108 MB, sent as three parts; a stay is at most
  20 minutes, so at most about three minutes of encoding. It is made once per request
  and removed a day later with the other made videos.
- Privacy: a recording now holds what the camera's microphone heard: voices on the street
  and in the yard. Where that is not wanted, the camera's microphone is switched off in
  the camera; the collector records what the camera sends.
- Clips recorded before this change have no sound; a whole stay over them says "no sound".
- Tripwire: if busy hours chain unrelated passers-by into one long stay (a street camera
  in the day), the chain needs a tighter gap or the same face before it grows.

## Alternatives considered

- **Mix every camera's sound into the mosaic** — overlapping street noise from three
  microphones is louder and says less than one camera's.
- **Re-encode the sound to AAC in the collector** — it would make every MP4 hold it, at a
  decode and encode per camera all the time; copying and dropping an unsupported codec at
  the remux costs nothing for the common AAC.
- **Send each camera's clips over the whole stay one by one** — the answer that prompted
  this: pieces with gaps nobody can line up.
- **Link the stay across cameras by clothes** — ADR-0022 allows colours only to say
  "probably the same person" next to an alert, never to decide what is recorded or sent.
