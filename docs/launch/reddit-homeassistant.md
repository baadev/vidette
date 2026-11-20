# r/homeassistant (draft, not posted)

Read the subreddit's current rules on the day. Disclose authorship. This audience mostly
runs Frigate already, so lead with that.

## Title

`A layer on top of Frigate that decides which review items wake you, learns from your 👍/👎 within limits, and measures itself (open source, early)`

## Body

I am the author. If you run Frigate with Home Assistant, you probably have the same
notification problem I had: detection is accurate, and the phone still buzzes for the
courier and for every person who walks past.

Frigate 0.17+ can already describe a review item and give it a threat level, and the
description shows in its notification. Deciding who gets woken by it is left to you: a pull request
to filter notifications by threat level was closed in October, with the maintainer
suggesting doing that outside Frigate, in HA or over MQTT, for now
([PR 24804](https://github.com/blakeblackshear/frigate/pull/24804)). Vidette is one such
outside layer. It keeps Frigate doing what it is good at and adds one decision, with its
own judge: does this review item deserve an alert, under a rule I wrote in my own words?

**What is different from a GenAI blueprint**

- **Your answers count.** Every alert in the built-in Telegram bot has 👍 / 👎, and a 👎
  asks why. Repeated 👎 on one scenario of one camera make it a step quieter (first it
  needs the judge to be sure, then it goes to an evening digest), said in one line with
  an Undo; scenarios at your critical level never go quiet.
- **It measures itself.** `vidette eval --judge frigate-genai` runs Frigate's own summary
  as a baseline next to the policy judge on your labelled clips, so you can see whether
  the extra layer earns its place. `vidette eval alerts` replays the alerts you rated
  through new settings before you switch them on.
- **Local first.** The judge is a model on your network (Ollama, llama.cpp, vLLM). A
  cloud model is opt-in, only for clips with a person, with the local model as the
  fallback and a daily cap that asks you in Telegram before spending more.

**How it fits**

- Frigate 0.14 or newer, MQTT on. Vidette subscribes to review items and tracked
  objects, and reads snapshots, frames and clips over Frigate's HTTP API. Read-only: it
  opens no camera connection and changes nothing in Frigate.
- You write a policy with levels. Example: *critical*, someone tries a door, window or
  gate (always wake); *elevated*, a person who stops at the house and stays (quiet when
  everyone is known); *none*, passers-by (digest only).

**Getting it into Home Assistant**

- Confirmed events are published over MQTT with Home Assistant discovery.
- Signed webhooks and Apprise also work, if you would rather build the automation
  yourself.
- A dedicated Home Assistant sensor is designed, not built. An add-on is being explored,
  not promised.
- The richest alert today is the built-in Telegram bot: frames that show the subject,
  the clip, what the judge saw, and the answer buttons.

**Honest status.** A development line, no published images, run from a checkout. The
Frigate path is tested on fixtures built from Frigate's documented payloads; the test
deployment so far runs the clip-folder path, so real-world Frigate sessions are exactly
what I am missing. If the parser misreads yours, `vidette frigate tail --record
session.jsonl` captures it for an issue. There is no accuracy figure worth quoting yet:
the first numbers are from 32 reviewed clips with 3 positives, and they are in the docs
with their intervals.

**Privacy.** The judge is a local model, or a cloud one only if you opt in. No
telemetry, no account. Face recognition is opt-in, local, and only for people who agreed
to be enrolled.

Repo and docs: https://github.com/baadev/vidette
Frigate setup: https://github.com/baadev/vidette/blob/v0.2/docs/frigate.md

I would be glad to hear which Frigate version you run and whether the MQTT payloads
parse. That is the most useful report right now.

## Notes for the poster

- Do not claim an add-on or HACS integration exists.
- Do not suggest Vidette reads Frigate's threat level: it judges the review item itself.
- Re-check PR 24804 and Frigate's latest release notes on the day: if Frigate now routes
  notifications by threat level, rewrite the second paragraph.
- If a Frigate maintainer comments, the standing offer in the roadmap applies: the
  policy layer could go upstream if it fits there.
