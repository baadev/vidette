# ADR-0026: Local filters, a cloud model judges the candidates

- **Status:** accepted, amends 0009 (cloud stays opt-in) and 0021 (who judges a *now* clip)
- **Date:** 2026-11-20

## Context

On a test deployment the live judge is a 27B vision model on a shared local server. The
household rated 25 of the alerts it sent (4 right, 21 wrong), and `vidette eval alerts`
replayed them through the current pipeline: it would still send 1 of the 4 right alerts
and 7 of the 21 wrong ones. Two of the lost ones were staged attempts at a door that the
model called a passer-by. More suppression cannot fix that; the judge itself has to see
better.

A hosted model sees better, but sending every clip costs money and sends frames of the
street to a vendor all day. The pre-filter (ADR-0021) already decides, locally and before
any model, which clips have a person in them: about 790 a day of about 2,000 on that
deployment. Those are the clips that can become alerts.

Vidette's hosted backends so far all speak the OpenAI-compatible API. Anthropic's API
does not; its SDK does, with typed errors, retries and structured outputs.

## Decision

- **Routing, `understanding.judge.cloud_for: candidates`.** While the local model is the
  judge, a clip the pre-filter judges first for one of `candidates` (a person, a likely
  person, a lamp switching on, the camera's own person detection) goes to
  `understanding.vlm.cloud`; every other clip goes to the local model as before. With
  `escalate` (on by default), a local alert on any other clip is checked by the cloud
  before it wakes anyone. Off by default; without the pre-filter no clip is a candidate.
- **Never left unjudged for the cloud.** A cloud call that gets no answer (no key, no
  SDK, no network, a timeout, a refusal, the day's call or dollar budget spent) is judged
  by the local model instead, the verdict says so (`route`), the log says so (a warning
  the first time and every ten minutes, rate-limited), and /status counts it. A local
  alert the cloud cannot check, or is unsure about, still goes out.
- **One prompt.** The cloud judge is the same `VlmJudge` with another client: the same
  system prompt, policy, facts and frames. The policy, the part every call shares, comes
  first so a vendor with a prompt cache can cache it.
- **Anthropic through its own SDK, as an extra.** `preset: anthropic` in
  `understanding.vlm.cloud` selects `vidette.vlm.claude.ClaudeClient`, built on the
  official `anthropic` package, installed only with `vidette[anthropic]`. It is heavy by
  this project's rule: a native dependency (`jiter`, a Rust JSON parser) and about 34 MB
  installed with its dependencies, almost all of it the SDK's generated types. The default
  install and the Docker image do not have it. Structured outputs enforce the answer's
  JSON schema; `effort` (default `low`) bounds the model's thinking.
- **The key is read when a call is made**: `api_key`, else `api_key_file` (chmod 600,
  checked), else `$ANTHROPIC_API_KEY`. A missing key is a fallback, never a failed start.
  The key is passed explicitly, so no other credential on the machine is ever used, and it
  never appears in an error or a log line.
- **Privacy rules carried over unchanged**: a cloud judge hears "a person the household
  enrolled", never a name (people.md); it is sent the frames of the clip that the local
  judge would get, at most `frames_per_call` per call, never a reference photo, a face
  crop or an embedding. A test pins all three.
- **Money is visible.** Each call is logged with tokens (cached ones apart), images and
  estimated cost; the day's calls and spend are in the bot's /status; `max_usd_per_day`
  is a hard stop next to `max_calls_per_day`. Prices stay the user's: Vidette ships none.

## Consequences

- Frames of clips with people leave the house when this is on. That is the trade the
  owner of the deployment chose; it is opt-in, `vidette validate` says it, and nothing
  else (names, faces, reference photos, the database) goes with them.
- Cost scales with the candidates, not with the alerts: on the test deployment about
  1,070 calls a day. [cloud-judge.md](../../cloud-judge.md#what-it-costs) has the
  estimate per model; the default model is the cheapest current one with vision, so the
  whole stream of candidates stays affordable, and the eval decides whether a dearer one
  earns its price.
- The local model's load drops to the clips without a person (and the checks it still
  makes), which frees the shared server for deep analysis.
- Tripwire: if the cloud judge does not beat the local one on `vidette eval alerts` (right
  alerts kept, wrong ones removed), switch it off; if one stays above the other on
  repeated sets, make that one the default.

## Alternatives considered

- **Every clip to the cloud.** About two and a half times as many clips as the candidates,
  and frames of an empty street for nobody's benefit.
- **The local model first, the cloud only for its alerts.** Cheapest, and it would have kept
  the two lost door attempts lost: the local model called them passers-by.
- **A bigger local model.** The shared server has no room for one; measured before.
- **Raw HTTP to Anthropic's API.** No new dependency, since Vidette already has httpx, but
  it would re-implement retries, typed errors and request types the SDK keeps current; as
  an optional extra the 34 MB cost only those who turn the cloud judge on.
