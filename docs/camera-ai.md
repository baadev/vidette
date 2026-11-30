# The cameras' own detectors

Status: ✅ Reolink cameras (HTTP API). The evidence is kept on events; the rule that uses it
is opt-in per camera and off by default ([ADR-0024](architecture/adr/0024-camera-onboard-ai-as-evidence.md)).

Many PoE cameras detect people, vehicles and animals on board. Vidette can ask them while
it works and keep what they said next to its own look at the clip.

```yaml
understanding:
  camera_ai:
    cameras:
      front_door:                       # the camera name your clips or Frigate use
        kind: reolink
        host: 192.0.2.20                # the camera's LAN address
        credentials_file: ~/.config/vidette/front-door.env   # chmod 600
        # username_key: REOLINK_USER    # the keys in that file
        # password_key: REOLINK_PASS
        onboard_ai: false               # true: it may change what is judged (below)
    # poll_every: 1s                    # each camera is asked this often
    # keep: 15m                         # answers kept for clips that arrive late
    # pad: 3s                           # answers this long around a clip count for it
    # animal_max_person: 0.35           # see the rule
```

The credentials file is `KEY=VALUE` lines; use a camera account with the least rights the
API allows. The camera's own certificate is not verified (`verify_tls: true` when it has
a proper one).

## What is kept

Every clip of a listed camera gets `intent.camera_ai`:

```json
{"people": false, "vehicle": false, "dog_cat": true, "seconds": {"dog_cat": 6.0},
 "polls": 21, "cover": 0.95, "covered": true, "source": "reolink"}
```

`covered` is false when fewer than 60 % of the expected answers arrived (the camera was
busy or unreachable); such evidence is never used.

## The rule (`onboard_ai: true`)

- the camera saw a person → the clip is judged first, even when the pre-filter's detector
  found nobody (`camera_person`);
- the camera saw an animal and nobody, and the pre-filter's best person score stays below
  `animal_max_person` → the clip is not judged (`camera_animal`): no alert comes from it;
- anything else → nothing changes. Incident mode still skips nothing.

Measure before turning it on: `vidette eval alerts --set
understanding.camera_ai.cameras.front_door.onboard_ai=true` replays the rated alerts with
the evidence the service kept on them ([eval.md](eval.md#replaying-the-alerts-the-household-rated)).
It can only show an effect on alerts from cameras that were already listed when the
alert happened.

## Budgets

- compute: one HTTPS request per camera per `poll_every` (about 90 ms on a test camera,
  no decoding); a skipped animal-only clip saves a model call;
- storage: a few hundred bytes per event;
- latency: none added; the evidence is read from memory when the clip arrives.

## The alarm

A camera listed here can also be in `alarm.cameras`: its siren and spotlight are switched
from the bot ([telegram.md](telegram.md#the-alarm), ADR-0047), with the same address and
credentials file. The account in that file needs the right to switch them.

## Setting up a new Reolink camera

```bash
vidette camera setup-reolink --ip 192.0.2.20 --name front_door --dry-run   # read only
vidette camera setup-reolink --ip 192.0.2.20 --name front_door \
  --focus-region 0.6,0.05,0.2,0.5 --rotate 270
```

It logs in with `--credentials-file` (default `~/.config/vidette/reolink.env`), prints the
model, firmware and both streams, turns on RTSP and ONVIF when they are off (new firmware
ships them off), and with `--focus-region` (x, y, width, height as fractions of the frame
as the camera sends it) sweeps the focus around where autofocus settled
(`--focus-step`, `--focus-spread`; `--zoom` first if you want one), keeps the sharpest
position by ffmpeg's `blurdetect` on one frame each, and switches autofocus off. The frames
stay on this machine and are deleted. It then writes `rtsp-url-<name>` and
`rtsp-url-<name>-sub` (`chmod 600`, `--force` to replace) and prints the collector
command, with the motion gate on the sub-stream and `--max-size` sized to what the disk
has free above the 10 GB floor (at most 15 GB), and the `camera_ai` snippet for
serve.yaml. `--dry-run` changes nothing on the camera and writes nothing.
