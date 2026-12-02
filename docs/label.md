# Labelling clips: drafts by a model, review on a phone

Hand-labelling 50 clips is the step nobody gets to. `vidette label` lets a VLM draft
every label; you then look at the clips one at a time in the Telegram bot (`/label`: a
short video, the model's guess, a few buttons) and each tap is a reviewed label. Without
the bot, the drafts go on contact sheets and a one-line reply such as `3 courier, 7
alert, rest ok` applies your corrections.

Drafts are never ground truth on their own: `vidette eval` does not score them until you
have reviewed them, and the report says how many truth labels are model drafts you
accepted unchanged.

Status: ✅ drafting, the bot's one-clip review, sheets and replies, tested with a fake
OpenAI-compatible model and a fake Bot API; drafting runs with a local model on real
clips, the bot's review on a test deployment.

## The loop

```bash
cd vidette/server               # in your checkout

# 1. Draft every clip under clips/ that has no entry yet (default backend: see vlm.md)
uv run vidette label draft ~/vidette-data/front-door
#   drafting with vlm-local: qwen2.5vl:7b at localhost:11434 (/Users/you/.config/vidette/vidette.yaml)
#     Frames stay on this machine (localhost:11434).
#     #1 20261114-210304: courier_at_door (silent, 82%) A man leaves a box by the door.
#     #2 20261114-213011: door_handle_attempt (ALERT, 64%) A person pulls the handle.
#     …
#   added 9 entries (#1-#9) to labels.yaml: 9 drafted, 0 without a draft
#   review them in the bot with /label, or on contact sheets: vidette label sheets …

# 2. Review: /label in the Telegram bot, one clip at a time (below). What it will offer:
uv run vidette label queue ~/vidette-data/front-door ~/vidette-data/yard

# 3. Measure
uv run vidette eval ~/vidette-data/front-door --judge always --judge vlm-local
```

Run step 1 whenever the collector has added clips: it only touches clips without an
entry and gives them the next numbers. With `vidette serve` running, deep analysis adds
the clips where two judges disagreed to the same queue ([deep.md](deep.md)).

## In Telegram: one clip at a time

`/label` in the bot (or `/разметка` with a Russian bot) starts a session: the newest
`review.batch` clips of the queue (10 by default), one message each:

```text
[a 12-second video around the moment]
🏷 3 из 10 · Двор · 15.01 10:05 · слабая камера
Похоже: курьер у двери. Человек подходит к двери и оставляет пакет.
[ ок ] [ тревога ] [ курьер ]
[ свои ] [ животное ] [ другое ]
```

| Button | The label |
|---|---|
| ok | the model's guess is right (`N ok`); not shown when the model had no guess |
| alert | the guess, if it is a scenario that alerts; else the only alerting one; else a choice of them |
| courier, ours, animal | `courier_at_door`, `household_member`, `animal` |
| other | the bot asks "what is it?": a scenario's name, alias or title is that scenario, "don't know" leaves it unlabelled (reviewed, not scored), anything else is `other` with your words as the entry's `notes` |

An answer goes through the same code as a contact sheet's reply, into the same
`labels.yaml`, so `vidette eval` reads it the same way. The message is edited to
"✓ courier" and loses its answer buttons (a second tap changes nothing), and the next
clip comes. Buttons on an older message still work. When the session ends the bot says how
many still wait; `/label` again starts the next batch, or continues one that was
interrupted (a restart of the service included).

### Correcting an answer

A tap on the wrong button is fixed under the same message. An answered clip keeps one
button, "↩️ correct" ("↩️ исправить"):

```text
🏷 3 из 10 · Двор · 15.01 10:05 · слабая камера
Похоже: курьер у двери. Человек подходит к двери и оставляет пакет.
✓ животное
[ ↩️ исправить ]
```

It brings back the six buttons for that clip. The next answer overwrites the label with
the same edit as `vidette label apply DIR "N word"`: the result is the entry you would
get from a corrected reply, status `reviewed`, the model's draft kept. The message then
reads "✓ свои" with "↩️ correct" under it again. "Other" asks for a few words, as it does
for a first answer; a note it writes replaces the entry's `notes`, and other answers
leave `notes` as they are, as `label apply` does.

- **Once per tap.** "↩️ correct" opens one correction; the first answer closes it, so a
  double tap, or a tap on a stale button, says "already marked" and writes nothing.
- **No new clip.** The session has moved on; a correction does not send the next clip or
  change which one is on screen.
- **48 hours.** "↩️ correct" works for 48 hours after the last answer given on that message
  (a correction restarts the 48 hours). After that a tap only removes the button and says
  to use `vidette label apply`; six buttons left open past the window answer "already
  marked" and close. There is no record of when a label was used by `vidette eval` or for
  training to stop at instead: `eval` reads `labels.yaml` afresh on every run, so a later
  correction is simply measured from then on. The window is a fixed 48 hours, not a
  setting.
- **What counts.** Only answers given in the bot have the button; a clip answered on a
  contact sheet or with `label apply` is corrected the same way, by `label apply`.

The answers open to correction (message, entry, time, whether "↩️ correct" was tapped)
are kept in the database next to the session, one small record per chat that sheds
answers older than 48 hours, so a restart keeps them.

The video is the part of the recording around what the judge saw (from `clip_pad`
before the person is first seen to `clip_pad` after, as under an alert,
[telegram.md](telegram.md#the-clip)), at most `review.clip_max` (15 s), re-encoded to
H.264 with the short side at most 720 px, with the camera's sound when it recorded any
([ADR-0046](architecture/adr/0046-sound-and-the-whole-stay.md)): a few hundred kilobytes that
play inline on any phone, whatever the camera sent (a 4K H.265 stream copy would not).
Excerpts are kept with the alert excerpts for three days.

Optionally the bot offers clips once a day: with `review.offer: 3` and `review.offer_at:
"19:00"` it asks "12 clips wait to be labelled. Look at 3?" at seven in the evening,
only when something waits, at most once a day, and never before 09:00 or after
midnight (the setting refuses earlier or later times). `vidette telegram label` starts a
session from the command line, as `/label` would; the running service answers its
buttons.

Settings (`notifications.telegram.review`, [configuration.md](configuration.md#notificationstelegram)):
`enabled`, `batch`, `clip_max`, `offer`, `offer_at`, `chats` (`first`: only the first
allowed chat reviews; `all`), and what is offered by the camera that recorded it:
`quality`, `devices`, `replaced` (next section).

## Cameras: what recorded each clip

A dataset says once per camera what hardware fed it and since when, under `devices:` in
`labels.yaml`. Every entry gets its device from that by its camera and time, so a camera
swapped for a better one splits its clips into before and after without a list of files:

```yaml
devices:
  porch:
    - {vendor: eufy, until: 2026-01-15T10:00:00Z}
    - {vendor: reolink, model: RLC-510A, since: 2026-01-15T10:00:00Z}
  yard:
    - {vendor: eufy, replaced: true}   # still recording, about to be swapped
```

- **Picture quality** is `weak`, `good` or `unknown`: said in the period (`quality:`),
  or known for the vendor. Battery cameras behind a Eufy base station wake a second or
  more after the motion, stream about 1 Mbit/s and smear faces at a few metres: `weak`.
  Anything else is `unknown` until you say.
- **Replaced** hardware (a period with `until`, or `replaced: true` for one about to go)
  keeps its clips and labels: nothing is deleted. Its clips are no longer offered for
  review, and `vidette eval --quality weak` measures them on their own: the case of a
  household with a poor camera.
- The bot's review offers every camera but replaced ones by default; `review.quality`,
  `review.devices` and `review.replaced` narrow or widen that. `vidette eval` and
  `vidette eval alerts` take `--quality` and `--device` (vendor or model) the same way,
  so a set measured on the new cameras alone is `vidette eval DIR --device reolink`.

```bash
uv run vidette label devices ~/vidette-data/porch           # what recorded what, counts
uv run vidette label devices ~/vidette-data/porch --vendor reolink --model RLC-510A \
    --since 2026-01-15T10:00                                  # the day you swap it
uv run vidette label queue ~/vidette-data/* --quality good    # what the bot would offer
```

`label devices --vendor` ends the camera's open period where the new one starts and
rewrites only the `devices:` block. A time without an offset is local time there; in
the file, as everywhere in a dataset, a time without an offset is UTC.

## What a draft looks like

The first run creates `labels.yaml` with the starter vocabulary (passer-by, courier,
visitor, door handle, lingering, household member, cat, dog, animal, passing car,
headlights, night noise) and one policy, `entry-interest`; edit both to fit your place
before drafting. Each clip becomes an entry like this:

```yaml
  - id: 20261114-210304
    scenario: courier_at_door        # the model's proposal, not truth yet
    status: draft                    # → reviewed after your reply
    number: 12                       # the big number on the contact sheet
    camera: front_door
    at: 2026-11-14T21:03:04+02:00
    duration_s: 34.2
    media: [clips/20261114-210304.mp4, frames/20261114-210304/1.jpg, …]
    draft:
      by: "vlm-local qwen2.5vl:7b"
      at: 2026-11-14T22:10:00+02:00
      scenario: courier_at_door
      alert: false                   # under the first policy, for your eye only
      description: "A man in a uniform leaves a box by the door and walks back to a van."
      confidence: 0.82
```

The labeller asks the model which of the set's scenarios happened (with their meanings),
not whether to alert: the draft is a proposed fact, and the policy's `alert_on` turns
facts into alert or silent exactly as it does for hand labels. If no scenario fits, the
model may say `unclear`; such entries stay `unlabelled` until you name them.

Everything you wrote by hand in `labels.yaml` (comments, your own entries, the order)
is left as it is: the tool appends entries and rewrites only the blocks it numbered, and
refuses any edit that would make the file invalid (the previous version is kept as
`labels.yaml.bak`).

## Faces

With [known people](people.md) on (`people.enabled`, or `label draft --people`), each new
clip goes through the local face check before it is drafted: the labeller hears who was
recognized, the report lands in the clip's sidecar, and the cell's last line lists the
faces (`faces: 1 Sam .71  2 ? .28`). Answer who a face is in the same reply: `5 Sam`,
`5.2 Robin` when the clip shows several faces, `5 stranger` (`чужой`), `5.2 ?` for "not
sure". `5 ?` alone still leaves the scenario unlabelled.

## Contact sheets

For review without the bot: `vidette label sheets DIR` (or `label draft --sheets`) draws
the entries still waiting onto sheets. `review/sheet-0001-0008.png`: 8 clips per sheet (`--per-sheet 8` to `12`), two columns,
1080 px wide. Each cell has the review number in a large badge (red: the draft would
alert; grey: silent; amber: unclear or no draft), the proposed scenario and confidence,
four key frames in time order, the time, length and camera, and the model's one-line
description. Send the PNG to a phone **as a file**, not as a photo: messengers shrink
photos to about 1280 px, which turns the description text into mush.

## The reply

| You write | What happens |
|---|---|
| `3 ok` (`ок`, `верно`, `да`, `+`) | the draft is accepted |
| `5 courier` (`курьер`, `courier_at_door`) | the scenario is set; ids, `door handle` with spaces and aliases all work |
| `7 alert` (`тревога`) | accepted if the draft already alerts; otherwise set to the only alerting scenario, or refused with the candidates if there are several |
| `8 silent` (`тихо`) | the same for silent scenarios |
| `9 ?` (`не знаю`, `skip`) | left unlabelled, marked reviewed, not scored |
| `rest ok` (`остальные ок`, `все ок`) | every other numbered draft with a proposal is accepted |

Commas separate items, but `3 курьер 7 тревога` works too. Built-in aliases cover the
starter vocabulary in English and Russian (`кот`, `фары`, `прохожий`, `ручка`, …); add
your own under `aliases:` in `labels.yaml`. Nothing is written unless the whole reply
makes sense: one typo returns the list of problems and changes nothing. `--dry-run`
shows what would change.

You can correct an entry again later by its number; reviewed entries keep the model's
draft, so the eval report can say how many truth labels are drafts accepted unchanged.
That number is the honest measure of how much the truth leans on the model being judged.

## From the alert buttons

The buttons under a [Telegram alert](telegram.md#the-buttons) are replies too: 👍 sets the
scenario the judge named, 👎 sets `other`, "Не знаю" is `?`, "Это свой" is
`household_member` and a face answer. They go through the same code as `vidette label
apply`; a clip without an entry gets one (with the live verdict as its draft), and the
policy's scenarios are added to the vocabulary if they are missing.

## Without a model

`--no-vlm`, or a model that cannot be reached (Ollama not running, budget spent, bad
key), still gives every clip a number and a place on a sheet, marked "no draft: name it".
Labelling by number works the same way: `1 cat, 2 passer, 3 courier`.

## Observed hours

If the folder was filled by `vidette collect`, each `label draft` refreshes
`observed_hours` from the collector's watched time (the line ends in
`# vidette-managed`). A value you set by hand, without that marker, is never changed.
