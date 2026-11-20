# Show HN (draft, not posted)

## Title options

Hacker News titles are limited to 80 characters and should describe, not sell. The order
follows the headline tier of the [feature ledger](feature-ledger.md).

1. `Show HN: Vidette – camera alerts you can answer, scored on your own clips` (73)
2. `Show HN: Vidette – self-hosted camera alerts that measure their own accuracy` (76)
3. `Show HN: Vidette – a self-hosted layer that decides which camera alerts wake you` (80)

URL: `https://github.com/baadev/vidette`

## First comment (by the maintainer)

Hi HN. Vidette is a self-hosted layer that sits between your cameras' recordings and your
phone. It does not replace a recorder. It decides which recorded incidents are worth an
alert, and tells you why.

The problem I kept having: object detection is good now, and it still wakes me for the
courier and the neighbour's cat, because "a person is in the frame" is not the thing I
care about. What I care about is closer to "someone is trying the door handle", and that
depends on my house and my rules.

Judging a clip with a vision model is no longer unusual. Frigate's GenAI review summaries
give each review item a threat level, Home Assistant's LLM Vision can decide whether to
notify you, and Google Home and UniFi take rules in words. Vidette does that part too:
you write the rule in plain language, split into levels, and a vision-language model
names one scenario per incident and the frames that show it:

    critical (always wake):  someone pulls or tries the door handle, a window or the gate
    elevated (unless known): a person who stops at the house and stays, with no errand
    none (never):            walks past without stopping or touching anything

What I built it for are three things I found elsewhere only in a plainer form, or not
at all:

1. **Alerts you can argue with.** Every alert arrives in Telegram with 👍 / 👎. A 👎 asks
   why (walked past, one of us, an animal, the light), and the answer is stored as a
   labelled clip. After four 👎 on one scenario of one camera, that scenario goes a step
   quieter: first it needs the judge to be 90 % sure, then it goes to an evening digest.
   The bot says so in one line with an Undo, and one 👍 brings it back. Scenarios at the
   critical level never go quiet, whatever the marks say. Agent DVR has a plain version
   of this (per camera, by picture similarity); I did not find the floor anywhere.
2. **It measures itself.** `vidette eval` runs the judge over clips you labelled and
   prints precision, recall and false alarms per day with confidence intervals, next to
   trivial baselines (always alert, never alert, Frigate's own severity and GenAI
   summary). `vidette eval alerts` replays the alerts you rated through today's settings
   and lists every right alert a change would lose; a dry run shows what a rule would
   have woken you for last week. I built the meter before the judge, because I did not
   want to tune a security system by feel.
3. **The cloud only where it pays.** The judge is a local model by default. If you want
   a better one, a small detector on your machine picks the clips with a person, only
   those go to a cloud model, the local model judges whenever the cloud gives no answer,
   and when the day's spend reaches your cap the bot asks: keep going, or switch the paid
   model off. This part is a few days old.

Where incidents come from: Frigate's review items (Frigate is the NVR this is designed to
sit on top of, and it does recording and detection far better than I would), or a folder
of clips for cameras Frigate cannot use, such as battery cameras. You can also ask the
bot questions ("where else was this person?"), and events on other cameras within a few
minutes are linked into one incident.

Which brings me to the honest part. This is a development line, not a release: no
published images, you run it from a checkout, and it has been running on one test
deployment for about a week. The only numbers I have are from there: 32 reviewed clips,
3 of which should have alerted; the live judge's precision was 0.17 (95 % CI 0.05 to
0.45) and recall 0.67 (0.21 to 0.94). Those are bad, they are from one setup, and three
positives cannot carry a recall figure. They are in the docs because the tool that
produced them is the point. Also: on a 27B model shared with other work, one verdict took
51 to 115 seconds, so early alerts from the first seconds of a clip exist for that reason.

Privacy: it runs on your machine, there is no telemetry and no account. The judge runs on
a local model through any OpenAI-compatible server (Ollama, llama.cpp, vLLM). A cloud
model is opt-in and, by default, gets a few still frames of the clips with a person and
no names; sending it the household's names and reference faces is a separate switch, off
by default. Telegram is a cloud service, and the docs say exactly what passes through it.
Face recognition is opt-in, local, and only for people who agreed to be enrolled.

What it is not: an NVR, a mobile app, or finished. Python, FastAPI, SQLite, a small React
app, Apache-2.0.

I would like to hear where the policy format breaks for your house, and whether the eval
report tells you what you would need to know before trusting it.

## Likely questions, with honest answers

- **"Frigate already gives a threat level."** Yes, since 0.17, with a summary that shows
  in Frigate's notifications. A pull request to suppress notifications below a threat level was
  closed in October 2026, and the maintainer suggested doing that outside Frigate for now
  ([PR 24804](https://github.com/blakeblackshear/frigate/pull/24804)). Vidette sits
  outside Frigate and makes that decision with its own judge; `vidette eval` scores
  Frigate's summary as a baseline (`frigate-genai`), so you can compare on your own clips
  instead of taking my word.
- **"Agent DVR already learns from feedback."** It does, per camera, by suppressing
  detections that look like ones you marked wrong. Vidette's version works on the
  scenarios of your policy, keeps a floor that critical scenarios never pass, says each
  step in the chat with an Undo, and keeps every answer as a label `vidette eval` can
  score.
- **"Precision 0.17?"** Yes, on 12 alerts that got an answer. After the policy was
  reworded on the second day there were fewer alerts, and still too few to quote a rate.
  The plan is a labelled set large enough to say something.
- **"What does the cloud judge cost?"** An estimate, not a bill: about $0.0005 a call with
  the cheapest current Claude model with vision, about $17 a month at the test
  deployment's 1,200 calls a day ([cloud-judge.md](../cloud-judge.md#what-it-costs)). The
  daily cap is there because estimates are wrong sometimes.
- **"Why Telegram?"** Buttons, albums, video and a chat for questions, with no app to
  build and no open port (long polling only). Signed webhooks, Apprise, web push and
  MQTT with Home Assistant discovery also exist.
- **"Does it need a GPU?"** The judge does: a machine with a GPU or Apple silicon for a
  local vision model, or a cloud API you opt into. Vidette itself is one small process.
- **"Can a VLM really recognise intent?"** No, and neither can a person with certainty.
  It is a probabilistic judgment from behaviour. That is why every alert asks whether it
  was right.

## Before posting

- Re-read the numbers against `docs/eval.md`. "About a week" and "a few days old" must be
  true on the day.
- Re-check the headline entries of the [feature ledger](feature-ledger.md) that week. If
  another project shipped one of the three, say so in the comment or drop the point.
- Cameras in the web app are on `v0.2` since 2026-11-20, but they are table stakes: leave
  them out of the post unless someone asks.
