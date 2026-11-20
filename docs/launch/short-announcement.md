# Short announcements (drafts, not posted)

## X

### Single post

Vidette: camera alerts you can answer. A vision model on your machine judges each clip
against rules you write in plain words; your 👍/👎 in Telegram tune what wakes you, and it
scores its own alerts on your clips.

Open source, early, no images yet.
github.com/baadev/vidette

### Thread

1/ Object detection for home cameras is good now. Notifications are still noisy, because
"a person is in the frame" is rarely the thing you care about. Vidette is an open-source
layer for the question after that: did something happen that I should know about?

2/ You write the rule in plain words: "wake us when someone tries to get in; ignore
passers-by, couriers, cats and headlights". A vision-language model names what happened
in each clip and the frames that show it. Your policy decides who is woken.

3/ The alert arrives in Telegram with those frames, the clip and a sentence on what the
judge saw. 👎 asks why, and the answer becomes a labelled clip. A few 👎 on one kind of
alert on one camera make it quieter, said with an Undo. Critical rules never go quiet.

4/ It measures itself. `vidette eval` runs the same judge over your labelled clips:
precision, recall, false alarms per day, with confidence intervals. `vidette eval alerts`
replays the alerts you rated through new settings before you switch them on.

5/ Local first. A cloud model is optional, only for clips with a person, with the local
model as the fallback and a daily cap that asks you in Telegram before it spends more.

6/ It is not an NVR. Frigate records and detects; Vidette reads its review items, or
a folder of clips. Development line, run it from a checkout, Apache-2.0. First numbers,
from one test deployment and 32 clips, are in the docs; they are not flattering.
github.com/baadev/vidette

## Telegram channel

**Vidette: camera alerts you can answer**

An open-source, self-hosted layer for home cameras. You write the rule in plain language,
a vision model on your own machine judges each clip against it, and the alert comes to
Telegram with the frames, the clip and a short explanation.

- 👍 / 👎 under each alert: your answers tune what wakes you, never past the rules you
  marked critical, and every step can be undone
- `vidette eval` measures the alerts on your own clips
- a cloud model only if you want one, only for clips with a person, with a daily cap that
  asks you first
- ask the bot: "where else was this person?"
- works on top of Frigate, or with a folder of clips

Early: a development line, no images yet, run from a checkout. Nothing leaves your
machine unless you configure it; Telegram itself is a cloud service, and the docs say
what passes through it.

https://github.com/baadev/vidette

## Notes for the poster

- Attach the drawn alert illustration (`docs/assets/telegram-alert.svg`, exported to
  PNG). It is labelled as an illustration; keep the label in the crop.
- No "first", "best", "only" or "smart". No numbers in the single post.
- Each post above is under 280 characters as written; X counts emoji and links its own
  way, so check its counter before posting.
- The order of the points follows the headline tier of the
  [feature ledger](feature-ledger.md); re-check it that week.
