# Telegram: alerts with buttons that teach, the day's digest, three commands

The Telegram bot is how a verdict reaches a phone. An alert is an album (the frames that
show the person or the thing it is about, and the clip) and a short text: the camera, the
time, what the judge saw, who the face check recognized, and four buttons. Each tap is
recorded as feedback on the event and, for clips in a dataset folder, as a reviewed label
for `vidette eval`; a 👎 asks why. In the evening, a short digest of the day when
something needs a look, and on request any time. Design and guardrails:
[ADR-0013](architecture/adr/0013-telegram-bot.md),
[ADR-0017](architecture/adr/0017-subject-frames-other-cameras-and-questions.md).

Status: 🚧 everything below is built and tested against a fake Telegram API (no network);
run live with clip-folder cameras and a local judge. No accuracy figure exists for any policy; that needs `vidette eval` on labelled
clips, which the buttons now help collect.

## Set up

1. **Create a bot** with [@BotFather](https://t.me/BotFather) and keep its token out of
   the config. If you want topics ("Alerts", "Digest") in a private chat, turn on topics
   for the bot in BotFather and create them in the chat.
2. **A `KEY=VALUE` file, readable by you only**, with the token for now. Open it in an
   editor rather than pasting the token into a command line, where the shell's history
   keeps it:

   ```bash
   mkdir -p ~/.config/vidette
   touch ~/.config/vidette/telegram.env && chmod 600 ~/.config/vidette/telegram.env
   ${EDITOR:-nano} ~/.config/vidette/telegram.env
   #   VIDETTE_TELEGRAM_BOT_TOKEN=<token from BotFather>
   ```

   `vidette serve --env-file` reads it as plain assignments, not shell: `;` and `$` in a
   value are kept as they are. Variables already set in the environment win.
3. **The chat ids.** Everyone who may use the bot writes to it once (in a group, mention
   the bot; in a chat with topics, write in each topic the bot should use). Then, while
   no `vidette serve` runs for this bot:

   ```bash
   cd vidette/server               # in your checkout
   uv run vidette telegram --env-file ~/.config/vidette/telegram.env chats
   #   bot      @your_bot
   #   chats    that wrote to the bot (id, type, name, topics seen):
   #     111111111  private  Sam  topics: 2, 3
   #   For the env file: VIDETTE_TELEGRAM_ALLOWED_CHATS=111111111
   ```

   It reads the messages Telegram keeps for a bot (up to 24 hours) without confirming
   them, and needs only the token. Add the ids, and the topic ids if you use topics, to
   the same file:

   ```
   VIDETTE_TELEGRAM_ALLOWED_CHATS=111111111,222222222
   VIDETTE_TELEGRAM_TOPICS=111111111:alerts=2,digest=3;222222222:alerts=2,digest=3
   ```
4. **The config.** Keep the service's config in its own file (here
   `~/.config/vidette/serve.yaml`): the command-line tools read
   `~/.config/vidette/vidette.yaml` by default, and a `${VAR}` they cannot resolve stops
   them.

   ```yaml
   notifications:
     telegram:
       token: ${VIDETTE_TELEGRAM_BOT_TOKEN}
       allowed_chats: ${VIDETTE_TELEGRAM_ALLOWED_CHATS}   # "id,id" or a YAML list
       topics: ${VIDETTE_TELEGRAM_TOPICS}                 # "<chat>:alerts=<t>,digest=<t>;…"
       recipients: first      # first: a trial, only the first chat gets alerts; all: everyone
       language: en           # en (default) | ru
       names: false           # true: "one of us: Sam" and the name buttons (privacy below)
       camera_names: {front_door: Front door}
   ```

5. **Check, then send one test alert** on a real clip (the judge and the face check run as
   they would live; the message is marked as a test and says where the routing would have
   put it):

   ```bash
   cd vidette/server               # in your checkout
   uv run vidette telegram --config ~/.config/vidette/serve.yaml \
     --env-file ~/.config/vidette/telegram.env check
   #   bot      @your_bot
   #   chats    2 allowed, 1 get alerts (recipients: first)
   #     chat 1: gets alerts; alerts topic set, digest topic set
   uv run vidette telegram --config ~/.config/vidette/serve.yaml \
     --env-file ~/.config/vidette/telegram.env try ~/vidette-data/porch/clips/20260115-101500.mp4
   ```

   Its buttons are answered by the running `vidette serve`, which shares the database.
6. **Run the service.** On a Mac, [deploy/macos/dev.vidette.serve.plist](../deploy/macos/dev.vidette.serve.plist)
   runs `vidette serve` under launchd with the env file; its header has the install, stop
   and log commands.

## Levels: who wakes for what

A policy with `levels` asks the judge to name the one scenario that fits (or `other`);
the scenario's level decides whether it is an alert and who is woken. Highest level first.

```yaml
policies:
  - name: home
    description: A private house with a few cameras around it.
    levels:
      critical:
        title: critical                # shown in the alert
        wake: always                   # even in quiet hours (known_people: quiet aside)
        scenarios:
          touching_equipment: someone touches or opens the electrical panel or a camera
          door_or_gate_attempt: someone pulls or tries to open a door, a handle or the gate
          car_tampering: {title: car doors, description: someone pulls the doors of a car}
      elevated:
        title: person at the house
        wake: unless_known             # not when only known people are there
        scenarios:
          person_at_house: >-
            a person who stops at the house: comes into the yard, stands or waits at the
            gate or a door, rings or knocks; seen in place in frames several seconds apart
            with no stall between them. Someone who keeps walking past is passer_by
      none:
        wake: never                    # not an alert; the vocabulary for the digest
        scenarios:
          passer_by:
            title: passers-by
            description: >-
              walks past on the street or the sidewalk, even close to the door or the gate,
              without stopping and without touching the door, the gate, a window, the
              electrical panel, a camera or a car
          household_member: someone who lives here doing ordinary things
```

Write the levels the way the judge must tell them apart. A camera that looks onto a
street sees many people pass close to the house: say in the policy and in the passer-by
scenario that walking past, even close, is not the elevated level, and make the elevated
scenario ask for a person *stopping*. The judge is told each frame's time and where the
video stalled ([vlm.md](vlm.md#what-the-judge-sees-and-answers)), so "stays in place"
means frames several seconds apart without a stall between them, not a frozen picture.
Critical scenarios stay what they are whoever does them: the elevated level is for
people the face check did not recognize (`unless_known`), the critical one wakes for
anyone, unless the policy says `known_people: quiet` and the face check is sure only the
household is there ([configuration.md](configuration.md#policies), ADR-0037).

A step of [calibration](calibration.md) can send a scenario's alerts on one camera to the
digest (all of them, or those the judge is less than 90 % sure of); never for a `wake:
always` level.

| `wake` | Now, in the alerts topic | Otherwise |
|---|---|---|
| `always` | always, also during `/quiet` and when the person is known (with `known_people: quiet`: not when only the household is there, for sure) | digest |
| `unless_quiet` | unless `/quiet` is on (a policy without levels alerts like this) | digest |
| `unless_known` | unless `/quiet` is on, or the face check recognized everyone the judge saw | digest |
| `never` | never: the event is not an alert | digest |

"Recognized everyone" is narrow on purpose: at least one known face, no face that matched
nobody, and the judge's count of people no larger than the known ones. No face check, a
face too small to tell, or a second person whose face never turned to the camera all
wake someone. An `unless_known` event that went to the digest is still confirmed: it is
listed there with who it was. During a [test](#test-mode) (`/test`) nobody is recognized
for this: the household's staged tests wake like a stranger.

The judge never sees the wake rules, only the scenarios and whether each level is an
alert. The bot's `language` (`en` by default, `ru`) is also the language the judge writes
its one-line description in, unless `understanding.vlm.language` names another (the rest of
the prompt stays English).

## Language

```yaml
notifications:
  telegram:
    language: en   # en (default) | ru: every message, button, the digest and /help
```

Every phrase the bot sends lives in one catalog per language
(`server/vidette/telegram/i18n.py`; English is the reference, a test keeps the others
complete). Policy level and scenario `title`s and `camera_names` are your own words and
are shown as written. Free text from models (the judge's description, deep analysis, the
assistant) follows `language` through the prompt. Questions to the bot are understood in
English and Russian whatever the setting. The examples below are in English; with
`language: ru` the same messages read «Тревога: критично», «👍 полезно», «Кто это?».

## The alert

```
🚨 Alert: critical
📍 Front door, 21:14:03
👤 stranger
💬 A person in a hood pulls the door handle twice.
[👍 useful] [👎 not useful]
[Who is it?]
```

- The text with the buttons goes first, to every recipient at once: it is a few hundred
  bytes and arrives within seconds whatever the uplink does. Then, as replies to it: the
  best frame alone, then the other frames with the clip as one album. Up to `frames` (3)
  frames that show the subject, and the clip when it is at most `max_video_mb` (20 MB;
  Telegram's limit for bots is 50). A failed upload leaves the text, with a note that the
  frames were not sent. The log has one line per alert and recipient with how long the
  verdict, the text, the frame and the album took. The frames
  are the best moment of each face the check found (largest first), then the judge's own
  frames that it said show what its verdict is about; never an empty street. An event
  judged before this existed shows the judged frames from the first one with a person.
  A bigger clip becomes a link to `clip_url` (default `server.base_url`), but only when
  that address is one a phone can open: never `127.0.0.1`, `localhost` or a home network
  address (`192.168.x.x`, `10.x`, `*.local`). Without such an address no link is sent:
  the clip goes as a file up to Telegram's 50 MB, and a bigger one says to watch it in
  Vidette.
- The frames arrive silently; the text with the buttons is what buzzes.
- The clip is the part of the recording the alert is about ([below](#the-clip)), not the
  whole one or two minutes; **🎞 Whole clip · 1:58** under the alert sends the rest.
- `🔗` lines: where else the same person was, or someone at the same time, on the other
  cameras ([incidents.md](incidents.md)); the same person's best frame and clip follow.
- One camera's alerts within `collapse` (5 min) at the same or a lower level edit the
  first message ("More on this camera: 2" and their times) instead of buzzing again; a
  higher level is a new alert. One at a level that wakes anyone also sends its own best
  frame and clip as silent replies under the first message, at most two per alert
  ([ADR-0038](architecture/adr/0038-our-car-needs-someone-at-it.md)).
- One alert per event and chat, enforced by the database.

The person line, one short phrase that counts people, not faces
([ADR-0034](architecture/adr/0034-one-person-one-identity-per-clip.md)): `one of us: Sam`
or `our people: Sam, Ada` (with `names: true`, else `one of us` / `our people`), `1
stranger` (a person whose face matched nobody), `one of us: Sam and 1 stranger (small
face)`, `3 strangers` (never a list, and never more than the judge counted beyond the
people recognised), `no people in view` (the judge counted nobody), `faces not checked`
(known people are off). With anonymous identities
([people.md](people.md#strangers-who-come-back)): `stranger #12, 3rd time today` (`first
time`, `4th time in 3 days`; the cameras when two or more saw it within the hour),
`⚠️ suspicious #12` for one you marked, `familiar: Neighbour` for a familiar person (the
name only with `names: true`), `1 stranger (small face)` for a face too small to
compare (such faces get no number), `no face found` when the judge saw someone whose face was never found, and
`· level raised: not the first visit` when a policy's `recurrence` rule raised
the level; no face crop of an identity is ever sent. A line
`📼 The recording paused: 38 pauses, up to 13 s` says the video paused (the clip's
[stream health](collect.md#stream-health)); the judge was told where.

### The clip

A recording is often one or two minutes, and the person in it is there for seconds. The
clip under an alert runs from `clip_pad` (4 s) before the person or the subject is first
seen to `clip_pad` after the last time, at most `clip_max` (25 s), and always holds the
frame the judge said shows what the alert is about. The times come from the detector's
sightings (the dense track of a long clip, else the pre-filter's), the judge's first
person frame and its subject frames. With none of those, it is 10 s around the judge's best
frame (the album's first, else the last judged frame), and with no frame at all the first
`clip_max` seconds: never the whole recording by default. A presence longer than
`clip_max` keeps the window that holds the judge's subject and the most sightings. A
recording no longer than `clip_max` goes as it is.

The cut is a stream copy from the key frame at or before the start (cameras send one
every 1 to 4 s; on the test deployment's two-minute clips it took 0.04 to 0.25 s), so a
clip may start up to 4 s earlier than asked; when the nearest key frame is further back,
the excerpt is re-encoded fast instead. It is cut while the best frame goes out, once per
alert for every recipient, and kept for three days next to the media
(`<media_dir>/excerpts/`). A cut that fails sends the whole clip, as before.

The whole recording stays on the event. **🎞 Whole clip · 1:58** under the alert (only
when an excerpt went) sends it as a reply, or the link (or "watch in Vidette") when it is
over `max_video_mb`. The same person's clips from other cameras ([incidents.md](incidents.md))
are cut the same way, around their own person. `clip_max: 0s` sends whole recordings again.
A reply to an alert asking for "the full video" («полное видео», «от начала до конца»)
sends the whole time the person was in view, across the camera's events, as one video
([other-cameras.md](other-cameras.md#the-whole-stay)).

### Early alerts: before the clip ends

A battery camera's clip ends when the camera goes back to sleep, often a minute or two
after the person has gone. With `vidette collect --early 8s`, the collector writes the
first 8 seconds of each recording to `.early/` while it goes on, and the clip folder
source picks that up within a second:

1. The early window is judged at once. If it is an alert at a level that wakes for
   anyone (`wake: always`), the alert goes out as usual (routing, quiet hours, collapse,
   one per event and chat), marked
   "From the first seconds of the recording"; its album holds the frames that show the subject and the
   first seconds as a video. Anything else, a lower level included, changes nothing yet:
   in testing, a person who seemed to stop in the first 8 s mostly walked on, and two of
   the nine alerts marked false in two days were such early alerts that the whole clip
   then called ordinary ([ADR-0017](architecture/adr/0017-subject-frames-other-cameras-and-questions.md)).
2. When the clip ends it is judged whole, under the same event, also after an early alert.
   - no early alert: the clip is judged like any other, so an early "nothing" never hides
     a later alert;
   - after an early alert, the same message is edited: the clip replaces the album's last
     item (or answers the alert when there was no album; a link when it is too big), the
     text shows the whole clip's verdict, "Checked against the whole clip";
   - a higher level from the whole clip also sends one short message answering the alert
     ("⬆️ Level raised: critical"), the only second buzz for an event;
   - not an alert after all: the text says "not an alert"; the event is dismissed;
   - no verdict for the whole clip: the early verdict stands.
   - the alert promised the whole clip, so it never waits behind other clips: it is judged
     first of all, and when the judge has not finished it within 2 minutes (busy, slow,
     unreachable, switched off) it is attached as it is, "the judge did not check the whole
     clip"; a verdict that comes later still edits the alert. The log says why.

How early the alert can be: the window (8 s) plus the judge's time plus a second or two.
On a shared judge that takes a minute per call it is still a minute; with a model of its
own, the target is 20 to 30 s from the person appearing.

## The buttons

Under a new alert: **👍 useful**, **👎 not useful** and **Who is it?** (when a face was found)
([ADR-0033](architecture/adr/0033-useful-or-not-and-what-it-teaches.md)). The question is
whether you wanted this alert, not whether the model was right: an alert can describe the
scene perfectly and still be one you do not need.

**👎 asks one more thing**, with one tap, always in the same order:

| Button | Stored as | Says about the verdict | The clip's label |
|---|---|---|---|
| The description is wrong | `error` | wrong | `other` (none of the policy's scenarios) |
| Right, but not needed | `unimportant` | right | the judge's own scenario |
| Ours | `ours` | wrong | `household_member` |
| An animal | `animal` | wrong | `animal` when the policy has it |
| Passers-by | `passing` | wrong | `passer_by` when the policy has it |
| Other: I'll write | `other` | wrong | `other`; the bot asks what it was, the reply is the entry's `notes` |
| No reason | | not known | `?`: reviewed, not scored |

Then the alert says what was chosen in a line ("✅ Marked: not useful, not needed") and
keeps one button, **↩️ correct**: it brings 👍 / 👎 back (with ← Back), and the next answer
replaces the old one exactly (the event's rating, the dataset label). Faces you decided
keep their own small button ("👤 familiar “Neighbour”"), which takes that decision back.

| Rating | The event | `vidette eval alerts` |
|---|---|---|
| 👍 useful | feedback `up`, `intent.review.useful: true`, `answer: right` | useful; the verdict right |
| 👎 not useful + reason | feedback `down`, `useful: false`, `answer` as in the table above | not useful; right, wrong or not known |
| Who is it? → One of us: a name | | the clip's label `N household_member`, unless the level wakes `always`; the face is confirmed as that person (`vidette people confirm`); a face of an anonymous identity promotes the whole identity |
| Who is it? → Familiar: a name, New familiar…, New identity…, Stranger | | the face goes into that identity, a new familiar or unknown one (the bot asks for its name: reply to its message), or stays a stranger with an identity ([people.md](people.md#change-your-mind)) |

**Answers given before** useful / not useful (👍 right, 👎 false alarm with a reason such as
"walked past", "their own car", "the light") keep what they said: their alerts keep their
one button, which takes the answer back; eval reads them as they were stored for right and
wrong, and as useful (right) or not useful (false alarm) for usefulness, said as "from the
old 👍/👎". Those older reasons are no longer offered, and still count where they did.

- A clip without an entry gets one first, numbered like `vidette label draft` would,
  with the live verdict as its `draft`; the policy's scenarios (and `other`) are added to
  the dataset's vocabulary if missing. `labels.yaml` is created from the starter template
  if the folder has none. Everything goes through the same code as
  [`vidette label apply`](label.md) and is validated before the file is replaced.
- An answer to an early alert labels the whole clip (`clips/<id>.mp4`), not the first
  seconds in `.early/`; given while the clip is still being recorded, it is written
  when the bot attaches the clip. A clip outside any dataset folder keeps the answer on
  the event, and the alert says only "your rating is kept, but this clip did not go into
  the training set"; the reason is in the log.
- "Who is it?" appears when the face check found a face and there is something to say
  about it: anonymous identities are on, or (with `names: true`) someone is enrolled.
  With several faces it asks which one first ("Face 1: …"). Enrolled people and named
  familiar identities are listed by name only with `names: true`. A name typed in reply
  to the bot's question is read only in an allowed chat and only as a reply to that
  question; after a restart of the service, tap the button again.
- `labels: false` keeps the rating on the event only.
- **Calibration** ([calibration.md](calibration.md)): after 4 👎 and no 👍 on one scenario
  of one camera, that scenario on that camera wakes only when the judge is sure, later
  only in the digest; critical scenarios never go to the digest. The bot says each change
  in one line with an Undo button, and `/tuning` lists what is in force.

### What the ratings teach

With `understanding.preferences.enabled` ([configuration.md](configuration.md#preferences)):

- **Both judges hear examples.** For each camera, a few of the judge's own one-line
  descriptions of alerts you rated useful, and of alerts you rated not useful because they
  were not needed (right but not needed, passers-by, and from older answers, their own car,
  a car driving past), newest first, under their own heading after the clip's facts: "The
  owner's preferences learned from feedback". Never a description you called wrong, never
  "ours" (a stranger looks the same to the judge; the face check tells them apart), never
  an image; names and number plates are replaced. The judge answers one more field,
  `owner_wants`, kept on the verdict.
- **What that may do: send an alert to the evening digest, nothing else.** When the judge
  that decided says you would not want it, the alert goes to the digest ("in the digest:
  like the ones you did not need") instead of waking anyone. The event stays an alert with
  its verdict and labels. Never when it is protected: a scenario of a `wake: always` level
  (a door or gate tried, a car tampered with, ...), one named in `preferences.protect` or
  `calibration.protect`, someone not recognised at night (`preferences.night`), a level
  the recurrence rule raised. Nothing is ever raised, and no scenario changes.
- **Suggestions.** When one scenario on one camera, by day or at night, has in 30 days
  not one alert rated useful and 8 rated not needed (right but not needed, passers-by),
  the bot proposes a rule once, silently, in the alerts topic of the first chat, between
  09:00 and 22:00. A wrong description, an animal or "ours" do not count towards it: then
  the judge or the face check was wrong, and a rule would hide the real thing too.

  ```
  💡 A suggestion
  Street, by day 07:00-21:00: «person at house». Rated 11 in 30 days, none useful
  (not needed 8, ours 3).
  Apply, and such alerts by day 07:00-21:00 on this camera go to the evening digest
  instead of waking anyone. Critical ones and someone not recognised at night still wake.
  [✅ Apply] [Not needed]
  ```

  **Apply** writes one line under the policy's `digest_only` in the config file: a copy
  of the file is kept first (`<name>.bak-<time>-preference`), the new file must validate,
  the change is in force at once and is logged. The message then keeps ↩️ Undo, which
  takes the line back out (with another copy). **Not needed** keeps the config as it is;
  the same suggestion comes back only when twice as many ratings say the same. Vidette
  never edits the config without that tap.

## The other cameras, and questions

Under an alert, when there are other clip-folder cameras, **📹 Other cameras** sends every
camera at the moment of the alert as one video, a reply to the alert, with which tile is
which camera and what each recorded; a camera with no clip then is named as such (a
camera records on motion, battery cameras only while awake, and someone standing still
starts no recording). Details: [other-cameras.md](other-cameras.md).

Any other text from an allowed chat is a question, answered by a small assistant with the
local model by default, or Claude when `/chat` says so: "where else was this person?" or
"send the other cameras" as a reply to an alert, "what happened at the gate after 9?",
"digest". Details and privacy: [assistant.md](assistant.md).

## The digest and the commands

There is no hourly digest. Once a day at `digest_at` (21:00, local time), silently, into
the chat's digest topic, the day in a few plain lines, **only when something needs a
look**: an event that was confirmed but woke nobody (known people, only the household
at a `known_people: quiet` policy, quiet hours, your marks or rules), or alerts nobody
answered yet. A day of passers-by and answered alerts
sends nothing.

```
🌙 The day, January 14
Alerts: 3. By your marks: not useful 2, unanswered 1.
Not useful most often: passers-by (2).
1 alert waits for an answer, the last at 18:40 (Porch). The buttons are under the alert.
No alert, but worth a look:
• 20:05 Garden: person at the house, one of us: Sam
• 14:12 Street: person at the house · in the digest: like the ones you did not need
• 22:50 Street: tries to open, our people: Ada, Bob (no alarm needed)
All day: 410 clips: passers-by 90, cars 60, animals 4.
Not checked by the judge: 150 (the queue did not reach it).
```

The day is written down before the message goes out, so a restart never sends it twice. A
service that was down at 21:00 sends it when it is back, and a digest Telegram did not take
(no connection, `429`, `5xx`) is tried again after 30 s, then 1, 2, 4, 8 minutes and every
10 minutes, at once when the bot hears Telegram again; both only until `digest_until`
(23:30, the same evening). A digest whose answer was lost after it went out may have
arrived, and is not sent again. `/status` answers with the same lines for today so far,
always, also when nothing happened.

`/status` also says how useful the rated alerts were, useful of rated over the last 24
hours and 7 days, in all and the four biggest by camera, by scenario and by time of day
(night 0 to 6, morning, afternoon, evening), and how many alerts your marks or rules sent
to the digest in the last 24 hours:

```
Useful, of the rated alerts: 24 h · 7 d
All: 1/4 · 6/31 (12 from the old 👍/👎)
By camera: Street 0/2 · 1/14; Yard 1/2 · 4/12; Front door 0/0 · 1/5
By scenario: person at house 1/3 · 4/22; car use 0/1 · 1/6
By time of day: afternoon 1/2 · 3/12; evening 0/2 · 2/11; night 0/0 · 1/8
To the digest by your marks or rules, 24 h: 3
```

| Command | What it does | Who |
|---|---|---|
| `/status` | cameras, events and alerts today (and ⚠️ when a camera's collector lost clips in the last 24 h or is not recording for the disk, [collect.md](collect.md#clips-that-were-not-kept)), the last alert and where its time went, the judge (with the [pre-filter](prefilter.md) on, how many clips it put first in line, only when idle, and not judged; with a paid [cloud judge](cloud-judge.md#when-the-days-cap-is-reached), whether it is switched off or over its cap today, and a button to switch it on again); then today's digest so far | every allowed chat (the digest: recipients) |
| `/live` | says that live view will be part of the Vidette app itself; no links to a separate restreamer | every allowed chat |
| `/quiet` | quiet for `quiet_for` (1 h): `always` levels still alert, the rest is in the digest; `/quiet off` ends it | per chat |
| `/test` | [test mode](#test-mode) for 15 minutes: the household counts as strangers on every camera; `/test 60` for an hour, `/test stop` ends it; `/тест` works too | every allowed chat; alerts go to the recipients as usual |
| `/tuning` | what your 👍/👎 changed ([calibration.md](calibration.md)), one Undo button per change | every allowed chat |
| `/label` | drafts waiting for review, one clip at a time: a short video, the model's guess, buttons ok / alert / courier / ours / animal / other; each answer is a reviewed label, the next clip follows, ↩️ under an answer corrects it for 48 h ([label.md](label.md#in-telegram-one-clip-at-a-time)); `/разметка` works too | the first allowed chat (`review.chats`) |
| `/vacation` | on vacation nothing is deleted, here or in the archive, and the archive copies every hour ([archive.md](archive.md#vacation-mode)); a button turns it on or off, `/vacation on` and `/vacation off` too, `/отпуск` works too; `/status` shows it while it is on, with the archive's last copy | every allowed chat |
| `/chat` | who answers questions: Claude or the local model, with two buttons; a tap switches, stored in the database ([assistant.md](assistant.md#in-telegram)); `/чат` works too | every allowed chat |
| `/help` | what the bot does | every allowed chat |
| any other text | a question for the assistant ([assistant.md](assistant.md)) | every allowed chat |

Commands are answered in the topic they were sent in. Commands older than 10 minutes
(sent while the service was down) are ignored; button presses are not.

### Test mode

`known_people: quiet`, an `unless_known` level and the
[household-vehicles rule](configuration.md#household-vehicles) keep the household's own
comings and goings from waking anyone. They also keep quiet the test that matters most:
one of you trying the door, the gate or a car to see whether Vidette wakes someone.
`/test` lifts that for a while:

```
🧪 Test mode until 21:15: our own people wake you like strangers, on every camera. These
alerts come marked and stay out of the numbers. It ends by itself.
                                                     [🧪 60 min] [⏹ Stop]
```

For 15 minutes (`/test 60`, or the button, for an hour; again while on: that long from
now), every event that **starts** in the window is judged and routed as if the face check
had recognized nobody enrolled:

- the judge hears the household as readable faces that match nobody enrolled, sees no
  reference photo of them ([share_identities](cloud-judge.md), ADR-0029) and is not told
  a policy's `known_people: quiet` rule, and that rule sends no alert to the digest
  (ADR-0037), whatever the level;
- the household-vehicles rule reads them as strangers, so one of you at your own car is
  its `stranger` scenario;
- an `unless_known` level wakes, and a learned preference cannot send a test at night to
  the digest ([what the ratings teach](#what-the-ratings-teach));
- a face too small to tell and a familiar neighbour count as they always do, and so do
  `/quiet`, calibration and `digest_only` rules: a test wakes exactly as a stranger would.

The alert gets one more line, first: `🧪 Test mode until 21:15`, and still says who the
face check recognized. The event keeps `intent.test_mode` (`{since, until}`), and its
rating is a staged test's: never a label in the clip's dataset, an example for the judges,
a suggestion, a calibration mark, a deep-analysis draft or a number in `/status` and
`vidette eval alerts`. A clip that started in the window and is judged after it ends is
still part of the test.

It ends by itself, and the bot says so once, in one line, where it was started:
`🧪 Test mode is over, back to normal.` (with a button for another 15 minutes). `/test
stop` ends it early; its reply is the only message. The window lives in the database
(`test_mode` in the meta table), so a restart keeps it; a test that ended while the
service was down is announced when it is back, up to an hour late, after that only
noted. `/status` shows `🧪 Test mode until 21:15` while it is on.

### Where the time went

Every event keeps when each stage happened (`intent.timeline`, epoch seconds): the
camera woke (`requested`, the recording session opened) or the motion gate opened
(`motion`), the `first_frame`, `person_seen` (the first frame the judge saw a person in),
the early window written and picked up, the clip `closed` and `picked_up`, the judge
queued, the pre-filter's look (`prefilter_started`, `prefilter_finished`), the judge
started, `judge_prepared` (frames, face check and windows ready), `judge_answered` (the
model's verdicts in) and finished (`early_` ones for the early window, each with its own
queue time), and the alert's `sent_at` with its message
([ADR-0036](architecture/adr/0036-a-candidate-waits-for-nothing-it-does-not-need.md)).
`/status` shows it for the last alert:

```
⏱ Where the time went
camera woke up: 00:05:43
→ first frame: +1 s
→ person in view: +1:16
→ clip ready: +52 s
→ the server took the clip: +6 s
→ the judge started: +1:58
→ the judge answered: +1:04
→ alert sent: +3 s
From the person in view to the alert: 4:03
```

All stages run on the recording machine's clock. A camera's stream can itself lag behind
the camera (a base station that buffers a weak link delivered one camera's video
2 s to 2 min late, judged by its on-screen clock, different from one wake to the next);
no stage here can see that lag.

## The alarm

`alarm.cameras` ([ADR-0047](architecture/adr/0047-the-alarm-from-the-bot.md)) adds one
button under every alert and in `/status`: «🚨 Включить тревогу». A tap asks first, in a
message of its own («Включить сирену и свет на камерах Входная дверь, Улица? ✅ Да, включить /
Отмена»), so a phone in a pocket cannot set it off. ✅ switches the siren and the spotlight
of every alarm camera on at once and leaves them on until someone taps «⏹ Выключить
тревогу»: there is no timer.

- The confirmation becomes the status: who switched it on and when, the cameras, and any
  camera that did not answer («⚠️ Улица: камера не отвечает»; the others go on). Every
  other recipient gets the same message. Each one is pinned, with ⏹.
- While it is on, the cameras are told again every `alarm.keep_on_every` (1 m): a firmware
  that stops a manual siren after a while starts it again. Every `alarm.remind_every`
  (5 m) both recipients get a quiet reminder with ⏹.
- ⏹ works from any of those messages, the status and every reminder: the sirens stop
  first, then each spotlight is put back as it was before (its mode, state and
  brightness). Every message with ⏹ is edited to say who switched it off and when, and
  unpinned; the other recipient is told in a new message.
- Anyone the bot answers can switch it, both ways. The state is in the database: a
  restart of the service finds the alarm on, tells the cameras again and sends the status
  with ⏹ anew, so a siren never sounds without an off button in the chat. The last 50
  switches (who, when, what each camera did) are kept in the database (`alarm.log`);
  the system events `alarm.on` / `alarm.off` carry the chat and the cameras, no names.

A camera joins the alarm through its entry under `understanding.camera_ai.cameras` (its
address and credentials file, [camera-ai.md](camera-ai.md)); what it has is asked once
(`GetAbility`): a camera without a siren only lights up, one without a spotlight only
sounds. The siren is the camera's own (`AudioAlarmPlay` in its manual mode), at the volume
set in the camera.

## Limits and failures

- **Only allowed chats.** Anything from another chat is ignored without an answer.
- **No verdict, no alert.** A judge that is down, over its daily budget, too slow or
  unsure produces no alert by a simpler rule; the digest counts those events with the
  reason.
- **Latency:** a clip-folder incident exists only when the clip ends (or, with
  [early windows](#early-alerts-before-the-clip-ends), after its first seconds), then the
  face check (about 1 to 2 s) and the judge run. The verdict worker takes the newest waiting
  incident first, so a backlog delays old clips rather than the current one, and drops
  incidents that ended more than 15 minutes ago.
- **Telegram's limits:** a `429` is waited out as Telegram asks (up to 60 s) and retried;
  network errors and 5xx back off 1, 2, 4 s. An upload or a digest that may have arrived
  (its answer was lost after it went out) is never repeated. Failures become
  `telegram.failed` system events (rate-limited, without the token).
- **Telegram out of reach** (no connection, or a `429`/`5xx` after those retries):
  - An alert waits in the database (a restart keeps it) and goes when the bot hears
    Telegram again (the long poll is the probe; otherwise after 30 s, doubling to 5 min),
    with "⏳ Sent late: Telegram could not be reached at 21:14:05" under the camera and
    the time. The usual rules hold, by the time it was due: one alert per event and chat;
    a camera's alerts within `collapse` become one message; an early alert the whole clip
    then called ordinary is not sent; an album that already went out is not sent again.
  - An alert older than `late_alerts_for` (2 h) is not sent any more: the chat gets one
    line ("⏳ 3 alerts from 21:14 to 22:05 were not sent: …") and the digest lists them
    under "No alert, but worth a look". `late_alerts_for: 0` drops them at once, as
    before this existed.
  - An edit of an alert (another alert folded into it, the whole clip after an early
    alert) waits the same way and is redone.
  - No answer at all for 3 minutes: the bot's HTTP client is replaced by a new one (new
    connections, DNS and proxy settings read again), again every 3 minutes while it
    lasts, said once in the log. A long-running service once failed to connect for over
    an hour while the machine itself reached Telegram, and a restart fixed it; this does
    what the restart did.
- **Two pollers** (a second Vidette with the same token, or a webhook set on the bot)
  make Telegram answer `409`; the bot waits 30 s and tries again, and says so.

## Measured in testing

Clip-folder cameras, the judge a 27B vision model behind llama-server shared with other
work (2048 tokens per slot):

- **The judge is the bottleneck.** One verdict took 51 to 115 s, most of it waiting for a
  free slot. The cameras cut about 100 to 150 clips an hour together; the judge answers
  a few dozen. Newest first keeps the current clip at the front; the rest are counted in
  the digest as "the queue did not reach it".
- **Context:** four frames at 768 px plus a policy with levels were 2101 tokens and the
  server refused them; at 640 px, 1565 in and about 50 out.
- **A small figure is easy to miss.** On a test clip a person about 100 px tall at the
  far end of a 1920 px picture touches something on a wall; at 640 px the judge missed it
  and chose `animal`, and the face check found no readable face (24 frames). The test alert said so, as it should. Catching this needs more pixels
  on that spot (a crop or a narrower camera), not a different wording.

These are observations, not rates: rates need `vidette eval` on labelled clips.

## Privacy

- Telegram is a cloud service: frames, the clip, the judge's description and the camera
  names pass through its servers. Configure it only for chats of people who agreed.
- `names: true` also sends the names of recognized people, in the text and on the
  "This is …" buttons. `vidette validate` warns while it is on. Face crops and reference
  photos are never sent.
- The token is only read from the environment, never printed, and masked in httpx logs;
  `vidette telegram check` prints counts, not chat ids.

## Budgets

| | |
|---|---|
| Compute | nothing measurable: a few HTTP requests per alert; the digest is one database query an hour |
| Storage | one row per message sent (`telegram_messages`); `labels.yaml` grows by one entry per answered clip; one excerpt per alert (2 to 8 MB), removed after three days |
| Network | an alert uploads its frames and the clip's excerpt (about 0.3 MB of JPEGs plus 2 to 8 MB for 25 s; the whole two-minute recordings were 12 to 35 MB); long polling holds one idle HTTPS request |
| Latency | the bot adds the upload time (seconds); the judge and the clip's length dominate |
