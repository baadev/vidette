# Questions in plain words, and MCP

Write to the bot as you would to a person: "Where else was this person?", "Send the video
from the other cameras at that moment" (as a reply to an alert, so the alert is the
context), "What happened at the gate after 9?", "Today's digest". A small assistant answers
briefly, in the bot's `language` (English or Russian; it understands both), with videos
when you asked for them. The same tools are open to an
assistant on your own machine over MCP. Design:
[ADR-0017](architecture/adr/0017-subject-frames-other-cameras-and-questions.md); Claude
for the chat: [ADR-0044](architecture/adr/0044-claude-answers-the-chat.md).

Status: 🚧 built and tested against a fake Telegram API and a fake model; run against the
real local model on a test deployment's events. Answers from a model shared with other work
take one to three minutes. Claude (the anthropic preset) is tested against a stub of
Anthropic's SDK only; its first real calls log their tokens, cost and seconds.

## What it can do

| Tool | Answers |
|---|---|
| `find_events` | events in a period, on a camera, of a scenario, alerts only, or with one identity's face |
| `event_detail` | one event: what the judge saw, the level, faces, your answer |
| `clips_at` | what every camera recorded around a moment ([other-cameras.md](other-cameras.md)) |
| `identity_sightings` | where and when an anonymous identity was seen (by face) |
| `send_clips` | the mosaic of every camera at that moment, sent to the chat; with `before`/`after` (seconds, default `cross_camera.before`/`.after`) a longer or earlier window; with `quality: high` or `cameras`, each camera's own recording instead ([other-cameras.md](other-cameras.md#each-camera-as-it-recorded)); with `whole`, one continuous video of the whole time a person was there ([other-cameras.md](other-cameras.md#the-whole-stay)) |
| `mark_event` | the same as the alert's buttons: right, false (with a reason), not sure; `test`: right, staged by one of us |
| `today` | today's digest |

Anything else gets a short list of what it can do. It never describes how people look,
and two clips are «the same person» only when a face says so.

**A time with no clip is not a time nobody was there.** A camera records on motion (a
battery camera only when it wakes), and a person standing still makes none. Asked for a
time no clip of a camera covers, `clips_at` and `send_clips` say so in the bot's language
(`no_clip`): that camera has no clip for that span, why someone may still have been there
unrecorded, and its nearest clips before and after (within two hours). The model is told
to pass that on and never to say a camera "saw" or "registered" nothing. (15.12, a test
deployment: a man stood still by a fence for a minute and a half between two street
clips; asked for that minute, the bot said the camera had registered nothing.) Where a
camera keeps a ring, the [presence watch](presence.md) keeps such a stay on video.

**Four questions skip the model** and answer in seconds: the whole stay of the person in
the alert you replied to («полное видео», «от начала до конца», [other-cameras.md](other-cameras.md#the-whole-stay)),
the other cameras at the moment of that alert (from its [incident links](incidents.md) when
it has them, with the same person's clips), where else the person in it was seen, and
today's digest. Everything else goes to the model with the tools, at most `max_steps` rounds. A
video asked for with details the quick answer cannot honour ("in high quality", "the
original", "30 seconds before and after", "10 seconds more", "later") goes to the model
too, which passes them to `send_clips`. Cameras can be named by their id or by the name
the bot shows; an unknown one is answered with the list.

A prompt over the model's slot (a question plus long tool results) is not given up on: the
tool results are cut so the prompt leaves room for the answer, and the model is asked
again, at most twice.

"It was me, a test" (a test word with "it was me" or "right", in English or Russian) in a
reply to an alert marks it right and as a test: never a false alarm for
[calibration](calibration.md). The rest of the message is answered as usual.

Only words reach the chat: a tool call or a tool's result the model copied into its
answer, special tokens and bare JSON are removed; a tool call written as text is run; an
answer with nothing left is asked for once more, then given plainly from the facts.

## The model

```yaml
assistant:
  enabled: true
  backend: local            # local | cloud | none: the default; /chat in the bot changes it
  max_calls_per_day: 300    # per backend
  max_steps: 3              # tool rounds before it must answer
  timeout_s: 300            # one call to the local model; a shared server queues
```

`backend` is the default. The bot's `/chat` (below) and `PUT /api/v1/settings/assistant`
store another choice in the database, which wins until changed again; `none` here is
never overridden.

`local` is the judge's own server (`understanding.vlm.local`), any OpenAI-compatible one
with tool calls (llama.cpp's `llama-server --jinja`, Ollama, vLLM); a server without tool
calls gets the tools as a JSON-action prompt instead. Measured with a 27B model on a
llama-server shared with other work (6 slots of 2048 tokens): one tool call took about
50 s when the server was busy. The prompt, the tool list and the results are kept under
about 2000 tokens.

`cloud` (`understanding.vlm.cloud`) is opt-in: your questions and what the tools found go
to that vendor. No face crop, embedding or frame is ever sent; videos go to the chat,
never to the model. Names: enrolled people are "one of us" and identities "#12", unless
the household turned on `understanding.vlm.cloud.share_identities` for the cloud judge
([ADR-0029](architecture/adr/0029-cloud-judge-may-know-the-household.md)): then the cloud
model hears the names of the people enrolled in `people.dir` too (with
`notifications.telegram.names` on, as for the local model), and still never a name someone
gave an anonymous identity. `vidette validate` says so while it is on.

### Claude (the anthropic preset)

With `understanding.vlm.cloud.preset: anthropic` the assistant asks Claude through
Anthropic's Messages API with native tool use, with the judge's own client: the same key
(`api_key`, `api_key_file` or `$ANTHROPIC_API_KEY`, read when it calls), `model`,
`max_output_tokens`, `effort`, `timeout_s` and `max_retries`
([cloud-judge.md](cloud-judge.md#the-model)). The tools and the unchanging part of the
system prompt are marked for Anthropic's prompt cache. Tool results may be 4,000
characters (700 on the local slot). Other presets use the OpenAI-compatible tool calls
above.

- **One budget with the judge.** Each call's estimated cost, from
  `understanding.vlm.cloud.prices`, counts in the cloud's day, the same day the judge's
  `max_usd_per_day` reads. Calls count against `assistant.max_calls_per_day`, not the
  judge's. No call while the paid model is switched off
  ([cloud-judge.md](cloud-judge.md#when-the-days-cap-is-reached)) or once the day reached
  `max_usd_per_day`; with `on_budget: ask`, past the cap only after the owner pressed
  «Продолжать» that day, up to the safety stop (three times the cap). Chat spend that
  crosses the cap makes the bot ask, as the judge's does.
- **When Claude cannot answer** (no key, no SDK, the network, a timeout, an HTTP error, a
  refusal, the switch off, a cap reached), the local model answers the question from the
  start, once, and the log says why at INFO. When the local model fails too, the bot says
  the model did not answer.
- **Logged** at INFO, each call (`vidette.assistant.claude`): the model, tokens in (from
  the cache, to the cache), out, the estimated dollars, seconds and the stop reason; never
  the question.

## In Telegram

- Only allowed chats; a message from anyone else is ignored.
- A reply to an alert, to its album or to the bot's answer about it makes that event the
  context. Without a reply, ask with a time ("what happened at 9:40?").
- After four seconds without an answer the bot says it is looking («⏳ Смотрю записи…»
  while Claude answers, «⏳ Смотрю записи, локальная модель отвечает до пары минут…» while
  the local model does); the answer comes as a new message (it buzzes), videos as replies
  to it.
- `/chat` (or `/чат`) says who answers questions, with two buttons, «Claude» and
  «Локальная» (English: «Claude», «Local»), the current one ticked. A tap switches and
  says so; the choice is stored in the database (`assistant.backend` in the meta table)
  and outlives a restart. While the paid model is switched off or over its cap, `/chat`
  says the local model answers for now. Without a cloud section there is nothing to
  switch to, and `/chat` says so.
- One question at a time (the model is shared); messages older than ten minutes (sent
  while the service was down) are not answered.

## MCP

The read-only tools (`find_events`, `event_detail`, `clips_at`, `identity_sightings`,
`today`) at `POST /api/v1/mcp`: MCP's streamable HTTP transport in its simplest form (one
JSON-RPC request per POST, a JSON answer, no sessions). Behind the API's own auth: a token
with `read:events`. On the server's own address, 127.0.0.1 by default. No names in results
(an MCP client may hand them to a cloud model); videos are API links
(`/api/v1/events/{id}/clip.mp4`, `…/linked.mp4`).

```bash
# a token with read:events (log in first; the session cookie lands in cookies.txt)
curl -s -c cookies.txt -H 'content-type: application/json' \
  -d '{"username":"admin","password":"…"}' http://127.0.0.1:8642/api/v1/auth/login
curl -s -b cookies.txt -H 'content-type: application/json' \
  -d '{"name":"mcp","scopes":["read:events"]}' http://127.0.0.1:8642/api/v1/auth/tokens
# then, for example in Claude Code:
claude mcp add --transport http vidette http://127.0.0.1:8642/api/v1/mcp \
  --header "Authorization: Bearer vd_…"
```

## Budgets

| | |
|---|---|
| Compute | none here; the model's server does the work: 1 to 4 calls a question |
| Storage | one row per answer (`telegram_messages`, kind `answer`, with who answered); the /chat choice, one meta row |
| Network | to the model's server (local by default; Anthropic when Claude answers); to Telegram, the answer and any video |
| Latency | quick answers: seconds; the local model: its queue, about 1 to 3 minutes on a shared server; Claude: not measured here yet (each call logs its seconds) |
| Cost | Claude: estimated about $0.0003 a call with Haiku 5.5, 1 to 4 calls a question; counted in the cloud judge's daily cap |
