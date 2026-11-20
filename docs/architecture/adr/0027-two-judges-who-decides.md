# ADR-0027: Two judges: who judges which clip, and who decides when they disagree

- **Status:** accepted, amends 0026 (its `cloud_for` and `escalate` keys are replaced)
- **Date:** 2026-11-20

## Context

ADR-0026 put a cloud model next to the local one: clips the pre-filter judges first for a
person go to the cloud, the rest to the local model, and with `escalate` a local alert on
any other clip is checked by the cloud, whose verdict then replaces it. On a test
deployment's 25 rated alerts the cloud judge kept 2 of 4 right alerts (the local one 1)
and let 4 of 21 wrong ones through (the local one 7). That is one set of 25. Whether the
cloud should overrule the local model, or only add its alerts, is not settled by it.

Both answers are legitimate. A household whose cameras record somewhere can afford a
missed alert and wants quiet: the better judge should silence the worse one. A household
whose cameras record nothing wants every alert either judge believes in, and a record of
who was right, before it lets one model silence the other. A product has both kinds of
users, and the same household moves from the second to the first once the record says
the cloud is good enough.

`escalate` covered one of these choices for one kind of clip. The rule "who wins when the
two disagree" belongs to the pair, not to a kind of clip, and it has to work when the two
answer seconds apart: the cloud in about two seconds, the local model on a shared server
in thirty to sixty, plus its queue.

## Decision

Two keys under `understanding.judge`, next to `candidates`:

- **`mode`**: who judges which clip.
  - `local` (the default): the local model, nothing to a cloud.
  - `cloud`: candidates go to the cloud, every other clip to the local model (ADR-0026).
  - `compare`: both judge every candidate.
  In `cloud` and `compare` a local alert on any other clip is checked by the cloud, so
  every alert that can go out has a second opinion.
- **`decides`**: who wins when both judged a clip and disagree.
  - `either` (the default): an alert from either one goes out, and the alert shows both
    opinions in one line. Nobody silences anybody.
  - `cloud` or `local`: that judge ranks above the other; its verdict stands, its "no"
    stops the other's alert, and its alert goes out though the other said no. When it
    has no opinion (no answer, or "can't tell"), the other's verdict counts.

That is the whole matrix: "rank A over B, suppress on disagreement" is `decides: A`;
"alert anyway, with a note" is `decides: either`. Priority and the disagreement rule are
one choice, because a rank only matters when it may silence.

**The cloud's verdict never waits for the local model.** In `compare` with `decides:
either` or `cloud`, a candidate's verdict is the cloud's, at once; the event is confirmed
or dismissed as usual and the alert goes out. The local model's opinion is a *second
opinion*: the verdict worker queues the clip (with the same frames, windows and face
check), and a loop of its own asks the local model one clip at a time, alerts first, then
the newest, through the same model slot and pace as every other local call. When it
answers, the two verdicts are weighed with `decides`, both are kept on the event
(`intent.verdicts[].opinions`), and:

- an alert already sent is edited (`event.updated`, marked `second_opinion`): its line
  goes from "local: still thinking" to the local model's answer; a higher level buzzes
  once more, as an early alert's whole clip does (ADR-0015);
- a clip the cloud dismissed, or could not tell, that the local model alerts on becomes a
  late alert with `decides: either` (`event.confirmed`); with `decides: cloud` it is only
  kept;
- a second opinion that cannot come within `max_age_s` (15 min) of the clip, fails, or is
  lost to a restart is kept as "no answer" (and an alert's line says so).

With `decides: local` the local verdict is the one that counts, so it is awaited, with
the cloud's asked at the same moment: the timing is the local model's, as in `local`.
Early windows (ADR-0015) are judged by the cloud alone; their whole clip gets both.

**One line on the alert.** When an event has both opinions, the alert gets one line
after the judge's description: `Claude: passer-by · local: at the door`, or `Claude and
local: at the door` when they agree, in the bot's language, with each scenario's title.
The cloud is called "Claude" for Anthropic's models, else "cloud". The rest of the alert
is unchanged; with one judge there is no line.

**The record.** /status gets a block for the last 24 hours and 7 days: clips compared,
agreed, an alert only from the cloud, only from the local model, without a second
opinion, and the household's marks split by whose call they agreed with. `vidette eval
alerts --opinions` scores the three ways of deciding (either, cloud decides, local
decides) on the rated alerts from the opinions kept live, without calling a model; a
replay in `compare` mode scores them the same way.

`cloud_for` and `escalate` are rejected with the replacement in the message
(`cloud_for: candidates` → `mode: cloud`; `escalate: true` → `decides: cloud`).

## Consequences

- **Compute.** In `compare` the local model judges every candidate again, as before
  ADR-0026: on the test deployment about 790 clips a day, about 1.4 calls each. Its slot
  is busier, so the pre-filter's `later` clips and deep analysis get less of it (deep
  analysis waits while second opinions are queued). The cloud's calls do not change.
- **Latency.** No alert waits for the slower judge. A clip judged by the local model as
  before (a vehicle, incident mode) may wait for one second-opinion call in the shared
  slot, as it waited for candidates before ADR-0026. A late alert from the local model
  comes when it answers: up to its queue, never later than `max_age_s`.
- **Storage.** Two opinions of about 300 bytes on each candidate's event.
- `decides: either` is the safer default for a product: a second judge never silences
  the first unless the household says so, in line with failing toward alerting
  (ADR-0012). It makes `mode: cloud` slightly louder than ADR-0026's default (`escalate:
  true`): a local alert on a non-candidate the cloud disagrees with still goes out.
- Tripwire: after a week of `compare`, `vidette eval alerts --opinions` decides. If
  "cloud decides" keeps every right alert that "either" keeps and removes wrong ones,
  switch to `decides: cloud` (and `mode: cloud` to free the local model); if it loses a
  right alert, keep `either` and look at that clip.

## Alternatives considered

- **A ranked list of judges with per-pair rules.** Covers three judges and more; nobody
  has two clouds and a local model, and the config would need a page of explanation.
- **Wait for both before deciding, with a deadline.** Every candidate would wait for the
  local model's queue, which is the latency the cloud judge was brought in to remove.
- **Keep `escalate` and add a `suppress` flag.** Two booleans for one choice, and they
  would still not say what happens on a candidate when both judge it.
- **Record the local opinion only, never alert on it.** That is `decides: cloud`; a
  household that records nothing asked for the other.
