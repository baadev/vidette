# r/selfhosted (draft, not posted)

Read the subreddit's current rules on self-promotion and new-project posts on the day.
Disclose that you are the author in the first line.

## Title

`Vidette: write your camera alert rules in plain language, a local vision model judges each clip (open source, early)`

## Body

I am the author. This is an early project, and I would rather hear what is wrong with it
now than later.

**What it is.** A self-hosted service that sits on top of your camera recordings and
decides which incidents become an alert. You write a policy in plain language ("wake us
when someone tries to get in; ignore passers-by, couriers, cats and headlights"), a
vision-language model on your own machine judges each incident against it, and the alert
arrives in Telegram with the frames that show the subject, the clip and a sentence on
what happened.

**What it is not.** It is not an NVR. Frigate does recording, detection and review, and
Vidette is designed to sit on top of it: it reads Frigate's review items over MQTT and
its HTTP API, read-only. For cameras Frigate cannot use (battery cameras, mostly) there
is a small recorder that keeps motion clips in a folder.

**What you get**

- Alerts with an explanation, and 👍 / 👎 buttons. A 👎 asks why. Answers are stored as
  labels, and repeated 👎 on one scenario of one camera make it quieter, with an undo.
- Policy levels: critical always wakes, elevated stays quiet for people the local face
  check knows, the rest goes to an evening digest.
- A bot you can ask: "where else was this person?", "what happened at the gate after 9?"
- Events on other cameras within a few minutes linked into one incident.
- `vidette eval`: precision, recall and false alarms per day on your own labelled clips,
  with confidence intervals, next to baselines.

**Self-hosting details**

- One Python process (FastAPI, SQLite), a small React web app, Apache-2.0.
- The judge is any OpenAI-compatible vision model: Ollama, llama.cpp, vLLM. A cloud
  backend exists and is opt-in.
- No telemetry, no account, no version check, no default credentials.
- Telegram uses long polling: no webhook, no open port. Telegram is still a cloud
  service, and the docs list what passes through it.
- Docker compose builds from the checkout. **There are no published v0.2 images yet.**

**Honest status.** A development line, running on one test deployment. First numbers
from it: 32 reviewed clips, 3 of which should alert; live judge precision 0.17 (95 % CI
0.05 to 0.45), recall 0.67 (0.21 to 0.94). That is one setup and far too few positives
to mean much. On a 27B model shared with other work a verdict took 51 to 115 seconds.
Face recognition on small security-camera faces often fails. The README has a status
table that marks each feature as working, in progress or designed.

**Try it without a camera** (needs [uv](https://docs.astral.sh/uv/)):

    git clone -b v0.2 https://github.com/baadev/vidette && cd vidette/server
    uv sync --locked
    uv run vidette eval ../datasets/synthetic-sample

That prints the eval report on a five-entry synthetic set. Its numbers mean nothing; it
shows the format.

Repo: https://github.com/baadev/vidette

What I would like to know: which cameras you would point it at, and what rule you would
write first. Both tell me where it breaks.

## Notes for the poster

- Images: the drawn alert illustration from the README, labelled as an illustration. No
  screenshots of real alerts.
- If someone asks for Docker images: the answer is "with v0.2.0", and no date.
