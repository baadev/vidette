# Roadmap

This file is the single source of truth for **what exists, what is being built, and what is
designed but not started**. It is updated in the same change as the code it describes.

**Legend**, used consistently across the repo:

| Mark | Meaning |
|---|---|
| ✅ shipped | Merged on the line it names, tested, documented. You can use it today. |
| 🚧 in progress | Actively being built. |
| 📐 designed | Specification published (docs/ADR), code not started. |
| 🔭 exploring | Direction we believe in; no committed design yet. |
| ❌ out of scope | Deliberately not planned, with a reason. |

We promise **sequence, not dates**, with one exception: the two-week plan below, which the
maintainer set for himself on 2026-11-14.

---

## The turn (2026-11-14)

v0.1 built an NVR: recording, live view, a detection cascade, ONVIF. Frigate already does all
of that, better and on more hardware. The differentiator, plain-language policies judged by
a VLM, had no code, and nothing measured whether alerts were any good. Direction since then:
**Vidette is an intent layer on top of Frigate**
([ADR-0009](docs/architecture/adr/0009-intent-layer-over-frigate.md)). The NVR is frozen at
tag `nvr-core` (= v0.1.3); its inventory is at the bottom of this file.

## v0.2: intent layer over Frigate *(current, branch `v0.2`)*

**Done when:** one service in compose next to a working Frigate; a policy written in plain
words decides which review items notify; `vidette eval` reports its precision, recall,
false alarms per day and VLM cost on a labelled set of real clips; the README carries those
numbers with the set's size, and nothing better than them.

### Week 1: foundation and the meter

| Item | Status |
|---|---|
| Freeze the NVR core (tag `nvr-core`, deleted on `v0.2`), ADR-0009 | ✅ |
| CI from a lockfile (`uv.lock`, `uv sync --locked`), node24 actions; ruff, mypy strict, pytest green | ✅ locally (Python 3.12 and 3.13) and on GitHub |
| Frigate source: reviews, tracked objects, availability over MQTT; typed, lenient, filterable | ✅ |
| Frigate HTTP client: review items, snapshots, recording frames, clips | ✅ |
| Fixtures in recorded format + `vidette frigate check / tail --record / replay` | ✅ fixtures hand-built from Frigate 0.18 docs; real captures pending |
| Incidents become `observed` events (snapshot, clip, Frigate's severity and summary); never notify | ✅ |
| Judge interface + model-free baselines (`always`, `never`, `frigate-severity`, `frigate-genai`) | ✅ |
| `vidette eval`: dataset format, Wilson intervals, per-day rates, cost projection, `--scaffold` | ✅ |
| Labelled set of 30 to 50 real clips (passer-by, courier, door handle, lingering, cat, headlights, night noise) | 🚧 being collected by `vidette collect`; synthetic 5-entry sample ships as a format demo |
| `vidette collect`: wake periods of a battery camera become dataset clips (gentle wait loop, clean stops, hard disk caps, launchd template) | ✅ tested against a fake RTSP camera; run against real battery cameras |
| `vidette collect --continuous`: a bounded ring and a motion gate cut clips with pre-roll from a streaming camera; `--rotate`, `--base-station` ([ADR-0011](docs/architecture/adr/0011-continuous-collect.md)) | ✅ tested against a fake continuous camera; run against a real camera ([measured](docs/collect.md#measured-on-a-real-camera)) |
| `vidette collect --prune-oldest`: the oldest clips nothing needs make room under the folder cap, however young (a new clip beats an old one nobody needs, ADR-0031); labels, alerts and marks, the other cameras of an alert and the last hour are kept; clips with faces keep their video within a quarter of the cap, then key frames and report; a lost clip is a WARNING and a count in `/status` ([docs](docs/collect.md#pruning-the-oldest-clips---prune-oldest)) | ✅ tested on temporary datasets against the real database schemas; running on three cameras of a test deployment |
| `vidette collect --ring-dir`: the ring and the clips being cut on a RAM disk, so the SSD sees only kept clips; a missing RAM disk is waited for, replaced by a ring in the dataset with a warning, and taken back when it appears; `deploy/macos/vidette-ramdisk.sh` and its launchd job ([docs](docs/collect.md#the-ring-in-ram---ring-dir), [ADR-0035](docs/architecture/adr/0035-rings-in-ram-an-encrypted-archive-and-vacation.md)) | 🚧 tested with a fake camera and temporary folders; on a test deployment the RAM disk took about 9.5 GB an hour of writes off the SSD |
| `vidette archive`: each clip encrypted here with age and copied at night, at a capped rate, to an SSH host or a folder; verified by SHA-256 there before it counts; `keep_days` and `max_size` there, opt-in `keep_local` here (only verified, unneeded clips); restore; imports (`put`, read back before `--delete`); vacation mode (`/vacation`) keeps everything and copies hourly; early runs by day when a folder nears its cap or its disk its floor, making room with copies only ([ADR-0039](docs/architecture/adr/0039-archive-before-the-folder-is-full.md)); a verified copy older than `keep_local` lets a clip kept only near an alert (or the video of one kept for faces) go here, and the bot reads gone clips back from the archive when asked ([ADR-0040](docs/architecture/adr/0040-a-copy-lets-a-clip-near-an-alert-go.md)); both in `/status` ([docs/archive.md](docs/archive.md)) | 🚧 tested against a folder target and a fake SSH host; first run against a real SSH host on a test deployment; early runs live on a test deployment since 22.11 |
| Clip folders as an incident source: the pipeline without Frigate ([ADR-0010](docs/architecture/adr/0010-clip-folders.md)) | ✅ |

### Week 2: the differentiator

| Item | Status |
|---|---|
| VLM judge: frame selection, structured JSON verdict, abstention, daily call budget, pace, timeouts, latency and cost; one client for OpenAI-compatible APIs with a `local` (Ollama) and a `cloud` (OpenAI, Gemini, OpenRouter, custom) backend ([docs/vlm.md](docs/vlm.md)) | ✅ tested on a fake OpenAI-compatible server; running live on a local model on a test deployment; not measured yet |
| `vidette eval` compares judges side by side, VLM included: precision, recall, false alarms/day, abstentions by reason, measured cost and latency | ✅ |
| Claude as a cloud backend through Anthropic's SDK (`vidette[anthropic]`), and "local filters, cloud judges candidates": clips with a person to the cloud, the rest to the local model, local fallback when the cloud gives no answer ([docs/cloud-judge.md](docs/cloud-judge.md), ADR-0026) | 🚧 tested with a stub client; not yet run with a real key or measured on real footage |
| Two judges: `mode: compare` (both judge clips with people, the local model as a second opinion never waited for) and `decides: either / cloud / local`; both opinions on the alert, in /status and in `vidette eval alerts --opinions` ([docs/cloud-judge.md](docs/cloud-judge.md#modes-and-who-decides), ADR-0027) | 🚧 tested with scripted judges; no week of real opinions yet |
| Opt-in `share_identities`: the cloud judge hears the enrolled household's names and sees up to 2 of their enrolled face crops each, 6 in all (docs/cloud-judge.md, ADR-0029) | 🚧 tested with a stub client; effect on "one of ours" alerts not yet measured |
| The household's own vehicles (`understanding.household.vehicles`): both judges know them on their cameras and say which one a person is at; a policy's `household_vehicles` rule makes anyone the face check did not recognise at them the alerting scenario, the recognised household its ordinary one; plates and photos to a cloud judge only with `share_identities` ([docs/configuration.md](docs/configuration.md#household-vehicles), ADR-0032) | 🚧 tested with a stub client; no week of real footage yet |
| The cloud's daily cap can ask instead of stopping (`on_budget: ask`): one Telegram question a day, keep going or switch the paid model off, a safety stop at 3x the cap ([docs/cloud-judge.md](docs/cloud-judge.md#when-the-days-cap-is-reached), ADR-0028) | 🚧 tested with stub clients and a fake Bot API |
| Machine drafts in `labels.yaml` are not truth until reviewed (`status: draft`); reports count accepted-unchanged drafts | ✅ |
| `vidette label draft / sheets / apply`: VLM drafts from the set's vocabulary, PNG contact sheets for a phone, replies by number in Russian or English ([docs/label.md](docs/label.md)) | ✅ tested with a fake model; used with a local model on real clips |
| `/label` in the Telegram bot: drafts reviewed one clip at a time (a 15 s H.264 video, the model's guess, six buttons), each answer a reviewed label, the next clip follows; ↩️ corrects an answer once, for 48 h; optional daily offer, never at night ([docs/label.md](docs/label.md#in-telegram-one-clip-at-a-time)) | 🚧 tested against a fake Telegram API with real video; running live on a test deployment |
| `devices:` in `labels.yaml`: the hardware behind each camera and since when, picture quality (`weak` / `good` / `unknown`), replaced cameras kept but not reviewed; `--quality` / `--device` in `vidette eval`, `eval alerts`, `label queue` ([docs/label.md](docs/label.md#cameras-what-recorded-each-clip)) | ✅ tested on temporary datasets; declared on a test deployment |
| Known people: local face recognition (YuNet + SFace, opt-in extra), one line of facts for the judge, `known_people: quiet` on a policy (an alert of any level goes to the digest when the face check is sure only the household is there, [ADR-0037](docs/architecture/adr/0037-only-the-household-in-view.md)), People page, confirmations from the event card, `vidette people` and contact-sheet replies ([docs/people.md](docs/people.md), [ADR-0012](docs/architecture/adr/0012-known-people.md)) | 🚧 works end to end with a fake engine in tests and on real clips; no accuracy figure yet; encryption at rest not done |
| One person, one identity per clip: faces put on the person detector's tracks, a person recognised in one frame is that person in all of them, a face too small to recognise again starts no identity, the alert counts strangers as people in one line, `vidette people identities tidy` ([ADR-0034](docs/architecture/adr/0034-one-person-one-identity-per-clip.md)) | 🚧 tested on synthetic tracks; one real clip checked again (two people recognised, 47 more faces followed, no stranger); no accuracy figure |
| Anonymous identities (opt-in `people.track_unknown`): a person whose face is readable and big enough gets one (ADR-0034), counted when they come back, never named; the sharpest moment of each face; answers that can be taken back; familiar people quiet like the household; recurrence facts for the judge, a `recurrence` rule that raises a policy's level, an Identities view (suggested duplicates, bulk merge, move a sighting, promote and take back), «Кто это?» and «незнакомец №12, 3-й раз» in Telegram, 30-day retention, `vidette people identities backfill` ([docs/people.md](docs/people.md#strangers-who-come-back), [ADR-0014](docs/architecture/adr/0014-anonymous-identities.md), [ADR-0016](docs/architecture/adr/0016-every-face-reversible-decisions.md)) | 🚧 tested with a fake engine; backfilled over real clips; thresholds from those clips, no accuracy figure |
| Policy levels: scenarios grouped by severity, each level with a `wake` rule (always, unless quiet, unless only known people, never); the judge names a scenario ([docs/telegram.md](docs/telegram.md#levels-who-wakes-for-what), [ADR-0013](docs/architecture/adr/0013-telegram-bot.md)) | 🚧 tested with a fake model; running live; not measured by `vidette eval` yet |
| Policy in plain words → inspectable `PolicySpec` shown back to the person | 📐 (levels are written by hand; no compiler) |
| Identity merge pass: identities that are certainly one person (the same moment on one camera, or clear faces that match unambiguously) joined after the fact, never across a person's decisions, every merge audited and reversible, `vidette people merge`, run by serve after new sightings ([ADR-0018](docs/architecture/adr/0018-identity-merge-pass.md)) | 🚧 tested with fake faces; run on a real store (572 → 565); thresholds from that store's score distribution, no accuracy figure |
| Deep analysis: a second look at the day's clips with people or vehicles by the judge's model (look at up to 8 frames, then decide from the description), next to the live verdict; disputes become review drafts; the evening digest quotes it; one shared slot with live calls first, `/slots` back-off, a pause while the server cannot be reached, night window, daily cap, persistent queue ([docs/deep.md](docs/deep.md), [ADR-0019](docs/architecture/adr/0019-deep-analysis.md)) | 🚧 tested against a fake model server; run on a test deployment; not measured against the live judge |
| Pre-filter before the live judge: a local object detector (YOLOX-S through OpenCV, opt-in) and the clip's own motion facts put every clip in *now* (people first, then moving vehicles), *later* (only while the model is idle) or *skip* (nobody there: light, tiny or the usual movement); nothing skipped without a detector check; the reason kept on the event; deep analysis ranks by it; `vidette triage check / replay`, `vidette eval --judge triage`, dry-run counts ([docs/prefilter.md](docs/prefilter.md), [ADR-0021](docs/architecture/adr/0021-pre-filter-before-the-judge.md)) | 🚧 tested with a fake detector and real clips; replayed over a test deployment's stored events, none of the known alerts, waking verdicts or readable faces skipped, clips with a person reached 93 to 98 % in a simulation of the queue (40 to 50 % before) ([measured](docs/prefilter.md#measured-on-a-test-deployment)); running live on a test deployment |
| Incidents across cameras: an alert's links to the other cameras' events (by face; by clothing colours, opt-in, only between two sure people and with the judge's model agreeing, [ADR-0023](docs/architecture/adr/0023-same-person-by-look-needs-a-person-and-a-second-opinion.md); else only the time), one line and the same person's clip in the alert, kept on the events, shown in the web app and the digest; incident mode after an alert (every camera keeps everything, the pre-filter skips nothing); long clips with a person judged in windows around the person; woken streams never dropped by the collector ([docs/incidents.md](docs/incidents.md), [ADR-0022](docs/architecture/adr/0022-incidents-across-cameras.md)) | 🚧 tested with fakes and real clips; a test deployment's missed 81 s clip became a critical alert on a re-judge; running live on a test deployment |
| Verdicts move events from `observed` to `confirmed` / `dismissed`; only confirmed ones notify (verdict worker: recent closed incidents only, one at a time, sensitivity as a confidence floor) | ✅ tested with a fake model |
| Backend switch Off / Local / Cloud on the System page, stored, with where the frames go and today's usage; Cloud asks before it is stored | ✅ |
| Dry run: replay the last N days of stored verdicts (Frigate review items and clip-folder clips) through the current or a proposed policy and calibration, per day and per scenario: what would have woken, gone to the digest, stayed silent ("this is what would have fired"); read-only, no model call (`vidette policy dry-run`, [docs/calibration.md](docs/calibration.md#dry-run-what-a-policy-would-have-done)) | ✅ tested on temporary databases; run on a test deployment's last week |
| Telegram bot in English (default) or Russian (`language: ru`), every phrase in one catalog per language: alerts with frames, clip and the verdict's reason; 👍/👎 (with a reason), "This is …", "?" become feedback and reviewed dataset labels, one button per answer that takes it back; the album shows the subject; the day's digest in the evening when something needs a look; `/status` `/live` `/quiet`; `/test`, 15 or 60 minutes when the household counts as strangers so a staged test wakes, its alerts kept out of the numbers ([docs/telegram.md](docs/telegram.md), [ADR-0013](docs/architecture/adr/0013-telegram-bot.md), [ADR-0017](docs/architecture/adr/0017-subject-frames-other-cameras-and-questions.md)) | 🚧 tested against a fake Telegram API; running live on a test deployment |
| The other cameras at an event's moment: every clip around it on every clip-folder camera, the same person only by face, approximate time for cameras whose video arrives late, one mosaic video; in the event card and «📹 Другие камеры» ([docs/other-cameras.md](docs/other-cameras.md), [ADR-0017](docs/architecture/adr/0017-subject-frames-other-cameras-and-questions.md)) | 🚧 tested; stitched on real clips of a test deployment; Frigate events have no neighbours yet; the on-screen clock is not read (📐) |
| Sound and the whole stay: clips keep the camera's sound (copied, never re-encoded in the collector); «полное видео» sends one continuous video of the whole time a person was in view, the alert camera's person events chained within 60 s, other cameras only by face, 1080 p for one camera, parts under 49 MB ([docs/other-cameras.md](docs/other-cameras.md#the-whole-stay), [ADR-0046](docs/architecture/adr/0046-sound-and-the-whole-stay.md)) | 🚧 tested with synthetic clips; running on three cameras of a test deployment |
| The alarm from the bot: siren and spotlight of every alarm camera on after a confirmation, until ⏹; reminders, the state through restarts, who and when kept ([docs/telegram.md](docs/telegram.md#the-alarm), [ADR-0047](docs/architecture/adr/0047-the-alarm-from-the-bot.md)) | 🚧 tested with stub cameras and the bot's fake Telegram; the cameras' abilities read live; never switched during development |
| Incident mode keeps the minute before the alert out of the rings (`record_from`, `incident.keep_before`), so a stay has no hole at its start ([docs/incidents.md](docs/incidents.md#incident-mode), [ADR-0048](docs/architecture/adr/0048-incident-mode-keeps-the-minute-before.md)) | 🚧 tested with pure spans and the incident service; running on three cameras of a test deployment |
| The presence watch: after a clip with a person, the camera's ring is looked at every 15 s where they stopped (the pre-filter's detector on a square around the place); while they stay, the collector keeps the ring as clips and a stay of a minute is judged once (again at most every 5 min), told how long they stood; a time with no clip is said as "no clip", never "nothing there" ([docs/presence.md](docs/presence.md), [ADR-0051](docs/architecture/adr/0051-a-person-standing-still-is-watched-from-the-ring.md)) | 🚧 tested against a fake ring and a fake camera, and on the detections of two real clips; off by default, not switched on anywhere yet |
| Questions in plain words to the bot (tools over events, clips and identities; the local model by default, quick answers for the commonest), and the same read-only tools over MCP ([docs/assistant.md](docs/assistant.md)) | 🚧 tested against fakes; run against the real local model; answers take minutes on a shared model |
| Claude answers the chat (anthropic preset, native tool use, the judge's daily cap, the local model when it cannot), `/chat` to choose who answers ([docs/assistant.md](docs/assistant.md#claude-the-anthropic-preset), [ADR-0044](docs/architecture/adr/0044-claude-answers-the-chat.md)) | 🚧 tested against a stub of Anthropic's SDK; not run against Claude yet |
| HA sensor via MQTT | 📐 (delivery plumbing ✅) |
| `vidette eval` on what a running service said: `stored-live` / `stored-deep` / `stored-best` from its database (no model call), a service's policy as ground truth (`--policy-from-config`), several datasets as one, false alarms and misses per day ([docs/eval.md](docs/eval.md#scoring-what-the-service-already-said)) | ✅ tested on temporary databases; run on a test deployment |
| First published numbers: `vidette eval` on the real set, VLM judge vs the baselines | 🚧 first numbers on a test deployment's reviewed set, 32 clips with 3 positives ([docs/eval.md](docs/eval.md#first-numbers-on-a-test-deployment)); too few positives for a recall figure |
| Release v0.2.0 with its own images (v0.1.x images untouched) | 📐 |

## Product polish *(built on `product-polish`, merged into `v0.2` on 2026-11-20)*

The plan and its order: [docs/product-plan.md](docs/product-plan.md).

| Item | Status |
|---|---|
| Cameras added from the web app: found on the home network (port check, ONVIF question, a never-touch list), login tested with a live picture, named, saved; the server runs one `vidette collect` per camera and restarts it; the folder joins the clip folders at runtime ([docs](docs/cameras-in-the-app.md), [ADR-0025](docs/architecture/adr/0025-cameras-managed-from-the-web-app.md)) | 🚧 tested against a fake RTSP camera; run end to end on a synthetic camera; no real camera yet; not in the Docker image (no ffmpeg) |
| Camera health: state, last clip, picture size and frame rate, disk, the model's time per clip, problems as codes the app words with one thing to do; empty, loading, error and offline states | 🚧 tested on temporary folders; seen on a synthetic camera |
| Setup checklist (`GET /api/v1/setup`) on first run and "who gets the alerts" on the System page; two steps still point at the config file | 🚧 tested |
| Web app in English and Russian: navigation, Cameras, the checklist and the Events page's frame; the event card, People and most of System are still English only | 🚧 |
| Alert rules and Telegram recipients edited in the app | 📐 |

## Later

| Item | Status |
|---|---|
| Calibration: 👍/👎 move a scenario on a camera a step quieter (a confidence bar, then the digest) or back, never past the floor of critical scenarios; said in one line with Undo, `/tuning`, the System page, `vidette policy calibration` ([docs/calibration.md](docs/calibration.md), [ADR-0020](docs/architecture/adr/0020-calibration-from-marks.md)) | ✅ tested against a fake Telegram API and a temporary database; replayed over a test deployment's last week with `vidette policy dry-run` |
| Useful or not: 👍 useful / 👎 not useful with one reason (wrong description, right but not needed, ours, animal, passers-by, other), correctness still derived for eval, ↩️ correct; the useful rate by camera, scenario and time of day in `/status` and `vidette eval alerts`; opt-in examples of useful and not-needed alerts for both judges, which may only send an alert to the digest and never a protected one (critical, a stranger at night, raised); digest-only rules proposed in Telegram and written to the config only on Apply, backed up, with Undo ([docs/telegram.md](docs/telegram.md#what-the-ratings-teach), [ADR-0033](docs/architecture/adr/0033-useful-or-not-and-what-it-teaches.md)) | 🚧 tested against a fake Telegram API and a fake model API; the examples' effect is not measured on any dataset yet |
| Geometry from Frigate's tracked objects (approached, lingered, touched) as a cheap pre-filter before the VLM | 🔭 |
| Snapshot and clip cache pruning in `media_dir` | 📐 |
| Frigate's authenticated port (8971) | 🔭 |
| Other incident sources (Scrypted, Home Assistant camera events); clip folders shipped ([ADR-0010](docs/architecture/adr/0010-clip-folders.md)) | 🔭 |
| Home Assistant add-on packaging | 🔭 |
| Contribute the policy layer upstream to Frigate, if it fits there | 🔭 |

## Out of scope on this line

| Item | Why |
|---|---|
| Recording, live view, timeline, export | Frigate does it ([ADR-0009](docs/architecture/adr/0009-intent-layer-over-frigate.md)) |
| Own detector, tracker, motion gate | Frigate does it |
| Camera adapters (RTSP, ONVIF, Eufy) | Frigate and go2rtc do it |
| Semantic search over events | Frigate does it (0.14+) |
| Face recognition for cameras under Frigate | Frigate does it (0.16+); Vidette may use its sub-labels. For clip folders, known people ([ADR-0012](docs/architecture/adr/0012-known-people.md)) |
| Naming people nobody enrolled | Never: an unknown face is at most a number a household counts locally ([ADR-0014](docs/architecture/adr/0014-anonymous-identities.md)); no name from any source, no third-party identity data, no appearance attributes ([principles](docs/project/principles.md)) |

---

## Frozen at tag `nvr-core` (v0.1.3)

Shipped on v0.1 and kept intact at the tag, not maintained on `v0.2`: go2rtc lifecycle
management and keep-warm holders; RTSP adapter and ONVIF discovery (beta); codec-copy fMP4
recorder with SQLite index; retention classes and watermark cleanup; live wall (WebRTC/MSE);
timeline with scrub previews; range export; motion gate, YOLOX-tiny detector (ONNX Runtime),
IoU tracker with zone semantics and passer-by suppression; managed cameras and zone editor in
the UI; first-run camera wizard. Field notes from that line (Eufy single-client RTSP,
battery cameras) stay in [docs/cameras/eufy.md](docs/cameras/eufy.md). Never done there: the
N100 reference run and the 7-day soak.

## How to influence this roadmap

- **Design feedback**: an issue, or a comment on any ADR in
  [docs/architecture/adr](docs/architecture/adr/).
- **A clip set or a Frigate recording that breaks the parser**: the two most useful things
  anyone can send right now.
- **Anything else**: issues, or alex@baadev.com.
