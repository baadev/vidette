# Short announcements (drafts, not posted)

## X

### Single post

Vidette: write your camera alert rules in plain language. A vision model on your own
machine judges each clip, explains the verdict, and alerts you in Telegram. It sits on
top of Frigate, and ships a tool that scores its own alerts.

Open source, early, no images yet.
github.com/baadev/vidette

### Thread

1/ Object detection for home cameras is good now. Notifications are still noisy, because
"a person is in the frame" is rarely the thing you care about. Vidette is an open-source
layer for the question after that: did something happen that I should know about?

2/ You write the rule in plain words: "wake us when someone tries to get in; ignore
passers-by, couriers, cats and headlights". A vision-language model on your own machine
names what happened in each clip. Your policy decides who is woken.

3/ The alert arrives in Telegram with the frames that show the subject, the clip, and a
sentence on what the judge saw. 👍 / 👎 under it becomes a label and tunes later alerts.
You can ask the bot questions about what the cameras saw.

4/ It is not an NVR. Frigate records and detects; Vidette reads its review items. For
cameras Frigate cannot use, it keeps motion clips in a folder.

5/ `vidette eval` runs the same judge over your labelled clips: precision, recall, false
alarms per day, with confidence intervals. First numbers, from one test deployment and
32 clips, are in the docs. They are not flattering, and too few to generalise.

6/ Local-first, no telemetry, no account, Apache-2.0. A development line: run it from a
checkout.
github.com/baadev/vidette

## Telegram channel

**Vidette: camera alerts that say what happened**

An open-source, self-hosted layer for home cameras. You write the rule in plain language,
a vision model on your own machine judges each clip against it, and the alert comes to
Telegram with the frames, the clip and a short explanation.

- 👍 / 👎 under each alert: your answers tune what wakes you next
- ask the bot: "where else was this person?"
- several cameras, one incident
- works on top of Frigate, or with a folder of clips
- `vidette eval` measures the alerts on your own clips

Early: a development line, no images yet, run from a checkout. Nothing leaves your
machine unless you configure it; Telegram itself is a cloud service, and the docs say
what passes through it.

https://github.com/baadev/vidette

## Notes for the poster

- Attach the drawn alert illustration (`docs/assets/telegram-alert.svg`, exported to
  PNG). It is labelled as an illustration; keep the label in the crop.
- No "first", "best" or "smart". No numbers in the single post.
