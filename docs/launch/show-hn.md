# Show HN (draft, not posted)

## Title options

Hacker News titles are limited to 80 characters and should describe, not sell.

1. `Show HN: Vidette – plain-language alert rules for home cameras, judged locally`
2. `Show HN: Vidette – a self-hosted layer that decides which camera alerts wake you`
3. `Show HN: Vidette – camera alerts judged by a local VLM, with its own eval tool`

URL: `https://github.com/baadev/vidette`

## First comment (by the maintainer)

Hi HN. Vidette is a self-hosted layer that sits between your cameras' recordings and your
phone. It does not replace a recorder. It decides which recorded incidents are worth an
alert, and tells you why.

The problem I kept having: object detection is good now, and it still wakes me for the
courier and the neighbour's cat, because "a person is in the frame" is not the thing I
care about. What I care about is closer to "someone is trying the door handle", and that
depends on my house and my rules.

So in Vidette you write the rule in plain language, split into levels:

    critical (always wake):  someone pulls or tries the door handle, a window or the gate
    elevated (unless known): a person who stops at the house and stays, with no errand
    none (never):            walks past without stopping or touching anything

For each incident a vision-language model looks at a few frames and names one scenario.
The level decides whether anyone is woken. The alert goes to Telegram with the frames
that show the subject, the clip, a sentence on what the judge saw, and thumbs up / down
buttons. A thumbs down asks why, becomes a labelled clip, and after several on the same
scenario and camera that scenario gets quieter, with an undo. You can also ask the bot
questions ("where else was this person?"), and events on other cameras within a few
minutes are linked into one incident.

Where incidents come from: Frigate's review items (Frigate is the NVR this is designed to
sit on top of, and it does recording and detection far better than I would), or a folder
of clips for cameras Frigate cannot use, such as battery cameras.

The part I would most like feedback on is `vidette eval`. It runs the same judge over
clips you labelled and prints precision, recall and false alarms per day with confidence
intervals, next to trivial baselines (always alert, never alert, Frigate's own severity
and GenAI summary). I built it before the judge, because I did not want to tune a
security system by feel.

Which brings me to the honest part. This is a development line, not a release: no
published images, you run it from a checkout, and it has been running on one test
deployment for about a week. The only numbers I have are from there: 32 reviewed clips,
3 of which should have alerted; the live judge's precision was 0.17 (95 % CI 0.05 to
0.45) and recall 0.67 (0.21 to 0.94). Those are bad, they are from one setup, and three
positives cannot carry a recall figure. They are in the docs because the tool that
produced them is the point. Also: on a 27B model shared with other work, one verdict took
51 to 115 seconds, so early alerts from the first seconds of a clip exist for that reason.

Privacy: it runs on your machine, there is no telemetry and no account. The judge runs on
a local model through any OpenAI-compatible server (Ollama, llama.cpp, vLLM); a cloud
model is opt-in and gets a few still frames per incident. Telegram is a cloud service,
and the docs say exactly what passes through it. Face recognition is opt-in, local, and
only for people who agreed to be enrolled.

What it is not: an NVR, a mobile app, or finished. Python, FastAPI, SQLite, a small React
app, Apache-2.0.

I would like to hear where the policy format breaks for your house, and whether the eval
report tells you what you would need to know before trusting it.

## Likely questions, with honest answers

- **"Frigate has GenAI descriptions already."** Yes. They describe and rate a scene;
  they do not decide under a rule you wrote, and they come without error rates.
  `vidette eval` scores them as a baseline (`frigate-genai`), so you can compare on your
  own clips instead of taking my word.
- **"Precision 0.17?"** Yes, on 12 alerts that got an answer. After the policy was
  reworded on the second day there were fewer alerts, and still too few to quote a rate.
  The plan is a labelled set large enough to say something.
- **"Why Telegram?"** Buttons, albums, video and a chat for questions, with no app to
  build and no open port (long polling only). Signed webhooks, Apprise, web push and
  MQTT with Home Assistant discovery also exist.
- **"Does it need a GPU?"** The judge does: a machine with a GPU or Apple silicon for a
  local vision model, or a cloud API you opt into. Vidette itself is one small process.
- **"Can a VLM really recognise intent?"** No, and neither can a person with certainty.
  It is a probabilistic judgment from behaviour. That is why every alert asks whether it
  was right.

## Before posting

Re-read the numbers against `docs/eval.md`. "About a week" must be true on the day. If
cameras in the web app has landed on `v0.2`, add one sentence about it; if not, leave
it out.
