# Configuration reference

One YAML file: `/config/vidette.yaml`. The schema is executable
(`server/vidette/core/config.py`, pydantic) and this page mirrors it. A test keeps the
[annotated example](../deploy/config.example.yaml) valid against the schema, so example, code
and docs cannot drift apart silently.

This page describes the v0.2 line (intent layer over Frigate,
[ADR-0009](architecture/adr/0009-intent-layer-over-frigate.md)). The v0.1 NVR schema
(`cameras:`, retention, detector, zones) lives at tag `nvr-core`; a v0.1 config fails
validation on v0.2 with a message that says so.

**Validation is always available:**

```bash
vidette validate /config/vidette.yaml          # CLI (inside the container or `uv run`)
POST /api/v1/config/validate                   # API
```

Output separates **errors** (the config cannot load) from **warnings**, including one for
every configured feature that does not work yet. The config never silently lies about what
will happen.

## Conventions

- Keys are `snake_case`. Unknown keys are errors, not silent no-ops.
- Secrets are env references: `${VAR}` (strict: unset variables are an error listing every
  missing name). Never put literal secrets in the file.
- Camera names are Frigate's camera keys (`back_yard`), not their `friendly_name`.

## `server`

```yaml
server:
  host: 0.0.0.0
  port: 8642
  base_url: null          # public URL used in notification links, e.g. https://vidette.example.com
  auth:
    mode: builtin         # builtin | none  (none = kiosk LANs only; loud permanent warning)
```

No credentials live here: the first run forces admin creation
([security model](architecture/security-model.md)).

## `storage`

```yaml
storage:
  media_dir: /media/vidette   # snapshots and clips cached from Frigate for Vidette's events
  database: /config/vidette.db
```

Vidette records nothing. `media_dir` holds one snapshot per event and clips fetched on
request. Nothing prunes it yet; snapshots add tens of kilobytes per event, clips more.

## `frigate`

```yaml
frigate:
  url: http://frigate:5000        # Frigate's internal API port (required)
  mqtt:                           # the broker Frigate publishes to (required)
    host: mqtt
    port: 1883
    username: null
    password: null                # ${FRIGATE_MQTT_PASSWORD}
    topic_prefix: frigate         # Frigate's mqtt.topic_prefix
  cameras: all                    # or a list of Frigate camera keys
  severities: [alert, detection]  # which review severities become incidents
  tracked_objects: true           # also read <prefix>/events
```

Without this section (and without `clip_folders`) Vidette starts, warns, and receives
nothing. Supported Frigate versions, what to enable in Frigate and network layouts:
[frigate.md](frigate.md).

## `clip_folders`

```yaml
clip_folders:                     # incidents from folders of finished clips (ADR-0010)
  - path: /clips/front-door       # required; read-only is enough
    camera: camera                # event camera when a clip has no vidette-collect sidecar
    poll_every: 10s               # scan interval, at least 1s
    settle: 5s                    # a file must be unchanged this long before it is read
    backfill: false               # true: clips present on the first start count too
```

For cameras Frigate cannot use, such as a battery camera collected with `vidette collect`.
Each clip is one incident; details and limits: [clip-folders.md](clip-folders.md).

## `managed_cameras`

```yaml
managed_cameras:                  # cameras added from the web app (cameras-in-the-app.md)
  dir: null                       # default <storage.media_dir>/cameras; outside any git repo
  max_size: 15GB                  # clips per camera; the oldest nothing needs make room
  min_free: 10GB                  # recording stops below this much free disk
  ring_size: 1GB                  # per camera: the last minutes, to cut clips with pre-roll
  ring_dir: null                  # the rings on a RAM disk: <ring_dir>/<camera>/ (ADR-0035)
  early: 8s                       # judge a clip's first seconds while it is recorded; 0s: off
  discovery:
    enabled: true                 # the "Find cameras on my network" button
    exclude: []                   # addresses or networks never to touch
```

The cameras themselves are not listed here: they are added on the Cameras page and kept in
the database. `VIDETTE_DISCOVERY_EXCLUDE` and `~/.config/vidette/discovery-exclude` add to
`exclude`. Details: [cameras-in-the-app.md](cameras-in-the-app.md).

## `understanding`

```yaml
understanding:
  vlm:                            # the VLM judge: docs/vlm.md
    backend: none                 # none | local | cloud; the System page can switch it
    frames_per_call: 4            # 1 to 8
    language: null                # e.g. German; default: the Telegram bot's language
    local:                        # an OpenAI-compatible server you run (Ollama default)
      base_url: http://localhost:11434/v1
      model: qwen2.5vl:7b
      api_key: null
      timeout_s: 120
      max_calls_per_day: 2000     # hard budget: the judge abstains past it
      max_calls_per_minute: 20
      max_output_tokens: 400
      max_image_side: 768         # frames are shrunk to this before sending
      prices: {}                  # usd_per_mtok_in/out, usd_per_image, usd_per_call
    cloud:                        # optional; choosing it sends camera frames to the vendor
      preset: openai              # openai | gemini | openrouter | anthropic | custom (+ base_url)
      base_url: null              # default from the preset
      model: null                 # default from the preset (anthropic: claude-haiku-5-5)
      api_key: ${OPENAI_API_KEY}  # always a ${VAR}; required except for anthropic
      api_key_file: null          # anthropic only: a file with the key (chmod 600)
      timeout_s: 45               # anthropic: 30 (per attempt; the SDK retries)
      max_retries: 2              # anthropic only: retries of a timeout, a 429 or a 5xx
      max_calls_per_day: 200
      max_calls_per_minute: 10
      max_usd_per_day: null       # a cap on the day's estimated spend (needs prices)
      on_budget: stop             # stop: past the cap, the local model until midnight;
                                  # ask: the bot asks once a day, stop at 3x (ADR-0028)
      max_output_tokens: 400      # anthropic: 2048 (its thinking counts in it)
      max_image_side: 768
      effort: null                # anthropic only: low (its default) | medium | high | …
      prices: {}                  # set them, or cost reports say "unknown"; anthropic
                                  # also usd_per_mtok_cache_read / _cache_write
      share_identities: false     # opt-in: the judge hears the enrolled people's names and
      reference_faces: 2          # sees this many (0-2) of their face crops each, 6 in all
  judge:                          # who judges which clip: docs/cloud-judge.md, ADR-0027
    mode: local                   # local | cloud: clips with a person go to vlm.cloud |
                                  # compare: both judge them (the local model in its own time)
    decides: either               # when both judged and disagree: either (an alert from
                                  # either goes out, both opinions shown) | cloud | local
    candidates: [person, possible_person, light_motion, camera_person]  # pre-filter reasons
  deep:                           # deep analysis: docs/deep.md, ADR-0019
    enabled: false
    backend: local                # local | cloud: one of the endpoints above
    window: "01:00-07:00"         # local time, may wrap midnight; back to back inside it
    outside_window: trickle       # trickle: free moments and turns | off
    trickle_every: 30m            # outside the window: a turn after this long without a clip
    max_clips_per_day: null       # a safety valve; null: no cap
    lookback: 36h                 # events this recent are queued
    frames: 8                     # per clip
    frames_per_call: null         # default: all of them in one look (at most 8)
    max_output_tokens: 600
    language: null                # default: vlm.language
    include_unjudged: true        # also clips the live judge never reached (last)
    min_confidence: 0.6           # below it a verdict counts as uncertain
    slots: check                  # check | ignore: send only when the server has an idle slot
    min_idle_slots: 1
    max_attempts: 3
    label_disputes: true          # disputed and uncertain clips become review drafts
  triage:                         # the pre-filter before the live judge: docs/prefilter.md
    enabled: false
    detector: yolox               # yolox | none: order by motion only, skip nothing
    models_dir: null              # default: people.models_dir, else ~/.cache/vidette/models
    frames: 8                     # where the picture changed, per clip (2 to 16)
    key_frames: true              # also the collector's key frames
    threads: 2                    # CPU threads for the detector
    skip: true                    # false: only the order (now / later)
    vehicles: now                 # now | later: a vehicle that moves, nobody seen
    later_max_age: 10m            # a later clip waits this long for an idle slot
    usual_movement: true          # learn where things always move on each camera
    person: 0.35                  # detector scores: a person,
    possible_person: 0.2          # an unclear one (still judged now),
    vehicle: 0.45                 # a vehicle,
    animal: 0.35                  # an animal
  windows:                        # long clips judged around the person: docs/incidents.md
    enabled: true                 # needs the pre-filter's detector
    long_clip: 30s                # longer clips with a person are judged in windows
    window: 20s                   # one window covers at most this much of their presence
    max_windows: 3                # windows around the person (1 to 6); the usual frames too
    track_every: 1s               # the detector looks at a frame this often
  household:                      # what the household owns: below, ADR-0032
    vehicles: []                  # its own vehicles, at most 6
  preferences:                    # what the household finds useful: below, ADR-0033
    enabled: false
```

The v0.1 keys `provider` and `send` are rejected with a pointer here. `vidette validate`
warns when a cloud section exists (frames would go to that vendor when it is selected)
and when its prices are missing; for the anthropic preset also when its SDK is not
installed (`vidette[anthropic]`) or its key file is missing or readable by others. None of
these stops the service: with `judge.mode: cloud` or `compare` the local model judges what
the cloud cannot; with `backend: cloud` the judge abstains, as for any failed call.
`judge.mode: cloud` and `compare` need a `cloud:` section and, to tell candidates, `triage`.
With the anthropic preset, `assistant.backend: cloud` asks Claude with native tool use
([ADR-0044](architecture/adr/0044-claude-answers-the-chat.md)). The ADR-0026 keys `cloud_for`
and `escalate` are rejected with their replacement (`cloud_for: candidates` → `mode:
cloud`, `escalate: true` → `decides: cloud`).
`cloud.share_identities` (off by default, ADR-0029) is the one way names and faces reach a
cloud judge: [what leaves the house](cloud-judge.md#what-leaves-the-house).

### Household vehicles

The household's own vehicles, so the judges can tell them from the other cars in view
([ADR-0032](architecture/adr/0032-the-household-s-own-vehicles.md)). Keep this in your own
config file: plates and photos are yours, not the repository's.

```yaml
understanding:
  household:
    vehicles:
      - id: hatchback             # [a-z0-9_], unique; never told to a model
        description: white hatchback with a roof box   # what the judges are told
        title: white hatchback    # in alerts; default: the description
        plate: null               # optional; to a cloud judge only with share_identities
        reference: ~/vidette-data/household/vehicles/hatchback.jpg  # optional photo of it
        cameras: [front_door]     # where it usually stands; default all
```

On a clip from one of its `cameras`, both judges are told the vehicles that stand there,
numbered ("The household's own vehicles …: 1: white hatchback with a roof box"), and a
policy with levels gets one more answer field, `household_vehicle`: the number of the
vehicle a person touches, opens, leans into, looks inside, sits on or hits, 0 for none.
The verdict keeps the vehicle's `id`. A plate is told to a local model; a cloud judge hears
it, and sees the `reference` photos (shrunk to 384 px, after the household's face crops in
the labelled block before the scene), only with `cloud.share_identities`
([what leaves the house](cloud-judge.md#the-households-vehicles)). Cut the photo from a
frame of the camera that sees the vehicle; a missing or unreadable one is left out and
`vidette validate` says so. Nothing changes until a policy says what an interaction means
(`household_vehicles`, [below](#someone-at-the-households-vehicles)).

### A second look

```yaml
understanding:
  judge:
    second_look:                  # off unless set (ADR-0042)
      model: claude-sonnet-5-5    # a stronger model on understanding.vlm.cloud's key
      frames: 8                   # over the whole clip, where the picture changed
      veto_at: 0.8                # its "not an alert" this sure stops the alert
      prices: {usd_per_mtok_in: 2.0, usd_per_mtok_out: 10.0}
```

Every alert of a whole clip is judged again by that model before it goes out; its alert
lends the alert its words, its sure "no" stops it. An early window is not looked at again
(its clip is). About 5 to 7 s and one stronger call per alert
([ADR-0042](architecture/adr/0042-a-second-look-before-an-alert.md)).

### Preferences

What the household finds useful, learned from its 👍 useful / 👎 not useful under alerts
([telegram.md](telegram.md#what-the-ratings-teach),
[ADR-0033](architecture/adr/0033-useful-or-not-and-what-it-teaches.md)). Off by default.

```yaml
understanding:
  preferences:
    enabled: false                # true: both judges hear examples per camera
    lower: true                   # an alert the judge says you would not want → the digest
    examples: 3                   # per kind (useful, not needed), per camera, newest first
    recency: 30d                  # older ratings are not examples
    example_chars: 90             # one description, at most
    local_chars: 240              # all examples a local judge hears, at most (its slot is small)
    cloud_chars: 900              # all examples a cloud judge hears, at most
    night: "21:00-07:00"          # someone not recognised then is never lowered
    protect: []                   # more scenarios or levels a preference never lowers
    suggest: true                 # propose a digest-only rule in Telegram when clear
    suggest_after: 8              # rated "not needed": one scenario, camera, day or night...
    suggest_window: 30d           # ...in this window, and not one rated useful
```

The examples are the judges' own one-line descriptions of alerts you rated, useful or not
needed, with "day" or "night"; never images, never a description you called wrong, never
"ours"; enrolled names, named identities and the household vehicles' plates (and anything
that looks like a plate) are replaced before a judge hears them. They go after the clip's
facts, under "The owner's preferences learned from feedback", and the judge answers
`owner_wants` (yes, no, unsure). With `lower`, a "no" from the judge that decided sends the
alert to the evening digest; the event stays an alert, with `intent.lowered` saying why.
Protected, whatever the judges say: every scenario of a `wake: always` level, the scenarios
and levels in `protect` and in `calibration.protect`, someone not recognised by the face
check during `night`, a level the recurrence rule or the household-vehicles rule raised.
With `lower: false` the answer is only kept, to measure first. `vidette validate` says what
a cloud judge is sent with it. Cost: on a local model's 2048-token slot, `local_chars`
(about 100 to 150 tokens with the heading) can push the frames to a smaller size on a
retry; `local_chars: 0` keeps the examples to the cloud judge only.

## `policies`

```yaml
policies:
  - name: entry-interest          # [a-z0-9-], unique
    description: >                # plain language: what should alert and what should not
      Alert when a person shows interest in getting in: tries the door handle, lingers at
      the door or windows, peers inside. Ignore people passing by on the street, couriers
      dropping off a parcel, cats and car headlights.
    cameras: all                  # or Frigate camera keys; must be in frigate.cameras when
                                  # that is an explicit list
    sensitivity: balanced         # relaxed | balanced | paranoid
    actions: [notify]
    known_people: judge           # judge | quiet (with people.enabled; docs/people.md)
```

`known_people: quiet` says the household's own comings and goings need no alert. When the
local face check is sure that everyone present is someone enrolled, an alert of the policy
goes to the evening digest instead of waking anyone, at any [level](#levels), a `wake:
always` one included, and on a policy without levels
([ADR-0037](architecture/adr/0037-only-the-household-in-view.md)). The event stays an
alert, with `intent.lowered` (`by: household`, the scenario and level it had) saying so;
webhooks, Apprise, push and MQTT still get it, and the digest lists it as «пытается
открыть, свои: Ada, Bob (тревога не нужна)». Sure means all of:

- everyone the face check saw is enrolled: a readable face matching nobody, a face too
  small to tell that is not on a recognised person's track, or a familiar neighbour wakes
  as before;
- the judge counted at least one person and no more than were recognised;
- every person the detector followed through the clip carries a recognised face (a
  person whose face never turned to the camera, or a track that broke off, keeps it
  waking; so does a clip the face check had no tracks for);
- every recognition is at least 0.10 above that person's threshold: 0.50 with the default
  `people.threshold` of 0.40, more for someone whose threshold "not them" answers raised.

Never for a scenario or level named in `understanding.preferences.protect` or
`calibration.protect`, never for a verdict the recurrence rule or the household-vehicles
rule raised. When something keeps the alert waking, `intent.lowered.kept` says what
(`others`, `count`, `tracks`, `borderline`, `protected`, `raised`). A judge without levels
is also told the rule; a judge with levels is not. A level's `wake: unless_known` is the
looser, per-level form (familiar people count, no margin, no tracks). `vidette validate`
warns when `known_people: quiet` is set while `people.enabled` is false. During
[test mode](telegram.md#test-mode) (`/test` in the bot, 15 or 60 minutes) it is ignored on
every policy, and the household counts as strangers wherever who wakes is decided; faces
too small to tell count as they always do.

### Levels

A policy can grade what it cares about. The judge then names the one scenario that fits
(or `other`), and the scenario's level decides whether the event is an alert and who is
woken ([telegram.md](telegram.md#levels-who-wakes-for-what),
[ADR-0013](architecture/adr/0013-telegram-bot.md)):

```yaml
policies:
  - name: home
    description: A private house with a few cameras around it.
    levels:                       # highest first
      critical:
        title: critical           # shown in notifications (optional)
        wake: always              # always | unless_quiet | unless_known | never
        scenarios:                # snake_case id: what it means (told to the judge)
          touching_equipment: someone touches or opens the electrical panel or a camera
      elevated:
        wake: unless_known        # not when only known people are seen (people.enabled)
        scenarios:
          person_at_house: {title: person at the house, description: a person who stops at the gate}
      none:
        wake: never               # not an alert; the vocabulary for the digest
        scenarios:
          passer_by: walks past without stopping or touching anything, even close to the house
```

Scenario ids are unique across levels; `other`, `unsure`, `unclear` and `unlabelled` are
reserved (`other` is always there: none of the scenarios). `vidette validate` warns when
`unless_known` is used while `people.enabled` is false.

A policy with levels may raise a verdict when the same unknown face keeps coming back
(needs `people.track_unknown`; [people.md](people.md#strangers-who-come-back),
[ADR-0014](architecture/adr/0014-anonymous-identities.md)):

```yaml
    recurrence:
      raise_to: elevated          # a level of this policy
      sightings: 3                # the same anonymous identity this many times...
      within: 24h                 # ...within this window, this time included
      cameras: 2                  # or on this many cameras... (null: off)
      cameras_within: 10m         # ...within this window
      suspicious: true            # an identity marked suspicious raises on any sighting
```

Only a verdict that named a scenario of a lower level is raised; `other`, an abstention
and anything at or above `raise_to` stay as the judge said.

### Someone at the household's vehicles

With [household vehicles](#household-vehicles) listed, a policy with levels can say what it
means when the judge names one of them
([ADR-0032](architecture/adr/0032-the-household-s-own-vehicles.md)):

```yaml
    household_vehicles:
      stranger: car_tampering     # anyone the face check did not recognise as enrolled
      household: car_use          # everyone recognised (optional)
      trust: [passer_by, car_passing]   # the judge said they only walked or drove past...
      trust_hours: "07:00-17:00"        # ...which stands in these hours (none: always)
```

The person is the household only when the local face check recognised everyone the judge
counted as someone enrolled and saw no other face; a face too small to read, a familiar
neighbour or a second, unrecognised person make it a stranger (an uncertain match never
silences an alert). A stranger's verdict below the `stranger` scenario's level is raised to
it, if the judge pointed at a frame that shows it; the household's verdict that named
`stranger` is lowered to `household`. Anything else the policy alerts on (a car hit while
parking, say) still counts whoever does it, and a verdict without a household vehicle is
left as the judge said. The alert says which vehicle and how the person was read ("🚗 Our
vehicle: white hatchback · the person is not recognised as one of us"). Both are scenarios
of this policy; `vidette validate` warns when the rule has no vehicles to work on, and when
`household` is set while `people.enabled` is false (then nobody is recognised).

Two limits ([ADR-0038](architecture/adr/0038-our-car-needs-someone-at-it.md)): a judge that
counted nobody (a cat on the roof, the car itself driving off) raises nothing, and a
scenario in `trust` stands as the judge said it within `trust_hours` (local clock time;
follow the season's dusk), so someone the judge saw walk past the car by day is a
passer-by, and after dark is still the `stranger` scenario. Nothing is trusted by default.

### Early alerts that wait for the whole clip

An alert from the first seconds of a recording (an early window) goes out at once when its
level wakes for anyone. A policy can name scenarios whose early alert waits for the whole
clip instead ([ADR-0045](architecture/adr/0045-an-early-alert-about-a-car-waits-for-its-clip.md)):

```yaml
    early_waits: [car_tampering, car_damage]
```

Such an alert is held while the whole clip is judged (it comes first in the queue, as the
clip of an alert does). The whole clip's alert goes out as a new alert, with the second
look's words; its "no" drops the early alert before anyone is woken. It is never lost: when
the whole clip gets no verdict, when the clip is still being recorded 60 s later, when the
judge cannot deliver the clip within the time an alert's clip may wait (2 minutes), and
after a restart that left it waiting, it goes out as the first seconds saw it. Nothing is
held by default; scenarios where seconds matter (someone at the door) should not be listed.

### Only in the digest

A scenario that should not wake anyone on some cameras or at some hours, without moving it
to another level for every camera
([ADR-0033](architecture/adr/0033-useful-or-not-and-what-it-teaches.md)):

```yaml
    digest_only:
      - {scenario: person_at_house, cameras: [street], hours: "07:00-21:00"}
```

A confirmed verdict naming `scenario` on one of `cameras` (default all) within `hours`
(local time, may wrap midnight; default all day) goes to the evening digest instead of
waking anyone; webhooks, Apprise, push and MQTT still get it. The protections of
[preferences](#preferences) hold: someone not recognised at night and a level raised by
recurrence still wake, and a scenario of a `wake: always` level is refused here. This is
the key Vidette writes when you tap Apply under a suggestion in Telegram, one line with a
`note` saying why, after keeping a copy of the file; `vidette eval alerts` applies it.

## `calibration`

```yaml
calibration:                      # 👍/👎 change who is woken (docs/calibration.md, ADR-0020)
  enabled: true                   # false: marks only become labels
  marks: 4                        # 👎 for one step, with no 👍 among them
  window: 14d                     # older marks do not count
  bar: 0.9                        # the first step: wakes only from this confidence
  protected_bar: 0.75             # the most a protected scenario's bar can be raised to
  protect: []                     # more scenarios or levels that never leave the alerts
```

Per scenario of a policy with levels, per camera: after `marks` counted 👎 and no 👍, one
step quieter (a confidence bar, then the digest only); a 👍 on an alert a step kept in the
digest takes it back. Every scenario of a `wake: always` level is protected: at most
`protected_bar`, never the digest. Steps live in the database, never in this file;
`/tuning`, the System page and `vidette policy calibration` show and undo them.
`vidette validate` refuses a `protect` name no policy has and a `protected_bar` above
`bar`.

## `people`

Known people: local face recognition for people who agreed to be enrolled
([people.md](people.md), [ADR-0012](architecture/adr/0012-known-people.md)). Needs
`pip install 'vidette[people]'` and the model files (`vidette people models`).

```yaml
people:
  enabled: false                  # opt-in
  dir: ~/vidette-data/people      # default $VIDETTE_DATA/people, else ~/vidette-data/people;
                                  # refused inside a git work tree
  models_dir: ~/.cache/vidette/models   # default; serve never downloads, the CLI does
  threshold: 0.4                  # SFace cosine similarity for a match (0.2 to 0.95)
  min_face_px: 40                 # smaller faces are "unclear", never "unknown"
  frames_per_second: 2            # sampled from each clip at full resolution
  max_frames: 24
  max_faces_per_person: 60
  track_unknown: false            # anonymous identities of faces nobody enrolled (ADR-0014):
                                  # biometric data of passers-by, read people.md first
  identities:
    dir: ~/vidette-data/identities  # default $VIDETTE_DATA/identities; never in a git tree
    match: 0.5                    # SFace cosine for a sighting to join an identity
    margin: 0.06                  # ...when no other identity is this close
    min_face_px: 40               # readable faces smaller than this are never compared
    start_min_face_px: 64         # a face must be this tall to start an identity (ADR-0034)
    near_known: 0.3               # this close to someone enrolled: marked, never raises
    retention_days: 30            # unnamed, unflagged identities go after this long
    merge:                        # the merge pass (ADR-0018): audited, reversible
      auto: true                  # vidette serve runs it after new sightings
      every: 30m                  # at most this often
      clear: 0.5                  # clear faces: best pair at least this...
      clear_floor: 0.4            # ...no pair below this, and the closest by `margin`
      margin: 0.06
      same_moment: 0.85           # any faces this alike, on one camera...
      same_moment_within: 10m     # ...this close in time
  extra_fps: 6                    # a second look around every face found (ADR-0016)
  extra_frames: 24                # at most this many more frames a clip; 0 turns it off
```

Policies are judged live by the verdict worker once a VLM backend is selected
([vlm.md](vlm.md)); without one, incidents stay `observed` and nothing is notified. Measure
a policy offline before trusting it: [eval.md](eval.md).

## `notifications`

```yaml
notifications:
  channels:
    push:     { kind: webpush }
    telegram: { kind: apprise, url: "tgram://${TG_BOT_TOKEN}/${TG_CHAT_ID}" }
    hooks:
      kind: webhook
      url: https://automation.example.com/vidette
      secret: ${VIDETTE_WEBHOOK_SECRET}
      include: [summary, snapshot_url, clip_url]
  rules:
    - when: event.confirmed       # patterns: event.*, system.*, exact types
      channels: [push, telegram, hooks]
    - when: system.*
      channels: [hooks]
```

`event.observed` (an incident without a verdict) never reaches a channel, even under
`when: event.*`. Delivery contract and signature verification:
[events-and-automations.md](events-and-automations.md).

### `notifications.telegram`

The Telegram bot: alerts with feedback buttons, the day's digest, `/status`, `/live`,
`/quiet`, `/label` ([telegram.md](telegram.md), [ADR-0013](architecture/adr/0013-telegram-bot.md),
[ADR-0017](architecture/adr/0017-subject-frames-other-cameras-and-questions.md)).

```yaml
notifications:
  telegram:
    enabled: true
    token: ${VIDETTE_TELEGRAM_BOT_TOKEN}       # required, always a ${VAR}
    allowed_chats: ${VIDETTE_TELEGRAM_ALLOWED_CHATS}   # "id,id" or a list; nobody else
    topics: ${VIDETTE_TELEGRAM_TOPICS}         # "<chat>:alerts=<thread>,digest=<thread>;…"
    recipients: all               # all | first (a trial: only the first chat gets alerts)
    language: en                  # en | ru: the bot's messages, and what models write
    names: false                  # names of recognized people in messages (privacy)
    frames: 3                     # frames in an alert's album that show the subject (1 to 9)
    max_video_mb: 20              # bigger clips are linked (clip_url), not sent
    clip_pad: 4s                  # the clip: from this long before the person or subject...
    clip_max: 25s                 # ...to this long after, at most this; 0s: whole recordings
    collapse: 5m                  # one camera's alerts within this edit the first one
    digest_at: "21:00"            # the day's digest, local time; null: only on request
    digest_until: "23:30"         # a late or retried digest still goes until then; null: midnight
    quiet_for: 1h                 # /quiet
    late_alerts_for: 2h           # alerts Telegram could not take go late for this long; 0: never
    labels: true                  # answers become reviewed labels in the clip's dataset
    review:                       # /label: drafts reviewed one clip at a time (label.md)
      enabled: true
      batch: 10                   # clips per session ("3 of 10")
      clip_max: 15s               # the video around the moment: 5s to 15s, small H.264
      offer: 0                    # clips offered once a day when drafts wait; 0: only /label
      offer_at: "19:00"           # local time, 09:00 to 22:00 (never at night)
      chats: first                # first | all: who reviews
      quality: []                 # weak | good | unknown, by labels.yaml devices:; []: any
      devices: []                 # vendor or model names; []: any
      replaced: false             # also clips of cameras that were replaced
    camera_names: {}              # camera → name in messages
    clip_url: null                # default server.base_url; never a local or home-network address
    api_url: https://api.telegram.org
```

### `cross_camera`

The other cameras at the moment of an event ([other-cameras.md](other-cameras.md)).

```yaml
cross_camera:
  before: 15s                     # look this long before the moment a person was first seen
  after: 45s                      # ...and this long after it
  lag_up_to: {}                   # camera → how late its video can arrive, e.g. {porch: 2m}
  max_video_mb: 19                # a longer mosaic is encoded smaller, then cut into parts
```

### `incident`

What happened across cameras ([incidents.md](incidents.md)): the alert's links to the
other cameras, and incident mode after it.

```yaml
incident:
  enabled: true
  keep_for: 10m                   # incident mode after an alert; 0s: off
  link_within: 3m                 # other cameras' events this close to the alert
  neighbours: {}                  # camera → [cameras a person walks to]; empty: all
  look: false                     # clothing colours as a cue (opt-in; never stored)
  look_threshold: 0.88            # similarity for coloured clothes
  look_threshold_grey: 0.95       # for night infrared
  look_min_person: 0.65           # both events surely had a person (detector score, ADR-0023)
  look_min_box_px: 96             # clothes only from person boxes at least this tall
  look_confirm_timeout: 90s       # the model's "same person?" answer, at most this long
  mode_file: null                 # default: incident-mode.json next to storage.database
```

### `presence`

A person who stands still near the house ([presence.md](presence.md), ADR-0051): after a
clip of a camera listed here with a person in it, serve looks at that camera's ring where
the person stopped; while they stay, the camera's collector keeps the ring as clips
(`presence.json` next to `storage.database`), and a stay of `judge_after` is judged. Off
with no cameras. Needs `understanding.triage` (its detector) and, per camera, a
continuous collector with a ring and `--serve-config`.

```yaml
presence:
  cameras: {}                     # camera → {ring: <--ring-dir>/<camera>/ring}; none: off
  every: 15s                      # a look at the place this often (5s to 60s)
  empty_looks: 3                  # this many looks in a row without them end the stay
  max_watch: 20m                  # a watch never runs longer (1m to 1h)
  judge_after: 60s                # a stay this long is judged
  rejudge_every: 5m               # at most one judged clip of a stay this often
  chunk: 60s                      # the collector keeps the stay in clips this long
  min_score: 0.35                 # the detector's person score that counts at the place
```

## `archive`

Encrypted copies of the collected clips on another machine or disk, at night, and
vacation mode ([archive.md](archive.md), ADR-0035).

```yaml
archive:
  enabled: false
  target: null                    # user@host:path | ssh://user@host:port/path | a folder
  ssh_options: []                 # extra ssh arguments, e.g. ["-i", "~/.ssh/archive"]
  encrypt: true                   # age; false only for a disk as private as this one
  recipient: null                 # the age public key (age1…), from `vidette archive keygen`
  recipient_file: null            # ...or a file with it
  identity_file: null             # the private key, for restore (it never leaves here)
  age: age                        # the age binary: a name on PATH or a path
  keep_days: 7                    # the target keeps this many days (by the clip's day)
  max_size: null                  # ...and at most this much; the oldest days go first
  min_free: 20GB                  # nothing is sent while the target has less free
  keep_local: forever             # here: copied clips older than this go (e.g. 1d)
  window: 01:00-07:00             # when serve runs it, local time
  bandwidth: 3MB                  # bytes per second
  vacation_every: 1h              # on vacation: a run this often, any time of day
  vacation_bandwidth: 1MB         # ...at this rate outside the window
  settle: 30m                     # clips younger than this wait for the next run
  datasets: []                    # default: every clip folder and app-managed camera
  early:                          # a run before a folder is full, any time (ADR-0039)
    enabled: true
    high_water: 0.8               # of the collector's --max-size: run now
    low_water: 0.7                # ...then make room with copies down to this
    disk_margin: 5GB              # run when the disk has less than --min-free plus this
    every: 30m                    # at most one early run this often
```

`keep_local` deletes only clips whose copy is verified and that nothing else keeps (the
rules of `--prune-oldest`); a clip kept only near an alert goes too, and one kept only for
its faces gives up its video ([ADR-0040](architecture/adr/0040-a-copy-lets-a-clip-near-an-alert-go.md)). On vacation (`vidette archive vacation on`, the bot's
/vacation) nothing is deleted on either side. An early run
([archive.md](archive.md#before-a-folder-is-full)) deletes past `keep_local` only copies
that nothing keeps, only as much as the folder or the disk that called it needs; on
vacation and with `keep_local: forever`, only for a low disk.

### `assistant`

Questions in plain words in Telegram, and the same tools over MCP
([assistant.md](assistant.md)).

```yaml
assistant:
  enabled: true
  backend: local                  # local | cloud | none: the default; /chat changes it
  max_calls_per_day: 300
  max_steps: 3                    # tool rounds before it must answer
  timeout_s: 300                  # one call to the local model
```

`backend: cloud` sends questions and what the tools found (never a face or a frame; the
enrolled household's names only with `understanding.vlm.cloud.share_identities`) to the
cloud vendor; `vidette validate` says so. With the anthropic preset it is Claude, with the
cloud judge's key, model and daily cap, and the local model answers when Claude cannot
([assistant.md](assistant.md#claude-the-anthropic-preset)). `backend` is the default: the
bot's `/chat` and `PUT /api/v1/settings/assistant` store another choice in the database;
`none` is never overridden.

`vidette validate` warns when `recipients: first` leaves allowed chats without alerts,
when `names: true` sends names to Telegram, and when the removed `digest_every` or
`digest_settle` are still there (they are ignored: there is no hourly digest any more).

## `integrations`

```yaml
integrations:
  mqtt:                           # Vidette's own outbound MQTT
    enabled: false
    host: mqtt
    port: 1883
    username: null
    password: null                # ${MQTT_PASSWORD}
    topic_prefix: vidette
    discovery: true               # Home Assistant MQTT discovery
```

This is separate from `frigate.mqtt` on purpose, even when both point at the same broker.
Discovery announces the cameras in `frigate.cameras` on connect; with `cameras: all`, each
camera is announced the first time an event for it arrives.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `VIDETTE_CONFIG` | `/config/vidette.yaml` | config file path (missing file: starts with defaults and a warning) |
| `VIDETTE_WEB_DIST` | `/app/web-dist` | built web app directory |
| `VIDETTE_HWACCEL` | `auto` | the video decoder clips are read with (`ffmpeg -hwaccel`): `auto` is VideoToolbox on macOS and the CPU elsewhere; `none` for the CPU, or an ffmpeg name such as `vaapi`. A command that fails with it runs again on the CPU; three failures in a row turn it off until the next start ([ADR-0036](architecture/adr/0036-a-candidate-waits-for-nothing-it-does-not-need.md)) |

`vidette serve --env-file PATH` (repeatable) reads `KEY=VALUE` lines before the config
is loaded, for `${VAR}`s such as a bot token: plain assignments, not shell (`;` and `$`
stay as they are), variables already set win, values are never printed, and a file
readable by others is reported.

## `telemetry`

```yaml
telemetry:
  enabled: false                  # default; and there is nothing it would send anyway
```

Exists so the promise is visible in the schema.
