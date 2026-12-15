# The other cameras at the moment of an event

An event is one clip of one camera. A person walking along a street is usually on two or
three cameras within a minute, and each camera cuts its own clips. For any event, Vidette
finds what every clip-folder camera recorded around its moment, says which clips show the
same person (only when a face says so), and puts them side by side in one video. Design:
[ADR-0017](architecture/adr/0017-subject-frames-other-cameras-and-questions.md).

Status: 🚧 built and tested; run on real clips of a test deployment (a minute of three
cameras stitched in 2.3 s, 1.1 MB). Clip-folder cameras only: events from Frigate have no
neighbours yet.

## Where to find it

| Where | What |
|---|---|
| Web app, an event card | under the clip: every other camera's clips around the moment, «same person (face)» where a face matched, and «All cameras at once» |
| Telegram, under an alert | **📹 Other cameras**: the mosaic as a reply to the alert, with what each camera recorded |
| Telegram, a question | "send the other cameras" as a reply to an alert ([assistant.md](assistant.md)) |
| API | `GET /api/v1/events/{id}/linked` (the clips), `GET /api/v1/events/{id}/linked.mp4` (the mosaic) |

## Which clips count

The moment is when the judge first saw a person in the event's clip (else the clip's
start); the window is `before` (15 s) before it to `after` (45 s) after it. Every clip of
every configured clip folder that overlaps the window counts, the event's own camera
included (a person walking past often makes two clips on one camera). Found on demand from
the folders, never stored, so a clip that arrived after the alert is found too.

```yaml
cross_camera:
  before: 15s
  after: 45s
  lag_up_to:              # cameras whose video can reach the collector late
    porch: 2m
  max_video_mb: 19        # a longer mosaic is encoded smaller, then cut into parts
```

### Clocks

A clip's time is its collector's stamp on the camera's clock
([ADR-0015](architecture/adr/0015-truthful-timing-and-early-verdicts.md)). Compared with
the cameras' own on-screen clocks (12 clips per camera, read by hand):

| Camera | Its clips start after the moment on its screen by |
|---|---|
| a camera that streams all the time | 0.2 to 4.5 s |
| a battery camera that wakes through a base station | 0 to 100 s, different on every wake (median about 13 s) |

So cameras that stream all the time line up within a few seconds; a battery camera does not. List such a
camera under `lag_up_to`: its clips are searched that much later, and everything about it
says the time is approximate ("about 09:41:16–09:43:03"). Reading the on-screen clock to
place it exactly is 📐 designed, not built.

### The same person

Only by face: a clip shows "the same person by face" when an anonymous identity
([people.md](people.md#strangers-who-come-back)) or an enrolled person is in both the
event's and that clip's face reports. A clip whose event saw a person without a comparable
face says "a person in view, no face to compare"; one that was never judged says nothing about
people. Clothes, height or colour are never used here: that would be profiling. (An
alert's own [incident links](incidents.md) may use the colours of clothes when a
deployment turns `incident.look` on, only to say "probably the same person".)

## The video

One mosaic in real time: one tile per camera (up to four), each showing that camera's
clips at the moment they were recorded, dark grey where it recorded nothing. Landscape
cameras are stacked in a column; a camera mounted on its side stands next to them at full
height. Nothing is drawn on top: each camera's own on-screen clock is in its tile, and the
message under the video says which tile is which:

```
📹 All cameras, 09:40:59–09:41:59
Left top: Porch; left bottom: Garden; right: Path
• Path: 09:41:13–09:41:21, this event
• Porch: about 09:41:16–09:43:03
• Garden: 09:41:34–09:41:42, a person in view, no face to compare
Porch: approximate time, this camera delivers its recording late and its picture may lag behind the others
```

When no other camera recorded anything, the bot says so instead ("the other cameras recorded
nothing … the camera slept or nothing moved"): battery cameras record only while awake.

The video has one camera's sound
([ADR-0046](architecture/adr/0046-sound-and-the-whole-stay.md)): the event's camera when it
recorded any, else the first camera that did, silence where it recorded nothing. Clips
recorded before the collector kept sound have none, nor do a battery camera's that sent
its sound before its picture ([ADR-0049](architecture/adr/0049-sound-before-the-picture.md)).

### The whole stay

Asked for "the full video", "from start to end", "the whole time" (in Russian «полное
видео», «от начала до конца», «целиком», «всё время») in a reply to an alert, the bot sends
one continuous video of the whole time a person was in view of that camera, not a window
around the moment. The stay is the camera's events with a person in them (the judge
counted one or saw one in a frame), chained while each starts within 60 s of the latest
end: a person who stands still stops the motion detector, and the next movement starts a
new event. It runs from 5 s before the first to 30 s after the last, at most 20 minutes
around the alert. Other cameras join only where the same face was seen.

Only what was recorded is in it, back to back. One camera alone is sent at 1080 pixels
(1920×1080, or 608×1080 for a camera on its side), its pieces joined with a hard cut and
nothing between them; the camera's own on-screen clock tells the time across a cut.
Several cameras are a mosaic one and a half times the usual size: a camera with nothing
while another records is dark, and stretches no camera recorded are cut out. 15 frames a
second, the alert camera's sound. Over 49 MB it comes in consecutive parts, each under
Telegram's limit, each captioned with the clock time it shows («Часть 1/3, 09:12–09:14»).
One message says which cameras, the span, what was skipped when longer than 2 s, and when
there is no sound:

```
📹 Front door, 09:12–09:19: the whole time a person was in view, with no break longer than a minute
skipped 09:12:01–09:12:06, 09:12:21–09:12:24, 09:12:58–09:13:17: no clip (the camera records on motion; someone standing still does not start it)
```

Nothing here says the chain is one person; with the same face on two cameras the message
lists both cameras.

### Each camera as it recorded

The mosaic is small on purpose (640-pixel tiles, 15 frames a second). Asked [in plain
words](assistant.md) for a video "in high quality", "the original", or from named cameras,
the bot sends each camera's own recording instead: one video per clip in the window, the
event's camera first, at most six, at most 180 s of a camera. Each is cut from the key
frame at or before the window's start with a stream copy (the camera's own codec and
resolution; H.265 tagged `hvc1` so Apple devices play it inline). A cut over 49 MB (the
most Telegram takes from a bot; a 4K H.265 minute is about 70 MB) is encoded again: H.264
at most 2560 pixels on the long side, at the bitrate that fits, and its caption says so.
Named cameras mean only those cameras: the event's own clip is left out unless its camera
is named.

The window can be asked for too, in seconds before and after the moment (at most 300
each): "30 seconds before and after", "10 seconds more" (counted from the default window,
which the model is told).

## Budgets

| | |
|---|---|
| Compute | finding the clips: a directory listing and a few sidecars (0.06 s for three folders of about a thousand clips); the mosaic: one ffmpeg run, about 2 to 3 s for a minute of three cameras on an Apple-silicon Mac; a whole stay: 57 s for seven minutes of one 4K H.265 camera (measured); a camera's own recording: a stream copy (0.1 s for a 4K H.265 minute, 50 MB), and only a cut over 49 MB is encoded again (11 s for that minute, to 43 MB at 2560×1440, on an Apple-silicon Mac; measured 21.11 on one clip) |
| Storage | a mosaic is about 1 MB a minute, under `media_dir/linked/`, removed a day later; a camera's own recording, when asked for, is up to 49 MB a video in the same folder, removed a day later too |
| Network | the mosaic is uploaded to Telegram only when someone asks for it; each camera's own recording, up to 49 MB a video, likewise |
| Latency | seconds after the tap |
