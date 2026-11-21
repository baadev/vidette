<div align="center">

# Vidette

**Your cameras see everything. Vidette tells you what happened.**

A self-hosted AI layer for home cameras. It judges each clip against rules you write in
plain language and alerts you in Telegram, where your answers change what wakes you next.
And it measures how often it is right, on your own clips.

*A **vidette** was a mounted sentry posted ahead of the picket line: the first to see
trouble coming, and the one trusted to tell a passing farmer from an approaching threat.*

[![Stage: v0.2 development line](https://img.shields.io/badge/stage-v0.2%20development%20line-8a2be2)](ROADMAP.md)
[![CI](https://github.com/baadev/vidette/actions/workflows/ci.yml/badge.svg?branch=v0.2)](https://github.com/baadev/vidette/actions/workflows/ci.yml?query=branch%3Av0.2)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![Last release](https://img.shields.io/github/v/release/baadev/vidette?label=last%20release&color=lightgrey)](https://github.com/baadev/vidette/releases)

[What it does](#what-it-does-in-30-seconds) · [Why Vidette](#why-vidette) ·
[Quickstart](#quickstart) · [Status](#status) · [Roadmap](#roadmap) · [Docs](docs/README.md)

<img src="docs/assets/telegram-alert.svg" width="820" alt="A drawn mock-up of a Vidette alert in Telegram: three frames that show the subject, the judge's explanation in words, a link to a second camera, and four answer buttons">

<sub>A drawn illustration with staged data, not a screenshot. No real footage is published in this repository.</sub>

</div>

## What it does in 30 seconds

You write a rule the way you would say it to a neighbour:

> **"Wake us when someone tries to get in. Ignore passers-by, couriers, cats and
> headlights."**

Then, for every clip your cameras record:

1. **It judges what happened, and shows you.** A vision-language model (on your own
   machine, or a cloud one if you opt in) names one scenario of your policy
   (`door_attempt`, `passer_by`, and so on) and the frames that show it; a scenario no
   frame shows is not an alert. The alert in Telegram carries those frames, the clip and
   a sentence on what the judge saw.
2. **You answer it, and the answer counts.** 👍 / 👎 under the alert, with a reason,
   becomes a labelled clip. Repeated 👎 on one scenario of one camera make that scenario
   a step quieter, said in one line with an Undo; one 👍 brings it back. Scenarios at
   your critical level never go quiet.
3. **It measures itself.** `vidette eval` scores the judge on your labelled clips:
   precision, recall, false alarms per day, with confidence intervals. `vidette eval
   alerts` replays the alerts you rated through today's settings and lists every right
   alert a change would lose; `vidette policy dry-run` shows what a rule would have woken
   you for over the last days.
4. **The cloud only where it pays, and it asks before it spends more** (🚧 new). If you
   want a cloud model, the local one keeps judging the other clips and only clips with a
   person go to the cloud (Claude, for one); when the cloud gives no answer, the local
   model judges. When the day's spend reaches your cap, the bot asks: keep going, or
   switch the paid model off.

Also in the same chat: questions in plain words ("where else was this person?"), alerts
linked across cameras, known people recognised on your machine, and the rest of
[what it does today](#what-it-does-today).

Everything runs on your own machine. No account, no telemetry, no cloud unless you
configure one.

## Status

> **v0.2 is a development line, not a release.** No v0.2 images are published; run it from
> a checkout. The last release, v0.1.3, is the old NVR line, frozen at tag
> [`nvr-core`](https://github.com/baadev/vidette/tree/nvr-core) with its images unchanged.
> Why the turn: [ADR-0009](docs/architecture/adr/0009-intent-layer-over-frigate.md).
>
> **What is measured.** Every part is tested against fakes (an RTSP camera, an
> OpenAI-compatible model, the Telegram API), and the clip-folder path has been running
> on a test deployment with a local model since November 2026, with a cloud judge for
> the clips with people since 2026-11-20. The first numbers from
> that deployment are in [docs/eval.md](docs/eval.md#first-numbers-on-a-test-deployment):
> 32 reviewed clips, 3 of which should alert. On that set the live judge's precision was
> 0.17 (95 % CI 0.05 to 0.45) and its recall 0.67 (0.21 to 0.94).
>
> **What is not.** Three positives cannot carry a recall figure, so those numbers describe
> one setup, not Vidette. There is no accuracy figure yet worth the name, none for face
> recognition, and none for the assistant. We print the weak numbers because the tool
> that produced them is the point: you can run it on your own clips before you trust
> anything here.

## Why Vidette

A camera that sees everything is easy. A notification you do not learn to ignore is hard.

Most camera software answers "is there a person in the frame?". That question fires for
the courier, the neighbour, and you taking out the bins. The question you care about is
"did something happen that I should know about?", and the answer depends on your house
and your rules.

Judging a clip in words is no longer rare: Frigate's GenAI review summaries, Home
Assistant's LLM Vision, Google Home and UniFi's AI Key all do a version of it (see
[how it compares](#how-it-compares)). What Vidette adds is harder to find: when we last
looked, in November 2026, we found each of these elsewhere only in a plainer form or in a
project with a handful of users, if at all
([the feature ledger](docs/launch/feature-ledger.md) has the sources):

- **Alerts you can answer.** Every 👍 / 👎 in Telegram, with its reason, is kept as a
  labelled clip that `vidette eval` can score, and one tap takes it back.
- **Your answers change what wakes you, within a floor.** One scenario on one camera goes
  a step quieter after repeated 👎, each step said in the chat with an Undo, and a
  scenario at your critical level never goes quiet. (Agent DVR has a plain version of
  this: per camera, by picture similarity, without a floor.)
- **It measures itself.** `vidette eval` is in the box, and nothing in this repository
  claims an accuracy figure that did not come out of it on a named dataset. A policy you
  cannot measure is a vibe, and a security system that runs on vibes gets switched off.
- **A paid model with a cap that asks** (🚧 new). The local model filters; the cloud
  judges only clips with a person; at the day's cap the bot asks before spending more,
  and the local model takes over when you say stop.
- **Private by default.** The judge runs on your network. A cloud model is a separate
  config section and a confirmation, and by default it receives a few still frames per
  clip and nothing else: no names, no reference photos.

### How it compares

Vidette is not a replacement for a recorder. [Frigate](https://frigate.video) is the NVR
Vidette is designed to sit on top of: Frigate records, detects and groups activity into
review items, and Vidette judges those. If you want real-time object detection, a
timeline and deep Home Assistant integration today, use Frigate, and we mean that.

| | Vidette | Frigate | Scrypted, Blue Iris | Vendor apps (Eufy, Reolink, …) |
|---|---|---|---|---|
| Centre of gravity | Deciding which incidents deserve your attention, and saying why | NVR: recording, real-time object detection, tracking, review | NVR and camera management; Scrypted also bridges cameras into smart-home ecosystems | Live view, recording and notifications for that vendor's cameras |
| An alert is based on | A scenario of a policy you wrote in plain words, matched by a vision model; the scenario's level decides who wakes | Detected objects, zones and review severity; with GenAI (0.17+), a summary and a threat level from your description of what is normal | Motion and object detection | Motion and object classes; some now take a rule in words (Google Home, Swann, UniFi's AI Key) |
| Explains the alert in words | Yes, with the frames that show it | With GenAI, a title and summary in its notifications | Scrypted: AI summaries. Blue Iris: not the focus, as far as we know | Many do now (Google, Ring, Arlo, Wyze), mostly on a paid plan |
| Feedback changes later alerts | 👍 / 👎 per scenario and camera, never past a floor, visible and reversible | Feedback trains its detectors (faces, classification, Frigate+), not what alerts | Not the focus, as far as we know | Mostly implicit: Ring learns a routine; Google's thumbs improve its model |
| Tool to measure alert quality on your clips | `vidette eval`, a replay of the alerts you rated, a dry run of a rule over past days | No metrics; Debug Replay (0.18) re-runs a clip through detection | None that we know of | UniFi previews a rule's matches over past events (counts, not accuracy) |
| Recording, live view, timeline | No. Use a recorder; Vidette keeps motion clips only for cameras without one | Yes, its core | Yes | Yes |
| Maturity | Development line, one test deployment | Mature, large community | Mature | Shipping products |
| Where it runs | Your machine; cloud model opt-in | Your machine | Your machine | Vendor app; cloud features vary by vendor |

This table describes each project as we understand it in November 2026, and they move
fast. One more belongs next to it: Agent DVR asks a vision model questions about each
picture and learns from Correct / Incorrect marks, per camera. The sources for every
cell, feature by feature, are in the [feature ledger](docs/launch/feature-ledger.md). If
a cell is wrong or out of date, [open an issue](https://github.com/baadev/vidette/issues)
and it gets fixed. Where both overlap (Frigate's GenAI summaries), `vidette eval` scores
Frigate's own output as a baseline (`frigate-genai`), so the comparison can be a number
on your clips.

## How it works

```mermaid
flowchart LR
    C[Cameras] --> F["Frigate
record · detect · review items"]
    C --> K["vidette collect
wake on motion · continuous"]
    K --> D[(Clip folder)]
    F -- "MQTT, HTTP" --> I[Incident]
    D --> I
    I --> P["Face check
opt-in, local"]
    P --> J{"Judge
your policy and its levels
local or cloud VLM, budgeted"}
    J -- "a level that wakes" --> T[["Telegram alert
frames · clip · why"]]
    J -- otherwise --> S["Kept, quiet
evening digest"]
    T -- "👍 / 👎 and a reason" --> L[Labelled clips]
    L --> E["vidette eval
precision · recall · false alarms/day · cost"]
    J -. same judge .-> E
```

- **The recorder does the cheap tiers** (motion, detection, tracking, zones). Vidette
  records nothing for Frigate's cameras; `vidette collect` exists only for cameras Frigate
  cannot use.
- **Vidette owns the expensive, rare tier**: one judgment per incident, against your
  policy, on a call budget.
- **The judge that runs at home is the one `vidette eval` scores**: same interface, same
  incident type, so offline numbers and live behaviour come from the same code path.

## Quickstart

You need [uv](https://docs.astral.sh/uv/) and a checkout of the `v0.2` branch.

### Without a camera, in five minutes

```bash
git clone -b v0.2 https://github.com/baadev/vidette && cd vidette/server
uv sync --locked
uv run vidette eval ../datasets/synthetic-sample
```

Precision, recall and false alarms per day for the four baselines on a five-entry
synthetic set. Its numbers mean nothing; it shows the format.

### Your own camera, without Frigate

> **Or from the web app:** its **Cameras** page can stand in for the address file and
> the `vidette collect` terminal below: it finds the camera, tests it and runs the
> recorder for you ([cameras in the web app](docs/cameras-in-the-app.md), 🚧 not yet
> run on a real camera). The steps below are the command-line path.

Also needed: ffmpeg, an RTSP camera, a vision model behind an OpenAI-compatible API (for
example `ollama pull qwen2.5vl:7b`), a Telegram bot from
[@BotFather](https://t.me/BotFather) and Node.js for the web app.

1. **The camera's address**, readable by you only:

   ```bash
   mkdir -p ~/.config/vidette
   printf '%s\n' 'rtsp://USER:PASSWORD@192.0.2.10:554/live0' > ~/.config/vidette/rtsp-url
   chmod 600 ~/.config/vidette/rtsp-url
   ```

2. **The bot's token and your chat id** ([how to find it](docs/telegram.md#set-up)) in
   `~/.config/vidette/telegram.env` (`chmod 600`):

   ```
   VIDETTE_TELEGRAM_BOT_TOKEN=<token from BotFather>
   VIDETTE_TELEGRAM_ALLOWED_CHATS=<your chat id>
   ```

3. **The service's config**, `~/.config/vidette/serve.yaml`:

   ```yaml
   storage:
     media_dir: ${HOME}/vidette-data/media
     database: ${HOME}/vidette-data/vidette.db

   clip_folders:
     - path: ${HOME}/vidette-data/porch      # the folder vidette collect fills

   understanding:
     vlm:
       backend: local                         # none | local | cloud
       local:
         base_url: http://localhost:11434/v1  # Ollama, llama.cpp, vLLM
         model: qwen2.5vl:7b

   policies:
     - name: home
       description: >-
         A private house. Wake us for people who try to get in; ignore people
         walking past, couriers who leave a parcel, cats and headlights.
       levels:
         critical:
           wake: always                       # even for people we know, even in quiet hours
           scenarios:
             door_attempt: someone pulls or tries the door handle, a window or the gate
         elevated:
           wake: unless_known                 # quiet when the face check knows everyone
           scenarios:
             person_at_house: a person who stops at the house and stays, with no errand
         none:
           wake: never                        # the vocabulary for the evening digest
           scenarios:
             passer_by: walks past without stopping or touching anything

   notifications:
     telegram:
       token: ${VIDETTE_TELEGRAM_BOT_TOKEN}
       allowed_chats: ${VIDETTE_TELEGRAM_ALLOWED_CHATS}
   ```

   `unless_known` needs [known people](docs/people.md); without them it wakes like
   `unless_quiet`, and `vidette validate` says so.

4. **Judge and alert** (from `vidette/server`):

   ```bash
   (cd ../web && npm ci && npm run build)
   uv run vidette telegram --config ~/.config/vidette/serve.yaml \
       --env-file ~/.config/vidette/telegram.env check
   VIDETTE_WEB_DIST="$PWD/../web/dist" uv run vidette serve --host 127.0.0.1 \
       --config ~/.config/vidette/serve.yaml --env-file ~/.config/vidette/telegram.env
   ```

   Open http://127.0.0.1:8642 and create the admin account.

5. **Record**, in a second terminal (a battery camera wakes on motion; add `--continuous`
   for one that streams all the time):

   ```bash
   uv run vidette collect ~/vidette-data/porch --camera porch --check
   uv run vidette collect ~/vidette-data/porch --camera porch --early 8s \
       --prune-oldest --max-size 15GB --serve-config ~/.config/vidette/serve.yaml
   ```

   Every clip it keeps reaches the judge within seconds; when the verdict's level wakes
   someone, the alert arrives in Telegram with its buttons. On a Mac, launchd templates
   for both processes are in [deploy/macos/](deploy/macos/).

### Next to Frigate

[docs/getting-started.md](docs/getting-started.md) and [docs/frigate.md](docs/frigate.md):
a `frigate:` section instead of `clip_folders:`, and compose builds the image from the
checkout.

## What it does today

The full list, the parts people asked for most first. Which of these are rare and which
are table stakes, with sources: [the feature ledger](docs/launch/feature-ledger.md).

### Telegram: alerts you can argue with

- **A built-in bot**, long polling only (no webhook, no open port), answering only the
  chats you allow ([docs/telegram.md](docs/telegram.md)).
- **An alert** is an album of up to three frames that show the subject (the sharpest moment
  of each face, then the frames the judge points at) and the part of the clip about it,
  with the camera, the time, what the judge saw and who the face check recognized.
- **👍 / 👎 / Who is it? / Not sure**: 👎 asks why (passed by, own car, ours, an animal,
  light, a stalled recording, …). Each answer is feedback on the event and a reviewed label
  in the clip's dataset; the buttons then shrink to one that takes the answer back.
- **Your answers change who is woken**: after four 👎 and no 👍 on one scenario of one
  camera, it wakes only when the judge is at least 90 % sure, then goes to the digest
  only; never a scenario of a `wake: always` level. Each step is said in one line with an
  Undo button, `/tuning` lists them, and one 👍 takes a step back
  ([docs/calibration.md](docs/calibration.md)).
- **Early alerts** from the first seconds of a recording, for levels that wake for anyone;
  the same message is updated when the whole clip has been judged.
- **Questions in plain words** ("where else was this person?", "send the other cameras"):
  a small tool-calling assistant answers from events, clips and identities, on the judge's
  local model by default. The same read-only tools are served over MCP at
  `POST /api/v1/mcp` ([docs/assistant.md](docs/assistant.md)).
- **An evening digest**, sent only when something needs a look; `/status` (including where
  the last alert's time went), `/quiet`, `/help`.

The bot speaks English by default and Russian with `notifications.telegram.language: ru`
(every phrase lives in one catalog per language). The judge's description, deep analysis
and the assistant's answers follow the same language unless `understanding.vlm.language`
says otherwise.

### Measuring it

- **`vidette eval`**: precision, recall and false alarms per day with 95 % intervals,
  abstentions by reason, measured cost and latency, for VLM judges side by side with four
  model-free baselines; or the verdicts a running service already gave, read from its
  database with no model call, over several datasets at once ([docs/eval.md](docs/eval.md)).
- **`vidette eval alerts`**: the alerts you rated in Telegram, each clip replayed through
  today's pipeline (pre-filter, face check, judge, routing) on a throw-away database: how
  many wrong alerts would still fire, and every right one that would not; `--opinions`
  scores the two judges' ways of deciding without a model call
  ([docs/eval.md](docs/eval.md#replaying-the-alerts-the-household-rated)).
- **`vidette policy dry-run`**: the last days' stored verdicts routed through a policy, as
  written or proposed, and calibration: what would have woken you, gone to the digest or
  stayed silent. Read-only, no model call
  ([docs/calibration.md](docs/calibration.md#dry-run-what-a-policy-would-have-done)).
- **Labels**: a model drafts them (`vidette label draft`); `/label` in the bot sends each
  draft as a short clip with the model's guess and six buttons, the next clip follows, and
  ↩️ corrects an answer within 48 hours. Contact sheets and replies such as `3 courier,
  7 alert, rest ok` work without the bot. A draft is not truth until someone reviews it
  ([docs/label.md](docs/label.md)).

### The judge: your policy, a vision model, levels

- **A policy in plain words**, optionally split into **levels** (say *critical*,
  *elevated*, *none*), each with named scenarios and a `wake` rule: `always`,
  `unless_quiet`, `unless_known` or `never`. The judge names one scenario; its level
  decides whether it is an alert and who is woken
  ([docs/telegram.md](docs/telegram.md#levels-who-wakes-for-what)).
- **Local or cloud**, your choice: one OpenAI-compatible client with a `local` backend
  (Ollama, llama.cpp, vLLM) and a `cloud` one (OpenAI, Gemini, OpenRouter or any compatible
  URL, or Claude through Anthropic's SDK), set in the config or switched on the System
  page, which asks before frames go to a vendor ([docs/vlm.md](docs/vlm.md)).
- **Or both, with a cap that asks** (🚧 new): the local model judges, only the clips with
  a person go to the cloud one, and the local model judges whenever the cloud gives no
  answer. With `mode: compare` both judge those clips and `decides` says whose alert goes
  out when they disagree; the first verdict stands, and the alert shows both opinions in
  one line. `max_usd_per_day` stops the cloud for the day, or, with `on_budget: ask`, the
  bot asks you whether to keep going or switch it off
  ([docs/cloud-judge.md](docs/cloud-judge.md)).
- **Evidence, not vibes**: the judge sees real frames where the picture changed, with
  their times and where the stream stalled, and names the frames that show its subject. A
  scenario that no frame shows is an abstention, not an alert. Daily call budgets,
  timeouts; no verdict means no alert.
- **The household's own vehicles** (🚧 new): describe your cars and where they stand;
  both judges say which one a person touches, opens or leans into, and anyone the face
  check did not recognise there is raised to the alerting scenario you chose
  ([docs/configuration.md](docs/configuration.md#household-vehicles)).
- **A second look**: the day's clips with people or vehicles get a slower look by the
  judge's model whenever its slot is free, mostly at night, never ahead of a live call;
  where it disagrees with the live verdict the clip becomes a labelling draft, and the
  evening digest quotes it ([docs/deep.md](docs/deep.md)).

### People, opt-in

- **Known people**: local face recognition (OpenCV's YuNet and SFace) for people who
  agreed to be enrolled; the judge is told who it saw, and an `unless_known` level stays
  in the digest when everyone in the clip is known ([docs/people.md](docs/people.md)).
- **The household for a cloud judge**, off by default: with `share_identities` the cloud
  judge hears the enrolled people's names and sees up to two of their enrolled face crops
  each, so one of the household on a far camera stops waking everyone
  ([docs/cloud-judge.md](docs/cloud-judge.md#when-the-household-shares-its-own-identities-opt-in)).
- **Anonymous identities**, off by default: every face found becomes a number ("stranger
  #12, 3rd time today") that is counted when it comes back, on any camera. Nobody is named
  unless you type a name. Mark one **familiar** (a neighbour, the postman: quiet like the
  household, while the critical level still wakes) or suspicious; merge, split, promote to
  a known person, and take any answer back. Unnamed identities are deleted after 30 days
  ([docs/people.md](docs/people.md#strangers-who-come-back)). These are biometric data of
  people who never agreed:
  [read this first](docs/people.md#privacy-and-the-law).

### Incidents across cameras

- **An alert names the other cameras**: events with a person on other cameras within
  minutes are linked (the same face; with the opt-in clothing cue, "probably the same
  person" only when the model agrees; otherwise only the time) and the same person's clip
  follows. After an alert every camera keeps everything for ten minutes
  ([docs/incidents.md](docs/incidents.md)).
- **The other cameras at that moment**, for any clip-folder event: what every camera
  recorded around it, approximate times for cameras whose video arrives late, and all of
  them as one mosaic video (ffmpeg only). On the web event card and under the alert
  ([docs/other-cameras.md](docs/other-cameras.md)).

### Where the clips come from

- **Frigate** (0.14 or newer): review items and tracked objects over MQTT; snapshots,
  frames and clips over its HTTP API, read-only. Vidette opens no camera connection
  ([docs/frigate.md](docs/frigate.md)).
- **Clip folders**: every new clip in a folder becomes an incident, so the pipeline runs
  without Frigate ([docs/clip-folders.md](docs/clip-folders.md)).
- **`vidette collect`** fills such a folder from an RTSP camera that Frigate cannot use
  ([docs/collect.md](docs/collect.md)):
  - **wake on motion** (the default): waits for a battery camera's stream and keeps each
    wake period as a clip with key frames and a JSON sidecar; `--base-station` for a
    camera behind a base station that answers 404 while the camera sleeps;
  - **`--continuous`**: for a camera that streams all the time, a bounded ring and a
    motion gate cut a clip with pre-roll around each motion; `--rotate` for a camera
    mounted on its side;
  - **`--early 8s`**: the first seconds of a recording go to the judge while the camera
    still records;
  - **`--prune-oldest`**: makes room under the folder's cap by deleting the oldest clips
    nothing needs, instead of stopping the camera.
  - **`--ring-dir`**: the ring on a RAM disk, so the SSD sees only the clips kept.
- **`vidette archive`** copies the clips at night, encrypted on this machine, to another
  machine or disk you own, and keeps them for days there; `/vacation` in the bot keeps
  everything until you are back ([docs/archive.md](docs/archive.md)).

  Hard caps on the folder and on free disk; the camera's URL is read from a file or the
  environment, never from the command line, and never printed.

### Smaller things

- **A pre-filter before the model** (opt-in): a small object detector on this machine
  looks at every clip first. Clips with people or moving vehicles are judged first, clips
  where something moved but nobody was seen only while the model is idle, and clips with
  nobody in them and only light or the usual movement are not judged at all, with the
  reason kept. Nothing is skipped without the detector having looked
  ([docs/prefilter.md](docs/prefilter.md)).
- **The camera's own detector as evidence** (🚧 new, off by default): a Reolink camera's
  onboard person and animal detection is kept with each clip; turned on for a camera, a
  clip in which it saw a person is judged first, and one in which it saw only an animal
  (and the pre-filter nobody) is not judged ([docs/camera-ai.md](docs/camera-ai.md)).
- **`vidette camera setup-reolink`**: turns on RTSP and ONVIF, sweeps a varifocal
  camera's focus over the region you name and keeps the sharpest position, writes the
  stream files and prints the collector command
  ([docs/camera-ai.md](docs/camera-ai.md#setting-up-a-new-reolink-camera)).
- **Other destinations** for confirmed events: signed webhooks, Apprise (100+ services),
  web push, and MQTT with Home Assistant discovery
  ([docs/events-and-automations.md](docs/events-and-automations.md)).

### The web app

Events (with the other cameras and answers about faces), Cameras (add one, see how each
is doing), People and Identities, and System (sources, the judge switch, the day's
budget). An account is created on first start; there are no default credentials.

<div align="center">
<img src="docs/assets/eval-report.svg" width="820" alt="A drawn terminal with the vidette eval report format on the five-entry synthetic sample set">
</div>

## Feature status

Legend: ✅ works on `v0.2` · 🚧 in progress · 📐 designed · 🔭 exploring. Details and
everything else: [ROADMAP.md](ROADMAP.md).

| Capability | Status |
|---|---|
| Frigate source: reviews and tracked objects over MQTT; snapshots, frames and clips over HTTP | ✅ tested on recorded-format fixtures |
| Clip folders as an incident source; `vidette collect` (wake on motion, `--continuous`, `--base-station`, `--rotate`, `--early`, `--prune-oldest`) | ✅ tested with fake RTSP cameras; running on real cameras |
| VLM judge, local or cloud, policies with levels, evidence frames, budgets; Off / Local / Cloud on the System page | ✅ tested with a fake model; running live on a local model; not measured yet |
| Telegram bot: alerts with the subject's frames and the clip, 👍 / 👎 with reasons as labels, early alerts, evening digest, `/status` `/quiet` | 🚧 tested against a fake Telegram API; running live |
| Questions in plain words to the bot; read-only MCP tools | 🚧 tested against fakes; slow on a shared model |
| Incidents across cameras: links in the alert, incident mode, the other cameras at an event's moment, one mosaic video | 🚧 clip folders only; the on-screen clock is not read |
| Known people (opt-in) | 🚧 small faces on security cameras are often unreadable |
| Anonymous identities with familiar and suspicious marks (opt-in, off by default) | 🚧 no accuracy figure; thresholds from one deployment |
| `vidette label`: model drafts, phone contact sheets, replies by number | ✅ |
| `/label` in the bot: drafts reviewed one clip at a time, ↩️ to correct an answer within 48 h | 🚧 tested against a fake Telegram API; running on a test deployment |
| `vidette eval`: baselines, VLM judges side by side, intervals, cost; stored live and deep verdicts, several datasets, per day; `vidette eval alerts` replays the alerts you rated | ✅ |
| Cloud judge for the clips with people with the local model as fallback; two judges (`mode: compare`, `decides`); a daily cap that asks (`on_budget: ask`) | 🚧 tested with stub clients and a fake Bot API; on a test deployment since 2026-11-20, not measured |
| Opt-in `share_identities` for a cloud judge; the household's own vehicles | 🚧 tested with a stub client; effect not measured |
| Deep analysis: a second look at the day's clips while the model's slot is free | 🚧 running on a test deployment; not measured against the live judge |
| Signed webhooks, Apprise (100+ services), web push, MQTT + Home Assistant discovery | ✅ on confirmed events only |
| The bot in English (default) or Russian (`language: ru`), one catalog per language | ✅ tested in both languages |
| A plain-language policy shown back as an inspectable spec | 📐 levels are written by hand |
| Dry run of a policy over past events, Frigate and clip folders alike, with calibration | ✅ read-only over the stored verdicts |
| Calibration from 👍 / 👎, never past the floor of critical scenarios | ✅ tested against fakes; replayed over a test deployment |
| Pre-filter before the live judge: now / later / skip from a local detector and the clip's motion, never a skip without a detector check | 🚧 replayed over a test deployment's stored events; running live there |
| A camera's own detector (Reolink) as evidence for the pre-filter | 🚧 off by default; no measured effect yet |
| `vidette camera setup-reolink`: RTSP and ONVIF on, focus sweep, stream files | ✅ used on a test deployment's cameras |
| Cameras added from the web app: find, log in, test with a live snapshot, name, save; the server runs and supervises the recorder | 🚧 merged 2026-11-20; tested against a fake RTSP camera, not yet a real one ([docs](docs/cameras-in-the-app.md)) |
| Camera health page and first-run setup checklist | 🚧 merged 2026-11-20 |
| Published accuracy on a labelled set of real clips | 🚧 first numbers on a test deployment (32 reviewed clips, 3 positives) |
| v0.2.0 release with its own images | 📐 |

## Roadmap

The short version; [ROADMAP.md](ROADMAP.md) is the source of truth and is updated in the
same change as the code. We promise sequence, not dates.

- **Now, `v0.2`:** the judge, policies with levels, Telegram alerts with feedback and
  calibration, `vidette eval` and the replay of rated alerts, a cloud judge for the clips
  with people with a cap that asks, incidents across cameras, the assistant, known
  people, cameras added from the web app. Built and running on a test deployment; mostly
  🚧 because little of it is measured yet.
- **Next:** alert rules and the Telegram connection in the web app; a labelled set of
  real clips from good cameras, large enough for a recall figure; the v0.2.0 release with
  its own images.
- **Designed:** a plain-language policy shown back as an inspectable spec; a Home
  Assistant sensor over MQTT.
- **Exploring:** more incident sources (Scrypted, Home Assistant camera events), a Home
  Assistant add-on, contributing the policy layer upstream to Frigate if it fits there.
- **Out of scope:** a full NVR (live view, timeline, export), which a recorder such as
  Frigate already does well, and naming people nobody enrolled.

## The privacy promise

- **Local-first.** Clips stay in Frigate or your clip folder; the judge runs on your
  network unless you choose a cloud backend, which needs its own config section, a
  confirmation on the System page, and receives a few still frames per incident, never
  streams.
- **You choose every destination.** Telegram is a cloud service: an alert's frames, its
  clip and the judge's description pass through it, to the chats you allowed. Names of
  recognized people go there only with `names: true`. Face crops, embeddings and reference
  photos never leave your machine, with one opt-in exception: `share_identities`, off by
  default, sends a cloud judge the enrolled household's names and a few of their enrolled
  face crops (and, if you listed them, your own vehicles' plates and photos)
  ([cloud-judge.md](docs/cloud-judge.md#what-leaves-the-house)).
- **Zero telemetry.** No accounts, no phone-home, no paywalled features.
- **Behaviour, not identity.** Vidette judges what is happening, not who someone is. The
  exceptions are opt-in: [known people](docs/people.md), recognized on your machine, only
  among people who agreed to be enrolled; and, off by default,
  [anonymous identities](docs/people.md#strangers-who-come-back): unknown faces counted as
  numbers, never named from any source, kept on your machine for 30 days unless you mark
  them. No age, gender or skin colour is used to match or flag anyone; clothing colours
  only with the opt-in `incident.look`, to say "probably the same person" next to an alert
  ([incidents](docs/incidents.md)), never to flag anyone.

Threat model and hardening: [security-model.md](docs/architecture/security-model.md).

## Standing on giants

[Frigate](https://github.com/blakeblackshear/frigate) (detection, recording, review items),
[FFmpeg](https://ffmpeg.org) (every clip `vidette collect` keeps),
[OpenCV](https://github.com/opencv/opencv_zoo) (YuNet and SFace, for opt-in faces),
[Ollama](https://ollama.com) and [llama.cpp](https://github.com/ggml-org/llama.cpp) (local
judges), [Apprise](https://github.com/caronc/apprise) (100+ notification services),
[SQLite](https://sqlite.org), [FastAPI](https://fastapi.tiangolo.com).

## FAQ

**Do I need Frigate?** No. A folder of finished clips works as a source too
([clip-folders.md](docs/clip-folders.md)), filled by `vidette collect` or by a camera that
uploads its motion clips. For cameras that stream all the time, Frigate is still the better
recorder and detector.

**My camera runs on a battery.** It cannot feed Frigate continuously.
[`vidette collect`](docs/collect.md) records its wake periods over RTSP into a clip folder,
which Vidette judges live and [`vidette label`](docs/label.md) turns into a labelled set
for `vidette eval`. Behind a base station that answers 404 while the camera sleeps (a Eufy
HomeBase, for one) add `--base-station`.

**What does the judge need?** A vision model behind an OpenAI-compatible API: a local one
(Ollama, llama.cpp, vLLM) on a machine with a GPU or Apple silicon, or a cloud API you opt
into. Vidette itself is one small Python process. On a busy shared 27B model a verdict took
51 to 115 s ([measured](docs/telegram.md#measured-in-testing)); early alerts and a model of
its own are how alerts get faster.

**Frigate 0.17+ already writes GenAI summaries. Why this?** Those summaries describe and
rate; they do not decide whether your phone buzzes under a rule you wrote, and they come
without error rates. `vidette eval` scores Frigate's summaries as a baseline
(`frigate-genai`), so the comparison is on the table, not in an adjective.

**Is "intent recognition" real?** It is a probabilistic judgment from behaviour (approached,
lingered, tried the handle), and it will make mistakes. That is why the measuring tool came
first, and why every alert asks whether it was right. More: [FAQ](docs/faq.md).

## Contributing and contact

The most useful contribution right now is a labelled clip set you are allowed to share
(synthetic, staged or public domain; never footage of people who did not agree), or a
recorded Frigate session from `vidette frigate tail --record` that Vidette fails to parse.
Code: [CONTRIBUTING.md](CONTRIBUTING.md). Security reports: [SECURITY.md](SECURITY.md).

- Issues and discussions: [github.com/baadev/vidette](https://github.com/baadev/vidette)
- Email: **alex@baadev.com**

## License

[Apache-2.0](LICENSE) © 2026 Alexander Belov and Vidette contributors.
Camera and NVR trademarks belong to their owners; Vidette is not affiliated with Frigate or
any camera vendor.
