# Measuring a policy: `vidette eval`

Vidette's whole promise is fewer, better alerts. `vidette eval` is how that promise gets a
number: it runs a judge over a set of labelled clips and reports precision, recall, false
alarms per day and what a VLM would cost at that volume. Nothing in this repository claims
an accuracy figure that did not come out of this command on a named dataset
([ADR-0009](architecture/adr/0009-intent-layer-over-frigate.md)).

Status: the harness, the dataset format, four model-free baselines, the VLM judges and
the stored-verdict judges work. First numbers on a test deployment are
[below](#first-numbers-on-a-test-deployment).

## Try it

```bash
cd server
uv run vidette eval ../datasets/synthetic-sample
uv run vidette eval ../datasets/synthetic-sample --judge frigate-severity --json
uv run vidette eval ../datasets/synthetic-sample --usd-per-image 0.001 --frames-per-call 4
```

The sample set is five synthetic entries (flat boxes drawn with ffmpeg). It exists to show
the format and exercise the code; its numbers mean nothing about real footage.

With [known people](people.md) set up, `--people` runs the local face check on every
entry and tells VLM judges who was recognized; `--known-people quiet` tries the "known
people never need an alert" rule without editing the dataset's policies.

## What the report says

```
judge              alerts  TP  FP  FN  abst  precision (95% CI)  recall (95% CI)     false alarms/day
always                  5   1   4   0     0  0.20 (0.04-0.62)    1.00 (0.21-1.00)                 4.0
frigate-severity        2   1   1   0     0  0.50 (0.09-0.91)    1.00 (0.21-1.00)                 1.0
```

- **TP / FP / FN**: alerts that were due, alerts that were not, due alerts that never came.
- **precision**: of the alerts sent, the share that was due. **recall**: of the due
  alerts, the share that was sent.
- **95% CI**: a Wilson score interval. With 30 to 50 clips the interval is wide, and it is
  printed so nobody reads 1.00 on three alerts as a guarantee.
- **abst**: entries the judge had nothing to go on for (for example `frigate-genai` on an
  incident Frigate never summarized). An abstention counts as "no alert", because that is
  what would happen at home.
- **false alarms/day**: false positives divided by `observed_hours / 24`. Without
  `observed_hours` in the labels, per-day numbers are not printed at all.
- **VLM cost**: calls and images the judges actually sent, plus a projection for a VLM
  judge at one call per incident (`--frames-per-call`, default 4) priced with
  `--usd-per-call` and `--usd-per-image`. Prices default to 0, which is right for a local
  model and wrong for a hosted one: look up your provider's price per image at your frame
  size.
- A per-scenario table (`alerted / total`) and the ids of every false alarm and miss.
- **By day**: false alarms and misses per judge for each calendar day the entries cover
  (from their `at`), when they cover more than one.

`--json` prints the same numbers for scripts and dashboards.

## Judges available now

| Judge | Alerts when | Reads the policy? |
|---|---|---|
| `always` | always: "notify on every Frigate review", the false-alarm ceiling | no |
| `never` | never: the recall floor | no |
| `frigate-severity` | Frigate marked the review `alert` (its alert rules, usually "person or car in a zone") | no |
| `frigate-genai` | Frigate's GenAI review summary (0.17+) rates the threat 1 or 2; abstains without a summary | no |
| `vlm-local` | the VLM judge on your local backend (Ollama by default) answers `alert` | yes |
| `vlm-cloud` | the VLM judge on your cloud backend answers `alert` | yes |
| `stored-live` | the live judge of a running Vidette said alert, read from its database: no model call | it did, then |
| `stored-deep` | deep analysis said alert ([deep.md](deep.md)), read from the database | it did, then |
| `stored-best` | the live verdict, or deep analysis' where the live judge gave none | it did, then |
| `triage` | the [pre-filter](prefilter.md) would let the clip reach the judge (*now* or *later*): its recall is the share of alerts it would not skip, and must be 1.00 | no |
| `triage-now` | the pre-filter would have the clip judged first | no |

The baselines do not read your policy text; the VLM judges do ([vlm.md](vlm.md)). The
point of the table is to see whether reading it beats the cheapest baseline by enough to
pay for itself. VLM judges run only when named with `--judge`, read their backends from
`--config` (default `$VIDETTE_CONFIG`, then `~/.config/vidette/vidette.yaml`), and add a
table of what each run measured: calls, images, tokens, cost from your prices, latency
p50/p95.

## Scoring what the service already said

A running `vidette serve` keeps every verdict it gave. `stored-*` judges score those
instead of asking a model again, so measuring costs nothing and takes no slot from a
shared model server:

```bash
vidette eval ~/vidette-data/porch ~/vidette-data/garden \
  --config ~/.config/vidette/serve.yaml --policy-from-config home \
  --judge stored-live --judge stored-deep --judge always --judge never
```

- **Several datasets as one:** name them all; entry ids get their set's name as a prefix
  (`porch.20260114-101500`), vocabularies merge, a policy is kept when every set has it
  with the same `alert_on`, and per-day rates use the longest `observed_hours` (the sets
  of one place run side by side).
- **`--policy-from-config NAME`**: the ground truth of a service's policy with levels:
  every scenario of a level that alerts (`wake` other than `never`), as far as the set's
  vocabulary knows it. The stored verdicts are matched by the same policy name.
- **`--db PATH`**: the database to read (default: the config's `storage.database`). It is
  opened read-only; a running service is not disturbed.
- An entry is matched to its event by the clip's path. A stored judge abstains, and the
  report counts why, when the clip is **not in the database** (recorded before the service
  watched the folder) or **not judged** (the live queue never reached it, deep analysis did
  not look at it, or the judge gave no answer). An abstention counts as no alert, which
  is what happened at home.
- The stored `alert` is what the service decided then, under the policy as it was that
  day; a policy edited since is not re-applied (that is what [`vidette policy
  dry-run`](calibration.md#dry-run-what-a-policy-would-have-done) is for).
- Only `status: reviewed` entries (and hand-written ones) are truth; machine drafts are
  not scored unless `--include-drafts` says so, loudly.
- **`--quality weak|good|unknown`** and **`--device VENDOR|MODEL`** (both repeatable)
  score only the entries recorded by such cameras, as the set's `devices:` declares them
  ([label.md](label.md#cameras-what-recorded-each-clip)); the report's header says which.
  A camera swapped for a better one is measured apart from its predecessor this way:
  `--device reolink` for the new one, `--quality weak` for the old.

## Replaying the alerts the household rated

`vidette eval alerts` answers the question the household actually asks: *of the alerts
that woke us, which would today's setup still send?* Every alert the Telegram bot sent can
get 👍 useful or 👎 not useful with one reason (the description is wrong, right but not
needed, ours, an animal, passers-by, other; before
[ADR-0033](architecture/adr/0033-useful-or-not-and-what-it-teaches.md): 👍 right or 👎
wrong with a reason). Those answers are a test set no labelling session can match: each
entry is an alert that really went out, and someone said whether it should have.

Two things are read from each answer, and scored apart:

| Answer | `truth` (the verdict) | `useful` |
|---|---|---|
| 👍 useful | right | yes |
| 👎 the description is wrong | wrong | no |
| 👎 right, but not needed | right | no |
| 👎 ours, an animal, passers-by, other | wrong, as these reasons were before | no |
| 👎 without a reason | not known (`unknown`: left out of right and wrong) | no |
| 👍 right / 👎 wrong, given before ADR-0033 | as stored | yes / no, said as "read from old answers" |

A `set.json` built before ADR-0033 still reads: its alerts get `useful` from their truth.

```bash
vidette eval alerts --config serve.yaml --env-file bot.env            # the config's judge
vidette eval alerts --config serve.yaml --judge stub                  # no model at all
vidette eval alerts --config serve.yaml \
  --set understanding.windows.enabled=false                           # measure a variant
vidette eval alerts --config serve.yaml --cloud-judge claude-haiku-5-5   # cloud for people
vidette eval alerts --config serve.yaml --rebuild --opinions          # two judges, no replay
vidette eval alerts --config serve.yaml --device reolink              # the new cameras only
```

`--quality` and `--device` keep the rated alerts whose clip was recorded by such a camera,
by the `devices:` of the clip's dataset, as in `vidette eval`.

`--opinions` replays nothing and calls no model: with `understanding.judge.mode: compare`
([cloud-judge.md](cloud-judge.md#modes-and-who-decides)) every candidate keeps both judges'
opinions, and this scores each way of deciding on the rated alerts that have both:
an alert from either, the cloud decides, the local model decides (right alerts kept, wrong
ones still firing, precision), how many each judge alone got right, and where they
disagreed. A replay with the config in `compare` adds the same table to its report.

`--cloud-judge MODEL` replays with the routing of [cloud-judge.md](cloud-judge.md)
(`mode: cloud`, or `compare` when the config says so): the local model as the judge, the
clips with a person sent to that Anthropic model. It uses
the config's `understanding.vlm.cloud` when that is the anthropic preset, else adds one
that reads the key from `~/.config/vidette/anthropic.key`; `--set` lines after it set its
prices or `effort`. The report then says who judged each verdict (cloud, local, the local
model because the cloud gave no answer) and what the priced calls cost.

- **The set** is built from the service's database, read-only, into `set.json` under
  `--dir` (default `~/vidette-data/eval-alerts`): one entry per rated event with its
  clip, the level and scenario it was sent for, the answers, `truth` and `useful` (above).
  Two recipients' answers to one event are merged (`disputed` when one said right and the
  other wrong; `useful` none when they disagree); chat ids are not copied. `--rebuild`
  reads the database again.
- **The replay** runs each clip through the pipeline the config describes *now*, with the
  service's own `VerdictWorker` on a throw-away database: the pre-filter (warmed with what
  it had learned before that event), the frames, the windows around a person, the face
  check, the judge with the same prompts and backend, then the Telegram routing (`wake`,
  known people, the policy's `digest_only` rules). The judge gets its own budget ledger;
  the service's is not spent.
- **The report**: right alerts that would still fire (recall), wrong alerts that would
  still fire, their precision with a Wilson interval, the same per reason, and every
  right alert that would not fire by id. A change that suppresses alerts must keep that
  last list empty. Then by usefulness: useful alerts that would still fire, not useful
  ones that would, and every useful alert that would not fire. Last, as rated (nothing
  replayed), the useful rate of the rated alerts over the last 24 hours, 7 days and the
  whole set: in all, by camera, by scenario and by time of day (night 0 to 6, morning,
  afternoon, evening), and why the others were not useful. `--opinions` prints the same,
  and adds a second table that scores each way of deciding by usefulness.
- **The cache**: each replay is kept under `replays/<fingerprint>/`, where the
  fingerprint covers the policies, judge, pre-filter, windows, face check and the source
  of the modules that decide. A second run with the same pipeline calls no model;
  `--set KEY=VALUE` overrides change the fingerprint, so a variant is cached next to the
  baseline; `--compare FINGERPRINT` puts cached pipelines side by side; `--refresh`
  replays again.
- **Not replayed**: the early window of a recording (only the whole clip), calibration
  steps and the household's examples ([preferences](configuration.md#preferences): both
  come from the same answers, so a replay with them would grade itself), quiet hours, the
  recurrence rule (it needs the identity store as it was that day) and the other cameras'
  context. A local model at
  temperature above 0 does not answer the same twice; a difference of one or two alerts
  between runs is noise on a set this size.

The set holds clip paths and what the judge wrote about real footage: it stays under
`~/vidette-data`, never in a repository.

## First numbers on a test deployment

Clip-folder cameras on a test deployment over its first four days (November 2026), the
live judge a 27B vision model on a shared llama-server, a policy with three levels;
scored with the stored judges, no model call. `frigate-severity` and `frigate-genai`
abstain on every entry (no Frigate here) and are left out.
The set is every clip a person reviewed: 32 entries, 3 of which should alert under the
policy. It is small and it is skewed: 12 of the 32 are alerts the household answered in
Telegram (so precision here is close to "of the alerts that got an answer, how many were
right"), 20 are clips reviewed on contact sheets that were recorded before the service
ran (every stored judge abstains on those), and recall rests on three clips.

| judge | alerts | TP | FP | FN | abstained | precision (95 % CI) | recall (95 % CI) |
|---|---|---|---|---|---|---|---|
| stored-live | 12 | 2 | 10 | 1 | 20 | 0.17 (0.05 to 0.45) | 0.67 (0.21 to 0.94) |
| stored-deep | 3 | 1 | 2 | 2 | 22 | 0.33 (0.06 to 0.79) | 0.33 (0.06 to 0.79) |
| always | 32 | 3 | 29 | 0 | 0 | 0.09 (0.03 to 0.24) | 1.00 (0.44 to 1.00) |
| never | 0 | 0 | 0 | 3 | 0 | n/a | 0.00 (0.00 to 0.56) |

What the live service did over the same days (from its database, not from the set):
most clips were never judged (the shared model judged about a third of them: newest
first, older than 15 minutes dropped); of 18 alerts sent, the household marked 13 false
and 1 right (precision of the answered alerts 0.07, 95 % CI 0.01 to 0.31), 4 got no
answer. After the policy was reworded to ask for the act on the
property (on the second day), the next 50 hours had 5 alerts: 3 marked false, 1 right,
1 without an answer.

Read these as a measurement of this one setup, not of Vidette: three positives cannot
carry a recall figure.

## Dataset format

A dataset is a directory with a `labels.yaml` and the media it points at:

```
home-front-door/
  labels.yaml
  clips/2026-11-14_2103_porch.mp4
  frames/2026-11-14_2103_porch/001.jpg
```

```yaml
version: 1
name: home-front-door
description: Everything the porch camera recorded, 7-14 Nov 2026
license: private, never publish            # required; say who may see it
observed_hours: 168                        # wall-clock span the entries cover (for per-day)

scenarios:                                 # your vocabulary: what can happen
  passer_by: walks past on the street, never approaches
  courier_at_door: walks up, leaves a parcel, leaves
  door_handle_attempt: tries the door handle, a door or a window
  # …

policies:                                  # ground truth: which scenarios should alert
  entry-interest:
    description: >                         # what a judge is told, in plain language
      Alert me when someone shows interest in getting in. Ignore passers-by, couriers,
      cats and car headlights.
    alert_on: [door_handle_attempt, lingering_at_door]

entries:
  - id: 2026-11-14-2103-porch              # letters, digits, . _ -
    scenario: door_handle_attempt          # one of `scenarios`, or `unlabelled`
    camera: front_door                     # optional, default "camera"
    at: 2026-11-14T21:03:00+02:00          # optional; naive times are read as UTC
    duration_s: 33                         # optional
    media: [clips/2026-11-14_2103_porch.mp4]
    upstream:                              # optional: what Frigate (or the camera) said
      severity: alert                      # alert | detection
      objects: [person]
      zones: [porch]
      sub_labels: []
      threat_level: 1                      # Frigate GenAI potential_threat_level, 0-2
      summary: A person tried the handle twice.
    notes: free text for yourself
    reason: passing                        # optional: why an alert was wrong (the bot's list)
```

Entries written by `vidette label` also carry `number` (on the review sheets), `status`
(`draft` until a person reviews it, then `reviewed`) and the model's `draft`; drafts are
not scored until reviewed ([label.md](label.md)). An answer from the Telegram bot adds the
person's `reason` when they said why an alert was wrong (`passing`, `light`, `stalled`,
`unimportant`: the alert was right but not worth it, …; [telegram.md](telegram.md#the-buttons));
it is not scored, it is what the false-alert analysis counts. An optional top-level `aliases:` maps
extra review words to scenarios. An optional top-level `devices:` says which hardware
recorded each camera and since when, and with it each entry's picture quality
([label.md](label.md#cameras-what-recorded-each-clip)); periods of one camera must not
overlap.

Rules the loader enforces (each failure names the entry):

- unknown keys are errors, as in Vidette's config;
- every `scenario` must be listed under `scenarios`, except the reserved `unlabelled`,
  which keeps an entry in the set but out of the score;
- every `alert_on` label must be a known scenario;
- entry ids are unique; media paths exist, stay inside the dataset directory and are
  images (`.jpg .jpeg .png .webp`) or videos (`.mp4 .mov .mkv`).

Ground truth lives in the policy (`alert_on`), not in the entry. The same clips can then be
scored against several policies, and an entry says only what happened, which is a fact
rather than an opinion about what should alert.

### A starter vocabulary

Use what fits your place; these are the scenarios the plan names:

| Scenario | What happened |
|---|---|
| `passer_by` | someone walks past on the street or sidewalk and never approaches |
| `courier_at_door` | a delivery: walks up, leaves a parcel, leaves |
| `visitor_at_door` | rings or knocks and waits |
| `door_handle_attempt` | tries the door handle, a door or a window |
| `lingering_at_door` | stays at the door or a window with no visible errand, peers in |
| `household_member` | someone who lives here |
| `cat`, `dog`, `animal` | an animal |
| `car_passing`, `car_lights` | a car drives by, or only its headlights sweep the scene |
| `night_noise` | IR noise, insects, rain or shadows; nothing real |

## Adding your own clips (battery cameras and friends)

A battery camera cannot feed Frigate continuously, but its event clips are exactly the
kind of material a policy has to judge. Until a mains camera runs under Frigate, build the
first real set from them.

**The automated way:** [`vidette collect`](collect.md) records every wake period of the
camera into a dataset folder, and [`vidette label`](label.md) drafts the labels with a
VLM and lets you review them by number from contact sheets. The manual way, with clips
exported from the Eufy app:

1. **Export the clips.** In the Eufy app, open an event and download it; the clip lands in
   the phone's gallery as an MP4 (menu names change between app versions). Move the files
   to your computer, for example with AirDrop.
2. **Keep the set outside this repository**, for example `~/vidette-data/home-front-door/`,
   with the clips under `clips/`. Real footage shows neighbours, couriers and number
   plates: never commit it, never attach it to an issue. Publish numbers, not clips.
3. **Start the labels file** from the sample:
   `cp datasets/synthetic-sample/labels.yaml ~/vidette-data/home-front-door/`, then set
   `name`, `license: private, never publish`, your `scenarios` and `policies`, and delete
   the sample entries so that `entries:` is the last line of the file.
4. **Generate entries for the clips**:

   ```bash
   uv run vidette eval ~/vidette-data/home-front-door --scaffold >> ~/vidette-data/home-front-door/labels.yaml
   ```

   Each clip becomes an `unlabelled` entry. Watch each one and set its `scenario`; fill
   `at` from the file name if you want day/night breakdowns later.
5. **Set `observed_hours`** to the span the clips cover, for example 168 if you exported
   every event of one week. Only events the camera itself recorded are in the set: a
   person the camera's own motion trigger missed is invisible here, so recall is measured
   against what the camera caught, not against everything that happened.
6. **Run it**: `uv run vidette eval ~/vidette-data/home-front-door`.

Without Frigate the `upstream` fields stay empty, so `frigate-severity` and
`frigate-genai` abstain on these entries; `always` gives the "every event notifies"
baseline, which is what the Eufy app does today. Once Frigate runs, `vidette frigate tail
--record` captures real review items to fill `upstream` from.

Aim for 30 to 50 entries with every scenario represented a few times, including the boring
ones (passers-by, headlights): they are where false alarms come from.
