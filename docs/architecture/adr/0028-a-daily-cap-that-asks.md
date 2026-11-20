# ADR-0028: The cloud's daily cap can ask the owner instead of stopping

- **Status:** accepted, amends 0026 (what `max_usd_per_day` does)
- **Date:** 2026-11-20

## Context

ADR-0026 made `max_usd_per_day` a hard stop: past it, the cloud judge is not called until
midnight and the local model judges every clip. On the test deployment the owner set the
cap at two dollars, about three times the estimated day, and said he does not want the
better judge to switch itself off on a busy day without him knowing: he would rather be
told and decide. Other deployments may want the opposite: a cap that is a cap, with
nobody to ask, and no bill they did not expect.

The service already has a channel to the owner with buttons (the Telegram bot, ADR-0013)
and a fallback for a cloud that gives no answer (the local model, ADR-0026).

## Decision

- **`understanding.vlm.cloud.on_budget: stop | ask`, default `stop`.** `stop` is ADR-0026's
  behaviour. `ask`: reaching `max_usd_per_day` does not stop the cloud; the bot sends one
  message that day to the first chat of `allowed_chats` (the owner), in its alerts topic
  where the calibration notices go, with two buttons: keep going, or switch the paid
  model off. Keep going: no more questions that day. Off: see below.
- **A fixed safety stop at three times the cap.** A question nobody reads (a phone at the
  bottom of a bag, a holiday) costs at most three caps a day; then the cloud stops until
  midnight as with `stop`. One constant (`ASK_HARD_STOP_TIMES`), not a key: anyone who
  wants another multiple can raise the cap.
- **The off switch is the owner's, stored in the database** (`vlm.cloud.off`), so it
  survives a restart and a config reload. While it is off every paid call is refused before
  anything is sent (`VlmError("off")`): a clip routed to the cloud is judged by the local
  model (ADR-0026's fallback, logged and counted), a System-page choice of the cloud
  judges locally, deep analysis on the cloud fails its jobs until it is on again. It is
  switched on again by a button, under the off message and under a notice /status adds
  while it is off. Never by itself: an expense the owner turned off stays off.
- **No bot, no question.** `ask` needs `notifications.telegram`; without it `ask` works as
  `stop` and `vidette validate` says so. A question Telegram did not take is asked again
  with the next priced call after five minutes; a question that went out is stored, so a
  restart never asks twice in a day.
- Only the live judge's spend is watched (the ledger's `cloud` day). Deep analysis counts
  its cloud calls apart (ADR-0019) and stops at the safety stop.

## Consequences

- The default stays a hard stop: someone who installs Vidette and never sets up the bot
  never spends more than the cap they wrote. Choosing `ask` is choosing to spend up to
  three caps on a day nobody answers.
- One more meta key and one more kind of button; the bot's buttons stay in one handler.
- The cap is checked against the estimate Vidette makes from the configured prices, not
  against the vendor's bill (ADR-0026): a wrong price makes the question come early or
  late.
- Tripwire: if the owner answers "keep going" to most questions, the cap is too low for
  the deployment and should be raised instead; if the safety stop is reached on a day
  nobody answered, consider asking the second recipient too.

## Alternatives considered

- **Make `ask` the default.** A public install without the bot would behave as `stop`
  anyway, and one with the bot would spend up to three caps without the owner having
  chosen that: a surprise bill is the failure this key exists to prevent.
- **Ask every recipient.** The cost is the owner's decision; the other recipients get the
  alerts, not the bill.
- **No safety stop in `ask` mode.** A runaway (a wrong model name, a storm of clips) with
  nobody answering would have no ceiling at all.
- **A web page switch.** The bot is where the question is asked and where the owner is;
  the System page can follow when there is a need.
