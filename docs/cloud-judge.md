# The cloud judge: local filters, a cloud model judges the clips with people

Status: 🚧 built and tested against a stub Anthropic client (no network, no key); not yet
run with a real key, so no accuracy or cost on real footage is claimed here. Decision
records: [ADR-0026](architecture/adr/0026-cloud-judge-for-candidates.md) (the cloud judge)
and [ADR-0027](architecture/adr/0027-two-judges-who-decides.md) (modes, and who decides).

A local vision model is free and private, and on a test deployment it lost real alerts:
replayed through `vidette eval alerts`, it would still send 1 of the 4 alerts the
household marked right, and 7 of the 21 they marked wrong. This mode keeps the local
model for everything it is good enough for and sends a cloud model only the clips that
can become alerts.

## Modes, and who decides

Two keys under `understanding.judge` say how the two judges work together:

| `mode` | Clips with a person (candidates) | Other clips |
|---|---|---|
| `local` (default) | the local model | the local model; nothing goes to a cloud |
| `cloud` | the cloud | the local model; its alerts are checked by the cloud |
| `compare` | both: the cloud's verdict at once, the local model's in its own time | as in `cloud` |

| `decides` | When both judged a clip and disagree |
|---|---|
| `either` (default) | an alert from either one goes out, and the alert shows both opinions |
| `cloud` | the cloud's verdict stands: its "no" stops the local model's alert |
| `local` | the local model's verdict stands: its "no" stops the cloud's alert |

A judge that decides but has no opinion (it gave no answer, or could not tell) leaves the
clip to the other. `decides: local` makes a candidate wait for the local model, with the
cloud asked at the same moment; with `either` and `cloud` nothing waits for it.

**Two lanes.** With `mode: cloud` or `compare` (and `decides` other than `local`) the
verdict worker judges candidates and other clips in two lanes of their own, so a person's
clip never waits behind a car's that the local model is judging (40 to 60 s on a shared
server). One event is never in both lanes at once, the face check takes one clip at a
time (the cloud lane's first), and a long clip's windows go to the cloud side by side
([ADR-0036](architecture/adr/0036-a-candidate-waits-for-nothing-it-does-not-need.md)).

**A trial, then a choice.** `mode: compare` with `decides: either` sends every alert
either judge believes in and keeps both opinions on every candidate. After a week,
`vidette eval alerts --opinions` (below) scores what each way of deciding would have done
with the alerts the household rated. If "cloud decides" keeps every right alert and drops
wrong ones, switch to `decides: cloud`, then to `mode: cloud` to free the local model.

### In `compare`: the second opinion

The cloud answers a candidate in seconds; the local model on a shared server takes tens
of seconds, more when it is busy. So the cloud's verdict counts at once (the alert goes
out, or the clip is dismissed) and the local model's opinion follows:

- the clip waits in a queue of its own, one at a time, alerts first, then the newest, with
  the same frames, windows and face check the cloud had; every call goes through the
  local model's slot and pace like any other;
- when it answers, the event keeps both opinions (`intent.verdicts[].opinions`) and
  - an alert already sent is edited: "local: still thinking" becomes its answer (an
    edit, no notification; with `decides: either` a higher level buzzes once more);
  - with `decides: either`, a clip the cloud dismissed or could not tell becomes a late
    alert when the local model alerts;
  - with `decides: cloud` the first verdict stands: one alert per event, the local
    opinion is kept for scoring only, never a late alert and never a higher level (a clip
    the cloud could not tell and the local model calls quiet is settled as dismissed);
- an opinion that does not come within 15 minutes of the clip, fails, or is lost to a
  restart is kept as "no answer".

Early windows (the first seconds of a recording) are judged by the cloud alone; their
whole clip gets both opinions.

**What it costs the local model:** every candidate again, as before the cloud judge (on
the test deployment about 790 clips a day, 1.4 calls each). Clips the local model judges
alone may wait for one second-opinion call in the shared slot; the pre-filter's `later`
clips and deep analysis get less of it.

## How a clip is routed (`mode: cloud`)

```mermaid
flowchart LR
    clip[clip closes] --> pre[pre-filter, local]
    pre -- "now: a person (a candidate)" --> cloud[cloud judge]
    pre -- "now: a vehicle, incident mode; later" --> local[local judge]
    pre -- skip --> none[not judged]
    cloud -- answered --> v1[its verdict]
    cloud -- "no answer" --> local
    local -- "an alert" --> check[cloud checks it]
    local -- "no alert" --> v2[its verdict]
    check -- "answered, decides: cloud" --> v3[the cloud's verdict]
    check -- "no answer, unsure, or decides: either" --> v4[the local alert stands]
```

- **Candidates** are clips the [pre-filter](prefilter.md) judges first for one of
  `understanding.judge.candidates`: by default a person, a likely person, a lamp switching
  on while something moves, and a person seen by the camera's own detector. The pre-filter
  is a local detector; it decides before any model is asked. Without it no clip is a
  candidate and the cloud only checks local alerts.
- **Everything else** goes to the local model as before. A local alert on such a clip (a
  car scratched while someone parks, say) is checked by the cloud first, and `decides`
  says whether the cloud's "no" stops it (`cloud`) or the alert goes out with both
  opinions (`either`, the default).
- **No answer from the cloud never loses a clip.** No key, no SDK, no network, a timeout,
  a refusal by the vendor's safety system, the day's call or dollar budget spent: the
  local model judges instead, the verdict says so (`route: local: cloud timeout`), the log
  says so (a warning the first time and every ten minutes, else one INFO line), and the
  bot's /status counts it. A local alert the cloud cannot check, or is unsure about, still
  goes out.
- Long clips are judged in windows around the person ([incidents.md](incidents.md)); each
  window is one call to the judge the clip was routed to. Early windows of a recording
  (the first seconds, judged at once) are routed the same way.
- The local model also keeps what it did besides judging: "probably the same person"
  checks across cameras, deep analysis, and the assistant unless `/chat` or
  `assistant.backend` gives the questions to Claude
  ([assistant.md](assistant.md#claude-the-anthropic-preset), ADR-0044).

## What leaves the house

For each candidate clip, and for each local alert it checks, the cloud judge is sent the
same words and frames the local judge would get:

- at most `frames_per_call` (4) JPEG frames of that clip, picked where the picture changed
  or around the person, shrunk to `max_image_side`;
- the policy's name, its words and its scenarios;
- the camera's name, the local weekday and time, the clip's length, when each frame was
  taken and where the stream stalled, what the camera's own detector reported;
- the local face check's line without names: "1 person the household enrolled as known",
  how many faces matched nobody, how many frames had no clear face, and the anonymous
  identities' counts ([people.md](people.md)); during incident mode, one line naming the
  camera and the scenario of the alert minutes before;
- on the cameras where they stand, the descriptions of the household's own vehicles
  ([below](#the-households-vehicles)), without their plates.

Never: a name of a known or familiar person, a reference photo, a face crop or embedding,
a vehicle's plate or photo, a video, the database, a chat id, or the frames of a clip that
is neither a candidate nor a local alert. A test (`tests/test_cloud_judge.py`) pins the names, the reference photo and
the frames (only the clip's, at most `frames_per_call`); a dry run of the rated alerts sent
no enrolled name in any of its 50 requests. Anthropic's SDK adds, as it does for everyone,
its own version, the Python version, the operating system and the CPU architecture to each
request. What Anthropic keeps and for how long is set by its terms for API customers: read
them before you turn this on.

### When the household shares its own identities (opt-in)

`understanding.vlm.cloud.share_identities: true` ([ADR-0029](architecture/adr/0029-cloud-judge-may-know-the-household.md),
off by default) is for a household that wants the judge to tell its own people from
strangers when the cameras are too far for the local face check to read a face. With it
on, each call of the cloud judge (not deep analysis or the "same person" check) also
carries the list below. The assistant, when Claude answers questions, hears the enrolled
names too, never the crops, the plates or a name given to an identity
([ADR-0044](architecture/adr/0044-claude-answers-the-chat.md)).

- the names of the people the face check recognized in the clip ("recognized Sam (0.62)"
  instead of "1 person the household enrolled as known");
- before the clip's frames, apart from them, the names of the people enrolled in
  `people.dir` and `reference_faces` (default 2, at most 2) of their reference face crops
  each, at most 6 in all: the aligned 112 × 112 JPEG crops cut from the photos you
  enrolled, the largest face first, one of everyone before anyone's second. Each photo
  comes right after a line naming it ("Reference photo 1 of 3: Sam (not in the scene;
  never count as a person present)"), the scene's frames after "THE SCENE", each labelled
  "Scene frame n", and the judge is told that the people count and frame numbers of its
  answer are the scene's only ([ADR-0030](architecture/adr/0030-reference-photos-before-the-scene.md):
  placed after the frames with one numbering line, the references were counted as
  people present).

| | Off (default) | `share_identities: true` |
|---|---|---|
| the clip's frames, at most `frames_per_call` | sent | sent |
| names of the household (enrolled people) | never | sent |
| reference face crops of the household | never | up to 2 each, 6 in all |
| crops confirmed from footage, whole photos, embeddings | never | never |
| anything of a stranger: an identity's name, crop or embedding | never | never |
| the household's vehicles: descriptions, on their cameras | sent | sent |
| the household's vehicles: plates and reference photos | never | sent |
| the database, chat ids, a video | never | never |

Six crops add about 100 to 150 image tokens a call. `reference_faces: 0` shares the names
the face check found and no face. `vidette validate` says what goes when it is on.
Faces are biometric data: enroll only people who agreed, and check whether your country
asks more of you before you send them to a vendor.

### The household's vehicles

With `understanding.household.vehicles` listed ([configuration](configuration.md#household-vehicles),
[ADR-0032](architecture/adr/0032-the-household-s-own-vehicles.md)), every judge hears, on a
clip from a camera where they stand, one line with their descriptions, numbered, and says
in `household_vehicle` which one a person is at. A cloud judge hears the plates only with
`share_identities`, and only then sees each vehicle's `reference` photo: shrunk to 384 px,
after the household's face crops in the same labelled block before the scene, each after a
line such as "Reference photo 4 of 5: household vehicle 1, white hatchback with a roof box
(taken earlier, not in the scene)". With no face to share, the vehicles' photos stand
alone. A photo is about 150 to 200 image tokens a call on those cameras. A local model
hears the plates and never gets the photos (its slot has no room for them).

Who was at the vehicle is never the cloud judge's call: a policy's `household_vehicles`
rule reads the local face check, and an unreadable face is never assumed to be one of the
household ([configuration](configuration.md#someone-at-the-households-vehicles)).

## What it costs

Estimates, not bills: token counts worked out from the frames and prompts of a test
deployment, priced from Anthropic's price page on 20 November 2026. The first real calls
log real tokens (below); trust those over this table.

**Volume.** On the test deployment (three cameras, 18 and 19 November 2026) about 2,000
clips a day arrive; the pre-filter judges about 790 a day first for a person. Long ones are
judged in up to four windows (about 1.4 calls per candidate), and about 150 recordings a
day also get an early window: about **1,200 cloud calls a day**. Alerts that went out:
about 39 in 5 days, so about 8 a day; local alerts the cloud would check on other clips:
fewer than one a day.

**One call.** Replayed on the 25 rated alerts of the test deployment (with a stub in
place of Claude), a call carried about 4,600 characters of text (about 1,300 tokens; the
system prompt and the policy, about 1,050 of them, are the same on every call and cached)
and four frames. At `max_image_side: 1024` a 16:9 frame is 1024 × 576 px, 37 × 21 =
777 image tokens, so four come to about 3,100 (at the default 768 px, 448 each, about 1,800).
The answer is about 100 tokens of JSON plus whatever the model thinks at `effort: low`;
250 output tokens are assumed. So about **4,400 tokens in, 1,050 of them cached, and
250 out** per call, at 1024 px.

| Model | One call | One clip (1 to 4 calls) | A day (1,200 calls) | A month (30 days) |
|---|---|---|---|---|
| `claude-haiku-5-5` ($0.10 / $0.50 per million in / out) | about $0.0005 | $0.0005 to $0.002 | about $0.57 | about $17 |
| `claude-sonnet-5-5` ($2 / $10) | about $0.009 | $0.01 to $0.04 | about $11 | about $335 |
| `claude-opus-5-5` ($4 / $20) | about $0.019 | $0.02 to $0.07 | about $22 | about $670 |

The alert clips of the replay took about 2.1 calls each (they are long, and judged in
windows around the person): about $0.001 an alert with Haiku, $0.02 with Sonnet and $0.04
with Opus. The month is driven by the candidates, not by the alerts: the 8 alerts a day
are about 1 % of the calls. Replaying the 25 rated alerts once costs about 50 calls: about
$0.02 with Haiku, $0.50 with Sonnet, $1 with Opus.

`max_usd_per_day` caps a day whatever happens (a wrong model name, a storm of clips): past
it, the local model judges until midnight, or, with `on_budget: ask`, the owner is asked
first (below).

## When the day's cap is reached

`max_usd_per_day` caps the day's estimated spend. What reaching it does is
`understanding.vlm.cloud.on_budget` ([ADR-0028](architecture/adr/0028-a-daily-cap-that-asks.md)):

- **`stop`** (the default): the cloud is not called again until midnight; the local model
  judges every clip, as for any other cloud failure.
- **`ask`**: the cloud keeps judging, and the Telegram bot asks the owner (the first chat
  in `allowed_chats`, in its alerts topic) once that day:

  > 💸 Платная модель (claude-haiku-5-5) потратила сегодня $2.04, больше порога $2.00 в
  > день. Она продолжает проверять; на $6.00 остановится сама до полуночи. Продолжать?
  >
  > [Продолжать] [Выключить платную модель]

  *Продолжать* (keep going): nothing changes and no more questions that day.
  *Выключить платную модель* (switch it off): the paid model stays off, also after a
  restart, until someone presses *Включить снова* (switch it back on) under that message
  or under the notice /status adds while it is off. Off, every clip routed to the cloud is
  judged by the local model, and a System-page choice of the cloud judges locally.
  Nobody answers: it stops by itself at three times the cap (a fixed safety stop) until
  midnight. Without a Telegram bot there is nobody to ask, so `ask` works as `stop` and
  `vidette validate` says so.

Only the live judge's spend is watched; deep analysis on the cloud counts its calls apart
and stops at the safety stop. Questions Claude answers in the bot count in the live
judge's day: they stop at the cap (with the owner's «Продолжать», at the safety stop),
and the local model answers them past it
([ADR-0044](architecture/adr/0044-claude-answers-the-chat.md)). /status says when the paid model is off, or over the cap
today and whether anyone answered.

## Turn it on

1. Install the SDK: `uv sync --locked --extra anthropic` in `server/`, naming every other
   extra you use too (`--extra people`), because `uv sync` removes the ones not named; or
   `pip install 'vidette[anthropic]'`. The default install does not have it.
2. Put the API key in a file that only you can read, nothing else in it:

   ```bash
   install -m 600 /dev/null ~/.config/vidette/anthropic.key
   $EDITOR ~/.config/vidette/anthropic.key
   ```

   Or set `ANTHROPIC_API_KEY` in the service's environment. The key is read when a call is
   made, so it can arrive after the service started; it never appears in a log line.
3. Measure before switching it on: replay the alerts the household rated with the cloud
   judge and compare with the local one ([eval.md](eval.md#replaying-the-alerts-the-household-rated)):

   ```bash
   vidette eval alerts --config serve.yaml --cloud-judge claude-haiku-5-5 \
     --set understanding.vlm.cloud.max_image_side=1024 \
     --set 'understanding.vlm.cloud.prices={usd_per_mtok_in: 0.10, usd_per_mtok_out: 0.50}' \
     --compare <the local pipeline's fingerprint>
   ```

4. Add to the config (keep `understanding.vlm.backend: local`), then restart:

   ```yaml
   understanding:
     vlm:
       cloud:
         preset: anthropic
         model: claude-haiku-5-5
         api_key_file: ~/.config/vidette/anthropic.key
         max_image_side: 1024
         max_calls_per_day: 3000
         max_calls_per_minute: 30
         max_usd_per_day: 2.00
         prices:                       # yours, from the price page
           usd_per_mtok_in: 0.10
           usd_per_mtok_out: 0.50
           usd_per_mtok_cache_read: 0.01
           usd_per_mtok_cache_write: 0.125
     judge:
       mode: compare                   # both judge clips with people; or cloud
       decides: either                 # an alert from either; or cloud / local
   ```

`vidette validate` then says what leaves the house, and whether the key file or the SDK is
missing. The System page's switch still chooses the judge: on *Cloud* every clip goes to
the cloud; on *Local* the routing above applies.

## The model

`claude-haiku-5-5` is the default: the cheapest current Claude model with vision, the only
one for which judging every candidate stays under twenty dollars a month at the volume
above. `claude-sonnet-5-5` and `claude-opus-5-5` are larger models and cost 20 and 40
times as much per token. Which one is worth it is a question for `vidette eval alerts`,
not for this page: run it with each `--cloud-judge` and compare the right alerts kept and
the wrong ones removed.

Settings of the anthropic preset that differ from the other presets: `max_output_tokens`
2048 (the model's thinking counts in it), `timeout_s` 30 per attempt, `max_retries` 2
(the SDK retries timeouts, 429 and 5xx), and `effort: low` (how much the model may think
before it answers; `medium` or `high` think more and cost more output). The answer follows
the verdict's JSON schema through structured outputs. The policy, the part of the prompt
that is the same on every call, is marked for Anthropic's prompt cache: within five
minutes of the last call it is billed at the cache price.

## What you see

With both opinions on an event (`mode: compare`, or a local alert the cloud checked), the
alert gets one line after the judge's description, with each scenario's title:

```
💬 A person pulls the handle of the side door
⚖️ Claude: passer-by · local: at the door
```

`Claude and local: at the door` when they agree; `local: still thinking` until its answer
comes (the alert is edited then), `no answer` or `can't tell` when there is none. In
Russian: `Claude: прохожий · локальная: у двери`. The cloud is "Claude" for Anthropic's
models, else "cloud". With one judge there is no line.

The bot's /status gets a block for the last 24 hours and 7 days: how many clips were
compared, how often the two agreed, how often only the cloud or only the local model said
alert, how many got no second opinion, and the household's 👍/👎 split by whose call they
agreed with:

```
⚖️ Two judges
last 24 h: 131 clips compared, agreed on 120; an alert only from Claude 3, only from the local model 8; no second opinion 4
last 7 days: …
Your marks (7, 7 days): Claude right 5, local 3
```

(The numbers here are made up.) The judge line adds, in `compare`, how many second
opinions were given, are waiting and never came.

`vidette eval alerts --opinions` scores the two judges side by side without calling a
model, from the opinions kept on each rated alert:

```bash
vidette eval alerts --config serve.yaml --rebuild --opinions
```

It prints, for each way of deciding (either, cloud decides, local decides), the right
alerts kept, the wrong ones still firing and the precision, each judge's count of rated
alerts it alone got right, and the alerts where they disagreed. Only alerts that went
out can be rated, so a clip neither judge alerted on is not in it. A replay with the
config in `compare` (`--set understanding.judge.mode=compare`) prints the same table.

Also:

- The service log, one line per call (the format; the numbers here are made up):
  `claude claude-haiku-5-5: 4420 tokens in (1060 from cache, 0 to cache), 240 out, 4 image(s), $0.00047, 2.1 s, end_turn`.
- The bot's /status, in the judge's line: the cloud model, today's calls and estimated
  spend, and how many times the local model judged instead since the start, with the last
  reason.
- Each verdict on the event (`intent.verdicts[]`) keeps `route` (`cloud`, `local`,
  `local: cloud auth`, `cloud: checked a local alert (…)`), its calls, tokens and cost.
- `vidette eval alerts` says who judged each verdict and what the priced calls cost.

| Problem | What happens | What to do |
|---|---|---|
| no key yet | the local model judges; a warning in the log, then every ten minutes | create the key file (step 2) |
| the SDK is not installed | the same, "install `vidette[anthropic]`" | step 1 |
| key rejected, no credit | the same, "rejected the API key" / "refused for billing" | check the key and the account |
| network down, timeout, 429, 5xx | retried by the SDK, then the local model | nothing; it resumes by itself |
| the day's calls or dollars spent | the local model until midnight | raise the cap, or let it be |
| over the cap with `on_budget: ask` | the bot asks once; it keeps judging up to 3x the cap | answer the question |
| switched off in Telegram | the local model until it is switched on | *Включить снова* |
| the vendor refuses the frames | the local model for that clip | nothing |
