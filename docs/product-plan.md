# Product plan: from a project to a product

Written 2026-11-20 on the `product-polish` line. The question: what does a person who is
not a developer hit between "I bought a camera" and "it tells me when something is
wrong", and what makes Vidette feel like someone's project instead of a product?

## What the audit found

| Area | Today | Why it reads as a project |
|---|---|---|
| Install | clone, `uv sync`, build the web app, write YAML, write a service file | no installer, no released v0.2 image; the Docker image cannot record (no ffmpeg) |
| Adding a camera | a URL file, a launchd unit per camera, a `clip_folders` entry, a restart | terminal only; nothing shows whether a recorder is alive |
| Web app | Events, People, System | System speaks in tiers, ADR numbers and config keys; no camera view; English only while the bot speaks Russian |
| Alert rules | `policies:` in YAML | the product's main promise ("say it in plain words") is edited in a text file |
| Telegram | strong: alerts, buttons, digest, questions | token and chat ids by hand in env and YAML; no "connect the bot" flow |
| Assistant | works, answers in minutes on a shared model | no "thinking" state beyond the wait; speed depends on hardware nobody is told about |
| People | page and bot buttons | fine; needs the optional extra and a model download from a terminal |
| Labelling | contact sheets and number replies | maintainer workflow, not a product surface; should stay out of the way |
| Health | `/status` in the bot, system events, log files | failures are silent unless you read logs: a dead recorder, a full disk, a model that stopped answering |
| Updates | `git pull`, restart | no versioned release of v0.2, no changelog a person sees, no migration note in the app |
| Docs and brand | thorough, honest, written for contributors | no 5-minute path for a non-developer; README led with internals |
| Reliability | collectors and serve under launchd, by hand | no single thing to start; no backup or restore story for the database and faces |

## Top 10, in order

Impact: how much closer a non-developer gets to a working alert. Effort: S about a day,
M a few days, L a week or more.

| # | Item | Impact | Effort | Status |
|---|---|---|---|---|
| 1 | **Add a camera in the web app**: find, log in, test with a picture, name; the server runs the recorder | high | M | 🚧 built on this branch |
| 2 | **Camera health** in plain words with one thing to do per problem | high | S | 🚧 built on this branch |
| 3 | **Setup checklist** on first run; "who gets the alerts" in plain words | medium | S | 🚧 built on this branch (two steps still point at the config file) |
| 4 | **Alert rules in the app**: write a rule in words, see it shown back, try it on last week's clips (the dry run exists) before it wakes anyone | high | L | 📐 |
| 5 | **Connect Telegram from the app**: paste the bot token, press Start in the bot, pick recipients; a "send a test alert" button | high | M | 📐 |
| 6 | **One thing to install and start**: a release of v0.2 with an image that includes ffmpeg and the people extra, `docker compose up`, plus one launchd/systemd unit for a bare install | high | M | 📐 needs a decision on image size |
| 7 | **Tell people when it breaks**: recorder down, disk nearly full, model not answering, Telegram unreachable, as one alert in the bot and a banner in the app, not log lines | high | S | 📐 the events exist (`camera.recorder_stopped`, `vlm.*`); routing them to the bot does not |
| 8 | **A System page for people**: replace tiers, ADR numbers and raw config warnings with status in words; move the internals behind "Details" | medium | S | 📐 |
| 9 | **The whole app in the person's language**: event cards, People, System (navigation, Cameras and the checklist are done) | medium | M | 🚧 partly |
| 10 | **Updates and backup**: version and "what changed" in the app, a documented one-command update, export and restore of the database, faces and labels | medium | M | 📐 |

Next after these: change a saved camera's password and motion masks from the page, live
view of one camera (a snapshot refresh is enough to start), a phone-friendly way to reach
the app from outside the house, and the first public numbers on a real labelled set.

## The first three, done now

1. **Add a camera** and 2. **camera health**: [cameras-in-the-app.md](cameras-in-the-app.md),
   [ADR-0025](architecture/adr/0025-cameras-managed-from-the-web-app.md).
2. **Setup checklist** with the notification summary, and the app's first bilingual
   screens.

They were picked because they are the first minutes of anyone's use, they remove the only
step that needed a terminal per camera, and they make silent failures visible, which is
what makes people stop trusting a security product.

## Open-source launch

Positioning, the README, launch post drafts and release notes are in the README,
[launch/](launch/README.md) and [releases/v0.2.0.md](releases/v0.2.0.md). Everything there
is a draft; nothing has been posted. The honest order is: items 4 to 6 first (a stranger
must be able to install it and write a rule without YAML), a real camera run of items 1
to 3, numbers from a larger labelled set, then the posts.

## What this plan does not change

Vidette stays an understanding layer, not an NVR: no live wall, no timeline, no export.
Cameras under Frigate stay Frigate's. Privacy rules, the status legend and "measure before
claiming" hold for every item above.
