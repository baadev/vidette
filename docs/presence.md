# A person standing still: the presence watch

🚧 Built and tested against stubs and two real clips
([ADR-0051](architecture/adr/0051-a-person-standing-still-is-watched-from-the-ring.md));
off by default, not yet switched on anywhere.

A camera that records on motion stops when a person stops. Someone who walks up to the
house and stands still across from the door is in one short clip, then in nothing, until
somebody else walks past. On a test deployment (15.12, 22:26) a man stopped by a fence
across from the front door for at least a minute and a half; the street camera recorded
his arrival and, by chance, him still standing when someone passed 85 s later, and nothing
between. Each clip alone was a passer-by.

The presence watch looks for exactly that, on cameras that keep a ring
([collect.md](collect.md#continuous-mode)): after a clip in which a person was seen,
`vidette serve` keeps looking at the place they were last seen until they leave. While they
stay, the collector keeps the video; a stay longer than a minute is judged.

## How it works

```mermaid
flowchart TD
    clip[A clip with a person<br/>the pre-filter saw one] --> before[The picture before the clip:<br/>what was already at that place]
    before --> look[Every 15 s: the ring's newest frame,<br/>a square around the place, the detector]
    look -->|a person at about the same place| keep[presence.json: the collector<br/>keeps the ring as 60 s clips]
    keep --> look
    look -->|3 looks in a row without them,<br/>or 20 min| done[The stay ends; the collector<br/>keeps the rest up to the last sighting]
    keep -.-> kept[A kept clip arrives]
    kept -->|stay ≥ 1 min, none judged<br/>in the last 5 min| judge[Judged like any clip,<br/>told how long they stood]
    kept -->|otherwise| evidence[Kept as evidence,<br/>never judged on its own]
```

- **What starts it.** A finished clip of a watched camera in which the pre-filter saw a
  person (a detector score from `understanding.triage.possible_person`, not only a shape
  that is always there). One watch per camera: a clip with a person while a stay
  goes on changes nothing.
- **A look** is the ring's newest frame (about 1.5 to 3 s old), turned upright, cut to a
  square around the place (three times the person's size), and the pre-filter's detector
  (YOLOX-S) on it. The square matters: at night under infrared the man of 15.12 scored
  0.11 to 0.22 on the whole picture and 0.65 to 0.86 on such a square.
- **"Still there"** is a person box at about the same place: the centre within one and a
  half box widths across and three quarters of a height up or down, a similar size, a
  score of at least `min_score`. A person anywhere else in the picture does not count, so
  passers-by never add up to a stay. Nothing about how anyone looks is used: two people
  in turn at one spot are one stay of "a person".
- **What was already there** (a post, a statue the detector half takes for a person) is
  looked for in the frame one second before the clip began and never taken for them.
- **The end:** three looks in a row without them (about 45 s), or no picture from the
  ring that often, or 20 minutes.
- **The video.** While the watch finds the person, serve writes `presence.json` next to its
  database; that camera's collector keeps what its motion gate did not cut, from the end
  of the clip that started the watch, as 60 s clips ("presence watch: a person standing
  still"). When they leave, it keeps the rest up to a look after the last sighting. The
  whole stay the bot sends ([other-cameras.md](other-cameras.md#the-whole-stay)) runs
  through those minutes.
- **The judgement.** A kept clip is judged when the stay has lasted `judge_after` (1 min),
  the person was there during it, and no clip of the stay was judged in the last
  `rejudge_every` (5 min): one call to the judge that takes people (the cloud judge
  first), frames spread over the clip (the first whole, the others enlarged on the
  person), and a line saying how long they stood and asking what they are doing there.
  Then every rule of an ordinary alert: only the household (`known_people: quiet`), the
  second look, the bot's collapse of repeated alerts, incident mode. The other kept clips
  are evidence and are never judged on their own. An alert says how long they stood:

```
🧍 Stood still at one place for about 2 min, since 22:26:31
```

## Turning it on

```yaml
presence:
  cameras:
    street:
      ring: /Volumes/VidetteRAM/street/ring   # vidette collect --ring-dir: <dir>/<camera>/ring
  every: 15s            # a look this often
  empty_looks: 3        # the stay ends after this many looks without them
  max_watch: 20m
  judge_after: 60s
  rejudge_every: 5m
  chunk: 60s            # the collector keeps the stay in clips this long
  min_score: 0.35
```

Only `cameras` is needed. A camera's `ring` defaults to its clip folder's `ring/` (a
collector without `--ring-dir`); both are read, the one written last wins. The camera
needs a continuous collector with a ring (`--continuous`) and `--serve-config` (it finds
`presence.json` the way it finds incident mode's file); a base station's camera sleeps
between wakes and its ring has holes, so the watch would end early. It also needs the
pre-filter's detector (`understanding.triage`). Changing it takes a restart of `vidette
serve`; the collectors need none (they read the file as it changes), but they must run a
version with the presence watch: an older collector never keeps the stay, and a stay is
judged only through the clips it keeps.

**The policy decides what alerts.** The judge is told the person stood still for N minutes
and asked what they are doing; whether that wakes anyone is the policy's. A policy that
says "standing on the street needs no alert" will call it a passer-by. A scenario for it,
for example under a level that wakes:

```yaml
loitering: {title: стоит у дома, description: "someone stands still for minutes near this house (the context line says how long), facing or watching it, at night especially; not someone waiting at a door, for a ride or a delivery, a neighbour or one of the household"}
```

## Costs

- **Compute:** a look is one frame decoded out of the ring (0.2 to 0.4 s with hardware
  decoding, 4K H.265) and one detection (about 0.1 s). A watch that finds nobody costs
  three looks; a 20-minute stay costs 80.
- **Model calls:** one per judged clip of a stay: one for a stay of a few minutes, four
  for the longest; the second look only when it alerts.
- **Storage:** the stay's minutes, kept whole: about 65 MB a minute on a 4K street camera,
  pruned like every clip.
- **Latency:** the first judged clip ends about a minute after the person stopped; it is
  in the folder a few seconds later and judged after the folder's settle time.

## Limits

- A figure smaller or darker than on 15.12, or half hidden, may go unseen for three looks
  and end the stay early; the motion clips stay as they were.
- A passer-by at the very place at the moment of a look keeps the stay going for a look.
- Someone who stood there before any clip saw them arrive is "already there" and is not
  watched.
- After a restart of serve the stays it watched are forgotten: their remaining kept clips
  are evidence, not judged.
- Only cameras with a ring: the watch reads nothing from a camera directly.
