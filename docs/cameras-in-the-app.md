# Cameras in the web app

> 🚧 Merged into `v0.2` on 2026-11-20 (it was built on the `product-polish` line). Tested
> against a fake RTSP camera and run end to end on a synthetic one (find, test, save,
> record, events, health); not yet run on a real camera, and not available in the Docker
> image, which ships without ffmpeg.

| Cameras and their health | Adding a camera | First-run checklist |
|---|---|---|
| <img src="assets/screens/cameras.png" width="270" alt="The Cameras page: each camera with its status, last clip and any problem in plain language"> | <img src="assets/screens/add-camera.png" width="270" alt="Adding a camera: cameras found on the network, login, a test snapshot and a name"> | <img src="assets/screens/setup.png" width="270" alt="The setup checklist shown on first run"> |

<sub>Taken from a staged setup with synthetic cameras.</sub>

A camera that has no recorder of its own (no Frigate in front of it) can be added from the
**Cameras** page instead of a terminal: Vidette finds it on the home network, checks the
login with a live picture, and from then on records its motion clips and keeps the recorder
running. No service file per camera, no address file to write by hand.

Under the hood nothing new records video: each camera gets one
[`vidette collect`](collect.md) process, started and looked after by the server, and its
folder is read like any other [clip folder](clip-folders.md)
([ADR-0025](architecture/adr/0025-cameras-managed-from-the-web-app.md)).

## Adding a camera

1. **Where is it?** "Find cameras on my network" lists what looks like a camera, or you
   type the address yourself.
2. **Log in.** The camera's login and password, as set in its own app. "Check the camera"
   opens the stream once: on success you see a picture and its size and frame rate; on
   failure, one sentence and what to do (wrong password, RTSP switched off, wrong address).
3. **Name it.** Turn the picture if the camera is mounted sideways, tick "battery camera"
   for one that sleeps between events, save. Recording starts at once.

The stream address is found for you: the maker's usual address first (Reolink, Hikvision,
Dahua and Amcrest, TP-Link Tapo), then the common ones. A camera with an unusual address
takes a full `rtsp://` URL under "More settings".

### What "find cameras" does, and does not

- It runs only when someone presses the button.
- It looks only inside this machine's own private network (at most 254 addresses) and only
  at four ports per address: RTSP (554, 8554), and two vendor ports (8000, 9000) that tell
  "a camera is here, but its RTSP is off". No login is tried, no stream is opened.
- It asks one ONVIF question by multicast, to which ONVIF cameras answer with their name.
- A maker's name is a hint from the device's network card address, from a short table
  built into Vidette. No lookup service is asked. Nothing leaves the network.

**Addresses that must never be touched** (a work computer, a NAS) go on a list. Vidette does
not connect to them when searching, refuses to test or add them, and, when one of them
lives on this network, does not send the multicast question either (a multicast packet
cannot leave anyone out). The list is the sum of:

```yaml
managed_cameras:
  discovery:
    exclude: [192.0.2.50, 192.0.2.64/28]
```

the `VIDETTE_DISCOVERY_EXCLUDE` environment variable (comma-separated), and the file
`~/.config/vidette/discovery-exclude` (one address or network per line). `enabled: false`
under `discovery:` removes the search button altogether.

## Where things are kept

| What | Where |
|---|---|
| The list of cameras (name, address, settings) | the `managed_cameras` table of the database |
| A camera's RTSP URL, with its login and password | one file, `<cameras dir>/.secrets/<id>.rtsp-url`, mode 0600 |
| Its clips, key frames and lookback ring | `<cameras dir>/<id>/` |
| Its recorder's log | `<cameras dir>/logs/<id>.log` (cut back past 4 MB) |

The cameras dir is `managed_cameras.dir`, by default `<storage.media_dir>/cameras`. It must
be outside any git repository (the recorder refuses otherwise, and the page says so).

The login and password are sent to the server once, written to that one file and never
returned by any API answer, shown in the app or written to a log. What cannot be hidden:
ffmpeg receives the URL as an argument, so another user account on the same machine could
read it with `ps` while a recording runs ([collect.md](collect.md)).

Removing a camera stops its recorder and deletes its address file. Its clips stay on disk:
events and labels point at them.

## Limits per camera

```yaml
managed_cameras:
  dir: ~/vidette-data/cameras   # default: <storage.media_dir>/cameras
  max_size: 15GB                # clips per camera; the oldest nothing needs make room
  min_free: 10GB                # recording stops below this much free disk
  ring_size: 1GB                # the last minutes kept, to cut clips with pre-roll
  early: 8s                     # judge the first seconds while the clip is still recorded
```

When the server was started from a config file, recorders run with `--prune-oldest`: past
95 % of `max_size` the oldest clips go, never labelled ones, ones that alerted or were
marked, or ones younger than a day ([collect.md](collect.md#pruning-the-oldest-clips---prune-oldest)).

## The recorder is looked after

- It starts with the server and stops cleanly with it (the clip in progress is finished).
- When it dies it is started again after 2 s, then 4, 8, up to a minute, so a camera with a
  changed password is not hammered. A run of a minute or more resets the pause.
- The first death and the third in a row are system events (`camera.recorder_stopped`),
  so a notification rule on `system.camera.*` can tell you.
- A recorder left behind by a killed server is stopped on the next start: it would hold
  the camera and the folder's lock.

## Camera health

The Cameras page shows every camera the server knows: added in the app, a `clip_folders`
entry from the config, or a camera listed under `frigate.cameras`. For each: a state, the
newest picture, the last clip, clips in 24 h, picture size and frame rate, disk use, how
long the model takes per clip, and problems in plain words with one thing to do.

| State | Means |
|---|---|
| Working | the recorder runs and the camera answers; or, for a folder, a clip in the last day |
| Starting | the recorder started less than a minute ago |
| Asleep | a battery camera that does not answer right now, which is normal |
| Paused | recording switched off on the page |
| Quiet for a long time | a folder with clips, none in the last day |
| Not working | the recorder does not start, the camera does not answer, or the folder is gone |

| Problem | Raised when |
|---|---|
| Login refused | the recorder's log says the camera rejected the login or password |
| Camera does not answer | its RTSP port is closed (checked at most every 30 s) |
| Recording does not start | three quick recorder deaths in a row |
| Recorded by another program | another collector holds the folder's lock |
| Disk almost full | recording stopped at `min_free`; a banner warns from 1.2 × `min_free` |
| No clips for N h | the last clip is older than a day |
| Few frames | under 8 frames a second in the newest clip |
| Video with pauses | half of the last clips arrived with stalls ([streamhealth](collect.md)) |
| Model is slow | the median of the last verdicts is 90 s or more (needs 5 verdicts) |

The server sends states and problem codes with numbers; the sentences are the web app's
(`web/src/i18n.ts`), in English and Russian.

## The setup checklist

`GET /api/v1/setup` says, in facts, what an install still needs: a camera, a model that
looks at the clips, alert rules, someone to tell, and optionally the people of the house.
The web app shows it on the Events page until it is complete (it can be hidden) and on the
System page. Steps the app can do link to their page. Two steps still live in the config
file, and the checklist says so instead of pretending: alert rules (`policies:`) and
Telegram recipients (`notifications.telegram`).

## Not done

- Changing a saved camera's password (remove the camera and add it again).
- Motion masks and sensitivity from the page (the recorder's defaults are used).
- The Docker image: it has no ffmpeg since v0.2, so the recorder cannot run there.
- ONVIF beyond discovery: no profile query, so the stream address is tried, not asked for.
- A real camera run. The first one is the maintainer's to do.
