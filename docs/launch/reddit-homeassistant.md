# r/homeassistant (draft, not posted)

Read the subreddit's current rules on the day. Disclose authorship. This audience mostly
runs Frigate already, so lead with that.

## Title

`A layer on top of Frigate: write alert rules in plain language, a local vision model decides which review items notify (open source, early)`

## Body

I am the author. If you run Frigate with Home Assistant, you probably have the same
notification problem I had: detection is accurate, and the phone still buzzes for the
courier and for every person who walks past.

Vidette is an attempt at the layer above detection. It keeps Frigate doing what it is
good at and adds one decision: does this review item deserve an alert, under a rule I
wrote in my own words?

**How it fits**

- Frigate 0.14 or newer, MQTT on. Vidette subscribes to review items and tracked
  objects, and reads snapshots, frames and clips over Frigate's HTTP API. Read-only: it
  opens no camera connection and changes nothing in Frigate.
- You write a policy with levels. Example: *critical*, someone tries a door, window or
  gate (always wake); *elevated*, a person who stops at the house and stays (quiet when
  everyone is known); *none*, passers-by (digest only).
- A vision-language model on your network (Ollama, llama.cpp, vLLM) names one scenario
  per incident. Only confirmed events notify.

**Getting it into Home Assistant**

- Confirmed events are published over MQTT with Home Assistant discovery.
- Signed webhooks and Apprise also work, if you would rather build the automation
  yourself.
- A dedicated Home Assistant sensor is designed, not built. An add-on is being explored,
  not promised.
- The richest alert today is the built-in Telegram bot: frames that show the subject,
  the clip, what the judge saw, and 👍 / 👎 buttons that feed back into the policy.

**Frigate's GenAI summaries.** Frigate 0.17+ can describe a review item and rate it.
Vidette does not compete with that; it scores it. `vidette eval --judge frigate-genai`
runs Frigate's own summary as a baseline next to the policy judge on your labelled
clips, so you can see whether the extra layer earns its place in your setup.

**Honest status.** A development line, no published images, run from a checkout. The
Frigate path is tested on fixtures built from Frigate's documented payloads; the test
deployment so far runs the clip-folder path, so real-world Frigate sessions are exactly
what I am missing. If the parser misreads yours, `vidette frigate tail --record
session.jsonl` captures it for an issue. There is no accuracy figure worth quoting yet:
the first numbers are from 32 reviewed clips with 3 positives, and they are in the docs
with their intervals.

**Privacy.** The judge is a local model, or a cloud one only if you opt in. No
telemetry, no account. Face
recognition is opt-in, local, and only for people who agreed to be enrolled.

Repo and docs: https://github.com/baadev/vidette
Frigate setup: https://github.com/baadev/vidette/blob/v0.2/docs/frigate.md

I would be glad to hear which Frigate version you run and whether the MQTT payloads
parse. That is the most useful report right now.

## Notes for the poster

- Do not claim an add-on or HACS integration exists.
- If a Frigate maintainer comments, the standing offer in the roadmap applies: the
  policy layer could go upstream if it fits there.
