# ADR-0044: Claude answers the chat, and the local model when it cannot

- **Status:** accepted, amends 0017 (the assistant's model), 0028 (one daily cap) and 0029
  (what `share_identities` covers)
- **Date:** 2026-11-29

## Context

The assistant of ADR-0017 answers questions typed to the bot ("video one minute before
that", "what happened at the gate after 9?") with one of the judge's endpoints, the local
one by default. On the test deployment that is a llama.cpp server with a 27B model and
2048-token slots, shared with the pre-filter and the live judge. An answer takes one to
three minutes there (docs/assistant.md: one tool call took about 50 s on a busy server),
the bot says so while it waits («⏳ Смотрю записи, локальная модель отвечает до пары
минут…»), tool results are cut to 700 characters to fit the slot, and a prompt over the
slot is cut and asked again.

The same deployment already runs the cloud judge on Claude Haiku (`understanding.vlm.cloud.preset:
anthropic`, ADR-0026) through Anthropic's own SDK, with a daily dollar cap that asks the
owner (ADR-0028) and an off switch. The config refused `assistant.backend: cloud` with
that preset, because the assistant spoke only the OpenAI-compatible tool format. The owner
asked for chat questions to be answered by Claude, and for a setting of who answers.

## Decision

- **Claude through the Messages API, with native tool use** (`vidette.assistant.claude`),
  when the assistant answers from the cloud and the cloud is the anthropic preset. The
  same tools, as Anthropic `tools` (name, description, `input_schema`); the `tool_use`
  blocks of an answer are run, two a round, and every one gets its `tool_result` in one
  user turn (a third is answered "not run" as an error). Claude's turns go back as they
  came, thinking included, and nothing sent is edited. The judge's client does the rest
  (`vidette.vlm.claude`): the key from `api_key`, `api_key_file` or `$ANTHROPIC_API_KEY`,
  read when it calls; the model, `max_output_tokens`, `effort`, timeout and the SDK's
  retries of `understanding.vlm.cloud`; the SDK's errors mapped the same way. Tool results
  may be 4,000 characters (700 on the local slot). Every other preset keeps the
  OpenAI-compatible path as it was. The validator no longer refuses the combination.
- **The prompt cache:** the tools and the part of the system prompt that does not change
  (the rules, the cameras) are marked for Anthropic's prompt cache; the time and the
  event the question replies to come after the mark.
- **One daily budget.** A call's estimated cost (from `understanding.vlm.cloud.prices`,
  cache reads and writes at their own prices) is added to the cloud's day in the ledger,
  the day the judge's `max_usd_per_day` reads, so the chat and the judge spend from one
  cap. Calls count under `assistant-cloud` against `assistant.max_calls_per_day`, not
  against the judge's `max_calls_per_day`. Before every call: the paid model switched off
  (`vlm.cloud.off`) or the day at `max_usd_per_day` means no call. With `on_budget: ask`
  a chat question stops at the owner's cap unless the owner answered «Продолжать» today;
  then, like the judge, at the safety stop (three times the cap). Chat spend that takes
  the day past the cap makes the bot ask, as the judge's spend does.
- **The local model when Claude cannot answer:** no key, no SDK, the network, a timeout,
  an HTTP error, a refusal, the switch off, the cap or the assistant's calls reached. The
  local model answers the question from the start, once, and the log says so at INFO
  (`assistant: Claude gave no answer (budget: …); the local model answers instead`). When
  the local model fails too, the reply is the error reply as before.
- **Who answers is a setting.** The config's `assistant.backend` is the default. `/chat`
  (or `/чат`) in an allowed chat says who answers, with two buttons, «Claude» and
  «Локальная» (English: «Claude», «Local»), the current one ticked; a tap stores
  `assistant.backend` in the database's meta table, edits the message and confirms it.
  `GET` and `PUT /api/v1/settings/assistant` read and store the same choice. `none` in the
  config is never overridden, and a stored `cloud` without a cloud section is ignored.
- **The placeholder says who is at work:** «⏳ Смотрю записи…» when Claude answers, the old
  words when the local model does (after a fallback too).
- **What Claude hears.** The question; the system prompt (the rules, camera ids and
  names, the time, the brief of the event the question replies to); what the tools
  return. Never a face, a crop, an embedding, a frame or a video: no tool returns one, and
  videos go to the chat. Names only with `understanding.vlm.cloud.share_identities: true`,
  and only the names of people enrolled in `people.dir`, as ADR-0029 lets the judge hear
  them; a name someone gave an anonymous identity never goes (Claude reads "familiar #3").
  This amends ADR-0029, whose switch did not cover the assistant: the household that
  agreed to send its names to Claude for the judge agreed to the same vendor and the same
  names. The quick answers (no model) keep showing names in the chat as
  `notifications.telegram.names` says.
- **Logged** at INFO by `vidette.assistant.claude`, each call: the model, tokens in (from
  the cache, to the cache), out, the estimated dollars, seconds and the stop reason.
  Never the question.

## Consequences

- Latency: Claude's answer should take seconds, not minutes. Not measured here yet; the
  log line of each call has its seconds. With the SDK's two retries and a 30 s timeout, a
  network that hangs can delay the local model's answer by about a minute and a half.
- Compute: questions answered by Claude leave the shared local slot to the pre-filter and
  the judge. Storage: one meta row, and `by` in each answer's row.
- Cost (an estimate, Haiku 5.5's prices of November 2026): a call is about 1,000 to 3,000
  tokens in, the tools and the rules (about 1,000) cached after the first round, and 100
  to 300 out with thinking at `effort: low`: about $0.0003; a question is one to four
  calls. At `assistant.max_calls_per_day` (300) that is about $0.10 a day at most. The
  cache needs 512 tokens on Haiku 5.5; on a model with a larger minimum (Haiku 4.5: 4,096)
  it silently does not apply.
- A question that fails half way on Claude is answered anew by the local model: tools it
  already ran run again (a `mark_event` is marked again; the videos of the first attempt
  are not sent).
- Prices unset: the cost is unknown and the cap cannot stop anything, as for the judge
  (`vidette validate` already warns).
- The questions' words reach Anthropic when Claude answers. `vidette validate` says so for
  `assistant.backend: cloud`; a choice made in `/chat` is the owner's, made in the chat.
- Tripwire: if the local model has to answer more than one question in ten (the log says
  why), or the chat's share of the day's spend passes a tenth of the cap, revisit the
  model, the cap or the default.

## Alternatives considered

- **Anthropic's OpenAI-compatible endpoint with the existing loop:** no control of the
  prompt cache and of thinking blocks, and the judge already has a native client to reuse.
- **A budget of the chat's own:** two caps to set and watch; the owner asked for one.
- **No answer when Claude cannot:** the local model is there and answers, only slower.
- **Claude whenever a cloud is configured, no switch:** the owner wants to choose, and some
  questions are better kept at home.
